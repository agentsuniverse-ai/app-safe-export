#!/usr/bin/env python3
"""Automated 9:16 safe-zone auditor for any rendered video (.mp4, .mov, .webm).

  audit.py VIDEO [--apps instagram,tiktok,youtube] [--every 0.5] [--out DIR]
           [--profiles FILE] [--layout auto|talking-head|graphics] [--save-stills]

Probes video metadata and audio loudness, checks 9:16 aspect ratio and resolution,
detects crisp text/graphic intrusions into each platform's danger bands (top bar,
bottom caption bar, right+bottom UI L-zone, side bleed), clusters detections over time,
and writes <out>/audit.json (plus optional <out>/inspect-frames.png for visual review).
"""
import argparse
import glob
import json
import math
import os
import subprocess
import sys
import tempfile
from collections import deque

import numpy as np
from PIL import Image, ImageDraw, ImageFont

LANCZOS = getattr(Image, "Resampling", Image).LANCZOS


def _load_font(size, bold=False):
    sz = max(8, int(round(size)))
    bold_paths = [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "/System/Library/Fonts/SFNS.ttf",
    ]
    reg_paths = [
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/SFNS.ttf",
    ]
    for path in (bold_paths if bold else reg_paths):
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, sz)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=sz)
    except TypeError:
        return ImageFont.load_default()

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from verify_exports import measure_file


def load_profiles(path=None):
    path = path or os.path.join(HERE, "profiles.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def probe_video(video_path):
    """Return measured specs (codec, width, height, fps, frames, duration, lufs, peak_dbfs)."""
    return measure_file(video_path)


def extract_frame_at(video_path, t, duration=None):
    """Extract a single RGB Pillow Image at timestamp t (in seconds)."""
    if duration is not None and duration > 0:
        t = max(0.0, min(float(t), max(0.0, duration - 0.04)))
    else:
        t = max(0.0, float(t))
    cmd = [
        "ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", video_path,
        "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-",
    ]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not res.stdout:
        # Fallback to first frame
        cmd_fb = [
            "ffmpeg", "-v", "error", "-i", video_path,
            "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-",
        ]
        res = subprocess.run(cmd_fb, capture_output=True, check=True)
    from io import BytesIO
    return Image.open(BytesIO(res.stdout)).convert("RGB")


def _sample_timestamps(duration, every):
    """Build deduplicated sorted sampling timestamps covering start, mid, and end."""
    every = max(0.1, float(every))
    if duration <= 0.1:
        return [0.0]
    max_t = max(0.0, duration - 0.05)
    # Keep total sampled frames reasonable on very long clips
    step = every
    if duration / step > 120:
        step = round(duration / 120.0, 2)
    ts = []
    t = 0.0
    while t <= max_t + 1e-6:
        ts.append(round(min(t, max_t), 3))
        t += step
    # Ensure key anchors for short or odd-length videos
    anchors = [min(0.3, max_t), round(duration * 0.5, 3), max(0.0, round(duration - 0.5, 3))]
    for a in anchors:
        a = round(max(0.0, min(a, max_t)), 3)
        if all(abs(a - x) >= 0.08 for x in ts):
            ts.append(a)
    ts.sort()
    return ts


def _extract_sampled_frames(video_path, duration, every, tmp_dir):
    """Extract 540x960 frames at sampled timestamps, returning [(t, Image), ...]."""
    ts = _sample_timestamps(duration, every)
    frames = []
    # Fast path: uniform extraction via ffmpeg fps filter when standard sampling
    if duration >= 1.5 and len(ts) >= 3:
        eff_every = max(0.1, float(every))
        if duration / eff_every > 120:
            eff_every = round(duration / 120.0, 2)
        vf = (
            f"fps={1.0 / eff_every:.6f},"
            "scale=540:960:force_original_aspect_ratio=decrease,"
            "pad=540:960:(ow-iw)/2:(oh-ih)/2:black"
        )
        cmd = [
            "ffmpeg", "-v", "error", "-y", "-i", video_path,
            "-vf", vf, os.path.join(tmp_dir, "f%05d.png"),
        ]
        subprocess.run(cmd, check=True)
        files = sorted(glob.glob(os.path.join(tmp_dir, "f*.png")))
        for i, fp in enumerate(files):
            # FFmpeg's fps filter samples at half-interval centers: (i + 0.5) * eff_every
            t_est = min(max(0.0, duration - 0.01), (i + 0.5) * eff_every)
            frames.append((round(t_est, 3), Image.open(fp).convert("RGB")))
        # Ensure 0.3s and near-end anchors are covered if missed
        for anchor in (min(0.3, max(0.0, duration - 0.05)), max(0.0, duration - 0.5)):
            if all(abs(anchor - x[0]) >= max(0.25, eff_every * 0.6) for x in frames):
                im = extract_frame_at(video_path, anchor, duration)
                im = _fit_540x960(im)
                frames.append((round(anchor, 3), im))
        frames.sort(key=lambda x: x[0])
        return frames

    for t in ts:
        im = _fit_540x960(extract_frame_at(video_path, t, duration))
        frames.append((t, im))
    return frames


def _fit_540x960(im):
    """Fit any image onto a 540x960 canvas preserving aspect ratio."""
    if im.size == (540, 960):
        return im
    w, h = im.size
    scale = min(540.0 / max(1, w), 960.0 / max(1, h))
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    resized = im.resize((nw, nh), LANCZOS)
    if (nw, nh) == (540, 960):
        return resized
    canvas = Image.new("RGB", (540, 960), (0, 0, 0))
    canvas.paste(resized, ((540 - nw) // 2, (960 - nh) // 2))
    return canvas


def _compute_frame_features(im):
    """Compute per-cell (64x36) edge sharpness, local contrast, and mean RGB on a 540x960 image."""
    arr = np.asarray(im, dtype=np.float32)  # (960, 540, 3)
    Y = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]

    dx_y = np.abs(np.diff(Y, axis=1, prepend=Y[:, :1]))
    dy_y = np.abs(np.diff(Y, axis=0, prepend=Y[:1, :]))
    grad_y = dx_y + dy_y

    dx_c = np.max(np.abs(np.diff(arr, axis=1, prepend=arr[:, :1, :])), axis=2)
    dy_c = np.max(np.abs(np.diff(arr, axis=0, prepend=arr[:1, :, :])), axis=2)
    grad_c = dx_c + dy_c

    edge = np.maximum(grad_y, grad_c)
    # Suppress 2px frame border to avoid encode/pad edge false positives
    edge[:2, :] = 0.0
    edge[-2:, :] = 0.0
    edge[:, :2] = 0.0
    edge[:, -2:] = 0.0

    flat_frac = float((edge < 6.0).mean())

    # Partition into 64 rows x 36 cols of 15x15 cells (each cell = 30x30 in 1080x1920)
    Y_c = Y.reshape(64, 15, 36, 15).transpose(0, 2, 1, 3).reshape(64, 36, 225)
    E_c = edge.reshape(64, 15, 36, 15).transpose(0, 2, 1, 3).reshape(64, 36, 225)
    RGB_c = arr.reshape(64, 15, 36, 15, 3).transpose(0, 2, 1, 3, 4).reshape(64, 36, 225, 3)

    p95_y = np.percentile(Y_c, 95, axis=2)
    p05_y = np.percentile(Y_c, 5, axis=2)
    luma_span = p95_y - p05_y

    ch_p95 = np.percentile(RGB_c, 95, axis=2)
    ch_p05 = np.percentile(RGB_c, 5, axis=2)
    color_span = np.max(ch_p95 - ch_p05, axis=2)
    contrast = np.maximum(luma_span, 0.9 * color_span)

    mean_rgb = RGB_c.mean(axis=2)  # (64, 36, 3)
    return {
        "edge": edge,
        "E_c": E_c,
        "contrast": contrast,
        "mean_rgb": mean_rgb,
        "flat_frac": flat_frac,
    }


def _extract_overlay_boxes(feat, dynamic_mask, effective_layout):
    """Group active overlay cells into tight 1080x1920 bounding boxes."""
    E_c = feat["E_c"]
    contrast = feat["contrast"]
    edge = feat["edge"]

    if effective_layout == "graphics":
        edge_hi, edge_md = 65.0, 45.0
        sharp_hi = (E_c >= edge_hi).mean(axis=2)
        sharp_md = (E_c >= edge_md).mean(axis=2)
        active = ((sharp_hi >= 0.045) & (contrast >= 65.0)) | (
            (sharp_md >= 0.04) & (contrast >= 52.0) & dynamic_mask
        )
    else:
        edge_hi, edge_md = 95.0, 72.0
        sharp_hi = (E_c >= edge_hi).mean(axis=2)
        sharp_md = (E_c >= edge_md).mean(axis=2)
        active = ((sharp_hi >= 0.055) & (contrast >= 105.0)) | (
            (sharp_md >= 0.05) & (contrast >= 80.0) & dynamic_mask
        )

    # Bridge 1-cell horizontal gaps so adjacent words on a line merge into one box
    bridged = active.copy()
    bridged[:, 1:-1] |= active[:, :-2] & active[:, 2:]

    visited = np.zeros_like(bridged, dtype=bool)
    rows, cols = bridged.shape
    boxes = []

    for r in range(rows):
        for c in range(cols):
            if not bridged[r, c] or visited[r, c]:
                continue
            q = deque([(r, c)])
            visited[r, c] = True
            orig_cells = []
            while q:
                cr, cc = q.popleft()
                if active[cr, cc]:
                    orig_cells.append((cr, cc))
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        if dr == 0 and dc == 0:
                            continue
                        nr, nc = cr + dr, cc + dc
                        if 0 <= nr < rows and 0 <= nc < cols and bridged[nr, nc] and not visited[nr, nc]:
                            visited[nr, nc] = True
                            q.append((nr, nc))
            if not orig_cells:
                continue
            # Filter isolated 1-cell specular specks unless clearly crisp icon/text
            if len(orig_cells) == 1:
                rr, cc = orig_cells[0]
                if not (sharp_hi[rr, cc] >= 0.18 and contrast[rr, cc] >= 145.0):
                    continue

            r0 = min(x[0] for x in orig_cells)
            r1 = max(x[0] for x in orig_cells)
            c0 = min(x[1] for x in orig_cells)
            c1 = max(x[1] for x in orig_cells)

            # Refine bbox to pixel precision inside active cell region
            py0, py1 = r0 * 15, (r1 + 1) * 15
            px0, px1 = c0 * 15, (c1 + 1) * 15
            sub = edge[py0:py1, px0:px1] >= edge_md
            ys, xs = np.where(sub)
            if len(xs) > 0:
                rx0 = max(0, px0 + int(xs.min()) - 4)
                rx1 = min(540, px0 + int(xs.max()) + 5)
                ry0 = max(0, py0 + int(ys.min()) - 4)
                ry1 = min(960, py0 + int(ys.max()) + 5)
            else:
                rx0, ry0, rx1, ry1 = px0, py0, px1, py1

            # Scale to 1080x1920
            b = [int(rx0 * 2), int(ry0 * 2), int(rx1 * 2), int(ry1 * 2)]
            # Ignore full-frame background sweeps (>80% of canvas height & width)
            bw, bh = b[2] - b[0], b[3] - b[1]
            if bw > 950 and bh > 1500:
                continue
            if bw >= 18 and bh >= 16:
                boxes.append(b)

    return boxes


def _evaluate_box_against_profile(box, S):
    """Return list of (zone, severity, intrusion_px) hits for box [x0,y0,x1,y1] on profile S."""
    x0, y0, x1, y1 = box
    hits = []

    if y0 < S["top"] - 8:
        intr = S["top"] - y0
        hits.append(("top_danger", "fail" if intr >= 16 else "warn", intr))

    if y1 > S["bottom"] + 8:
        intr = y1 - S["bottom"]
        hits.append(("bottom_danger", "fail" if intr >= 16 else "warn", intr))

    if x1 > S["col"] + 8 and y1 > S["colTop"] + 8:
        intr = x1 - S["col"]
        hits.append(("right_ui_l_zone", "fail" if intr >= 16 else "warn", intr))

    left_intr = S["left"] - x0 if x0 < S["left"] - 8 else 0
    right_intr = (x1 - S["right"]) if (x1 > S["right"] + 8 and y0 < S["colTop"]) else 0
    side_intr = max(left_intr, right_intr)
    if side_intr > 0:
        hits.append(("side_bleed", "fail" if side_intr >= 25 else "warn", side_intr))

    return hits


def _boxes_overlap_similar(a, b):
    """Return True if two 1080x1920 bboxes belong to the same persistent/moving element."""
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0, ix1 - ix0), max(0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0:
        # Allow minor vertical/horizontal jitter for nearby lines in the same danger band
        cx_a, cy_a = (a[0] + a[2]) / 2.0, (a[1] + a[3]) / 2.0
        cx_b, cy_b = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
        return abs(cy_a - cy_b) < 90 and abs(cx_a - cx_b) < 220
    area_a = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1, (b[2] - b[0]) * (b[3] - b[1]))
    return (inter / min(area_a, area_b)) >= 0.25


def _issue_copy(zone, bbox, intr, label, S, Z):
    """Generate clear message and concrete fix string for a detected danger-zone violation."""
    x0, y0, x1, y1 = bbox
    hook = Z.get("hook", [140, 310, 940, 560])
    cap = Z.get("captions", [140, 1180, 940, 1460])

    if zone == "top_danger":
        return (
            f"Text/graphic spans y={y0}-{y1}, crossing {label} top bar (y<{S['top']}) by {intr} px.",
            f"Shift top element down into {label} hook safe zone (y={hook[1]}-{hook[3]}).",
        )
    if zone == "bottom_danger":
        return (
            f"Text/graphic spans y={y0}-{y1}, crossing {label} bottom UI band (y>{S['bottom']}) by {intr} px.",
            f"Raise captions/graphic into {label} caption sweet spot (y={cap[1]}-{cap[3]}).",
        )
    if zone == "right_ui_l_zone":
        return (
            f"Text/graphic spans x={x0}-{x1}, y={y0}-{y1}, entering {label} right button column (x>{S['col']}, y>{S['colTop']}) by {intr} px.",
            f"Narrow or shift content left so x1 <= {S['col']} below y={S['colTop']}.",
        )
    return (
        f"Text/graphic spans x={x0}-{x1}, crossing {label} side safety margin (x<{S['left']} or x>{S['right']}) by {intr} px.",
        f"Add horizontal inset so readable content stays within x={S['left']}-{S['right']}.",
    )


def _pick_recommended_times(duration, issues, activity_by_t):
    """Choose best hero timestamp and 3 spread proof-strip timestamps."""
    max_t = max(0.0, duration - 0.05) if duration > 0 else 0.0
    if duration <= 0.1:
        return {"hero": 0.0, "strip": [0.0, 0.0, 0.0]}

    # Hero: peak of highest-severity / deepest issue, else most active middle frame
    if issues:
        ranked = sorted(
            issues,
            key=lambda it: (0 if it["severity"] == "fail" else 1, -it.get("_intrusion", 0), it["t_peak"]),
        )
        hero = round(ranked[0]["t_peak"], 2)
    elif activity_by_t:
        mid_candidates = [x for x in activity_by_t if 0.15 * duration <= x[0] <= 0.85 * duration] or activity_by_t
        hero = round(max(mid_candidates, key=lambda x: x[1])[0], 2)
    else:
        hero = round(min(max_t, duration * 0.35), 2)

    # Strip: 3 well-spread moments (early, mid, late), snapping toward issue peaks in each third
    thirds = [
        (0.0, duration / 3.0, round(min(max_t, max(0.2, duration * 0.15)), 2)),
        (duration / 3.0, 2.0 * duration / 3.0, round(min(max_t, duration * 0.5), 2)),
        (2.0 * duration / 3.0, duration + 0.1, round(min(max_t, max(0.0, duration * 0.85)), 2)),
    ]
    strip = []
    for lo, hi, default_t in thirds:
        in_bin = [it for it in issues if lo <= it["t_peak"] < hi]
        if in_bin:
            best = sorted(in_bin, key=lambda it: (0 if it["severity"] == "fail" else 1, -it.get("_intrusion", 0)))[0]
            strip.append(round(best["t_peak"], 2))
        else:
            strip.append(default_t)

    return {"hero": hero, "strip": strip}


def _save_inspect_sheet(frames, out_path):
    """Save an unobstructed visual-inspection contact sheet with timestamps and subtle Y rulers."""
    if not frames:
        return None
    # Pick up to 12 evenly spaced frames
    if len(frames) > 12:
        idxs = [int(round(i * (len(frames) - 1) / 11.0)) for i in range(12)]
        chosen = [frames[i] for i in idxs]
    else:
        chosen = frames

    cols = min(4, len(chosen))
    rows = int(math.ceil(len(chosen) / cols))
    fw, fh = 360, 640
    pad_l, pad_t, pad_r, pad_b = 54, 34, 14, 14
    cw, ch = fw + pad_l + pad_r, fh + pad_t + pad_b

    sheet = Image.new("RGB", (cols * cw, rows * ch), (16, 20, 27))
    draw = ImageDraw.Draw(sheet)
    f_ts = _load_font(15, bold=True)
    f_mark = _load_font(12, bold=False)
    marks = [180, 290, 700, 880, 1180, 1440, 1540]

    for idx, (t, im) in enumerate(chosen):
        cx = (idx % cols) * cw
        cy = (idx // cols) * ch
        fx, fy = cx + pad_l, cy + pad_t
        sheet.paste(im.resize((fw, fh), LANCZOS), (fx, fy))
        draw.rectangle([fx - 1, fy - 1, fx + fw, fy + fh], outline=(60, 70, 86), width=1)
        draw.text((fx, cy + 9), f"t = {t:5.2f} s", font=f_ts, fill=(235, 240, 248))
        # Subtle external Y-axis ruler ticks in 1080x1920 coordinates
        for ym in marks:
            ry = fy + int(round(ym * fh / 1920.0))
            draw.line([(fx - 6, ry), (fx - 1, ry)], fill=(120, 134, 154), width=1)
            draw.text((cx + 6, ry - 7), str(ym), font=f_mark, fill=(148, 163, 184))

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.save(out_path)
    return out_path


def audit_video(
    video_path,
    apps=("instagram", "tiktok", "youtube"),
    every=0.5,
    profiles_path=None,
    layout="auto",
    save_stills_path=None,
):
    """Run full automated safe-zone audit on video_path and return structured audit dict."""
    P = load_profiles(profiles_path)
    labels = P.get("labels") or {}
    meta = probe_video(video_path)
    duration = float(meta["duration"] or 0.0)
    w, h = int(meta["width"] or 0), int(meta["height"] or 0)

    # Check 9:16 aspect ratio (within 2% tolerance) & resolution
    ratio = (w / h) if h > 0 else 0.0
    target_ratio = 9.0 / 16.0
    aspect_bad = (w == 0 or h == 0) or (abs(ratio - target_ratio) / target_ratio > 0.02)
    low_res = (w > 0 and h > 0) and (w < 1080 or h < 1920)

    with tempfile.TemporaryDirectory() as tmp:
        sampled = _extract_sampled_frames(video_path, duration, every, tmp)
        if save_stills_path:
            _save_inspect_sheet(sampled, save_stills_path)

        feats = [_compute_frame_features(im) for _, im in sampled]

    if layout == "auto":
        avg_flat = float(np.mean([f["flat_frac"] for f in feats])) if feats else 0.0
        effective_layout = "graphics" if avg_flat >= 0.62 else "talking-head"
    else:
        effective_layout = layout

    # Compute per-frame dynamic cell masks when enough frames exist
    n_frames = len(feats)
    if n_frames >= 4:
        all_rgb = np.stack([f["mean_rgb"] for f in feats], axis=0)
        med_rgb = np.median(all_rgb, axis=0)
        edge_md = 45.0 if effective_layout == "graphics" else 72.0
        all_sh = np.stack([(f["E_c"] >= edge_md).mean(axis=2) for f in feats], axis=0)
        med_sh = np.median(all_sh, axis=0)
        dyn_masks = [
            (np.max(np.abs(all_rgb[i] - med_rgb), axis=2) >= 22.0) | ((all_sh[i] - med_sh) >= 0.05)
            for i in range(n_frames)
        ]
    else:
        dyn_masks = [np.zeros((64, 36), dtype=bool) for _ in range(n_frames)]

    frame_boxes = []
    activity_by_t = []
    for i, (t, _) in enumerate(sampled):
        boxes = _extract_overlay_boxes(feats[i], dyn_masks[i], effective_layout)
        frame_boxes.append((t, boxes))
        activity_by_t.append((t, sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes)))

    platforms_out = {}
    for app in apps:
        assert app in P["profiles"], f"unknown app {app}; known: {list(P['profiles'])}"
        prof = P["profiles"][app]
        S = {**prof, "left": P["left"], "right": P["right"], "colTop": P["colTop"]}
        Z = prof.get("zones") or {}
        label = labels.get(app, app.title())

        # Collect raw detections per zone and cluster across time
        clusters = []  # list of dicts
        for t, boxes in frame_boxes:
            for b in boxes:
                for zone, sev, intr in _evaluate_box_against_profile(b, S):
                    matched = None
                    for cl in clusters:
                        if cl["zone"] == zone and (t - cl["t_end"]) <= max(every * 2.2, 1.2):
                            if _boxes_overlap_similar(cl["bbox"], b):
                                matched = cl
                                break
                    if matched is None:
                        clusters.append({
                            "zone": zone,
                            "severity": sev,
                            "t_start": t,
                            "t_end": t,
                            "t_peak": t,
                            "bbox": list(b),
                            "_intrusion": intr,
                            "_peak_area": (b[2] - b[0]) * (b[3] - b[1]),
                        })
                    else:
                        matched["t_end"] = t
                        if sev == "fail":
                            matched["severity"] = "fail"
                        area = (b[2] - b[0]) * (b[3] - b[1])
                        if intr > matched["_intrusion"] or (intr == matched["_intrusion"] and area > matched["_peak_area"]):
                            matched["_intrusion"] = intr
                            matched["_peak_area"] = area
                            matched["t_peak"] = t
                            matched["bbox"] = list(b)

        issues = []
        if aspect_bad:
            issues.append({
                "id": 0,
                "severity": "fail",
                "zone": "aspect_ratio",
                "t_start": 0.0,
                "t_end": round(duration, 2),
                "t_peak": round(min(0.5, max(0.0, duration * 0.5)), 2),
                "bbox": None,
                "message": f"Video is {w}x{h} (aspect {ratio:.3f}), not 9:16 (0.563). Platforms will crop or pillarbox heavily.",
                "fix": "Reframe or render to 1080x1920 (9:16 vertical).",
                "_intrusion": 999,
            })
        elif low_res:
            issues.append({
                "id": 0,
                "severity": "warn",
                "zone": "aspect_ratio",
                "t_start": 0.0,
                "t_end": round(duration, 2),
                "t_peak": 0.0,
                "bbox": None,
                "message": f"Resolution is {w}x{h}, below standard 1080x1920 short-form export quality.",
                "fix": "Render source at 1080x1920 when available for sharper text and captions.",
                "_intrusion": 10,
            })

        for cl in clusters:
            msg, fix = _issue_copy(cl["zone"], cl["bbox"], cl["_intrusion"], label, S, Z)
            t_start = round(cl["t_start"], 2)
            t_end = round(cl["t_end"], 2)
            t_peak = round(cl["t_peak"], 2)
            # If peak occurred on the final observed sample of a multi-frame span, give 0.04s tail
            # so strict half-open matching [t_start, t_end) still includes t_peak cleanly.
            if t_end > t_start and t_peak >= t_end - 0.02:
                t_end = round(min(duration, t_end + 0.04), 2)
            issues.append({
                "id": 0,
                "severity": cl["severity"],
                "zone": cl["zone"],
                "t_start": t_start,
                "t_end": t_end,
                "t_peak": t_peak,
                "bbox": cl["bbox"],
                "message": msg,
                "fix": fix,
                "_intrusion": cl["_intrusion"],
            })

        issues.sort(key=lambda it: (0 if it["severity"] == "fail" else 1, it["t_start"], -it.get("_intrusion", 0)))
        for idx, it in enumerate(issues, 1):
            it["id"] = idx

        rec = _pick_recommended_times(duration, issues, activity_by_t)
        # Strip internal helper keys
        clean_issues = [{k: v for k, v in it.items() if not k.startswith("_")} for it in issues]
        if any(it["severity"] == "fail" for it in clean_issues):
            status = "FAIL"
        elif any(it["severity"] == "warn" for it in clean_issues):
            status = "WARN"
        else:
            status = "PASS"

        platforms_out[app] = {
            "status": status,
            "issues": clean_issues,
            "recommended_times": rec,
        }

    return {
        "video": {
            "path": os.path.abspath(video_path),
            "name": os.path.splitext(os.path.basename(video_path))[0],
            "width": w,
            "height": h,
            "fps": meta["fps"],
            "frames": meta["frames"],
            "duration": duration,
            "codec": meta["codec"],
            "lufs": meta["lufs"],
            "peak_dbfs": meta["peak_dbfs"],
            "layout_detected": effective_layout,
            "frames_scanned": len(sampled),
        },
        "platforms": platforms_out,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video", help="Path to rendered 9:16 video (.mp4, .mov, .webm)")
    ap.add_argument("--apps", default="instagram,tiktok,youtube", help="Comma-separated platforms to check")
    ap.add_argument("--every", type=float, default=0.5, help="Frame sampling interval in seconds (default: 0.5)")
    ap.add_argument("--out", default=".", help="Output directory for audit.json (and optional inspect-frames.png)")
    ap.add_argument("--profiles", default=os.path.join(HERE, "profiles.json"), help="Path to profiles.json")
    ap.add_argument("--layout", choices=["auto", "talking-head", "graphics"], default="auto")
    ap.add_argument("--save-stills", action="store_true", help="Save unobstructed inspect-frames.png contact sheet")
    a = ap.parse_args()

    apps = [x.strip().lower() for x in a.apps.split(",") if x.strip()]
    os.makedirs(a.out, exist_ok=True)
    stills_path = os.path.join(a.out, "inspect-frames.png") if a.save_stills else None

    result = audit_video(
        a.video,
        apps=apps,
        every=a.every,
        profiles_path=a.profiles,
        layout=a.layout,
        save_stills_path=stills_path,
    )

    out_json = os.path.join(a.out, "audit.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)

    v = result["video"]
    audio_str = f"{v['lufs']} LUFS / {v['peak_dbfs']} dBFS" if v["lufs"] is not None else "no audio"
    print(f"Audited: {v['name']} ({v['width']}x{v['height']}, {v['fps']} fps, {v['frames']} fr, {v['duration']:.2f}s, {audio_str})")
    print(f"Layout mode: {v['layout_detected']} | Frames scanned: {v['frames_scanned']}")
    for app, data in result["platforms"].items():
        n_fail = sum(1 for x in data["issues"] if x["severity"] == "fail")
        n_warn = sum(1 for x in data["issues"] if x["severity"] == "warn")
        print(f"  {app:10s}  {data['status']:4s}  ({n_fail} fail, {n_warn} warn)  hero={data['recommended_times']['hero']}s")
        for it in data["issues"][:4]:
            print(f"    #{it['id']} [{it['severity'].upper()}] {it['t_start']:.1f}-{it['t_end']:.1f}s {it['zone']}: {it['message']}")
    print(f"Wrote: {out_json}")
    if stills_path:
        print(f"Wrote: {stills_path}")


if __name__ == "__main__":
    main()
