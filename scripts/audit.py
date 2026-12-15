#!/usr/bin/env python3
"""Automated 9:16 safe-zone auditor for any rendered video (.mp4, .mov, .webm).

  audit.py VIDEO [--apps instagram,tiktok,youtube] [--every 0.5] [--out DIR]
           [--profiles FILE] [--layout auto|talking-head|graphics] [--save-stills] [--no-faces]
           [--camera | --camera-region X0,Y0,X1,Y1] [--hook-seconds 3] [--no-vision]

Probes video metadata and audio loudness, checks 9:16 aspect ratio and resolution,
detects crisp text/graphic intrusions into each platform's danger bands (top bar,
bottom caption bar, right+bottom UI L-zone, side bleed), clusters detections over time,
and writes <out>/audit.json (plus optional <out>/inspect-frames.png for visual review).

Everything it finds is a RAW HIT, not a verdict: a platform with hits is "NEEDS REVIEW", never FAIL, and one without is
"NO RAW HITS", never PASS. Each hit is labelled "graphic" (crisp or two-tone edges: text, cards, boxes), "soft" (soft
edges: the camera picture, such as a hand, a microphone or the room, or soft/upscaled text) or "face" (a face OpenCV found
under a band, when OpenCV is installed). Every hit is listed, whatever its label: open each one.
Two placement checks add raw hits too: the opening headline (the largest block of text above the caption zone in the
first --hook-seconds) outside each app's hook zone ("hook_placement"), and any text or drawn overlay over a speaker's eyes
as Apple Vision's face landmarks outline them ("eyeline"; macOS, see vision.py; skipped with a note elsewhere).
--camera (or --camera-region) marks camera footage: there only text or a drawn fill is a hit; the camera picture itself
(skin, arms, the room) is listed under camera_hits instead.
Only a verified issues.json, written after looking at every hit, carries PASS, WARN or FAIL (see SKILL.md).
Each sampled frame is also kept at full size in a temporary folder while the scan runs (about 2 MB a frame, at most
120 frames), to judge every hit on the full picture; the folder is removed at the end.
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
import vision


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
    """Extract frames at sampled timestamps, returning [(t, 540x960 Image, path of the full-size PNG), ...]."""
    ts = _sample_timestamps(duration, every)
    frames = []
    # Fast path: uniform extraction via ffmpeg fps filter when standard sampling
    if duration >= 1.5 and len(ts) >= 3:
        eff_every = max(0.1, float(every))
        if duration / eff_every > 120:
            eff_every = round(duration / 120.0, 2)
        fc = (
            f"[0:v]fps={1.0 / eff_every:.6f},split=2[a][b];"
            "[a]scale=540:960:force_original_aspect_ratio=decrease,pad=540:960:(ow-iw)/2:(oh-ih)/2:black[s]"
        )
        cmd = [
            "ffmpeg", "-v", "error", "-y", "-i", video_path, "-filter_complex", fc,
            "-map", "[s]", os.path.join(tmp_dir, "small-%05d.png"), "-map", "[b]", os.path.join(tmp_dir, "full-%05d.png"),
        ]
        subprocess.run(cmd, check=True)
        files = sorted(glob.glob(os.path.join(tmp_dir, "small-*.png")))
        for i, fp in enumerate(files):
            # FFmpeg's fps filter samples at half-interval centers: (i + 0.5) * eff_every
            t_est = min(max(0.0, duration - 0.01), (i + 0.5) * eff_every)
            full = os.path.join(tmp_dir, "full-" + os.path.basename(fp)[len("small-"):])
            frames.append((round(t_est, 3), Image.open(fp).convert("RGB"), full))
        # Ensure 0.3s and near-end anchors are covered if missed
        for anchor in (min(0.3, max(0.0, duration - 0.05)), max(0.0, duration - 0.5)):
            if all(abs(anchor - x[0]) >= max(0.25, eff_every * 0.6) for x in frames):
                frames.append(_sample_at(video_path, anchor, duration, tmp_dir))
        frames.sort(key=lambda x: x[0])
        return frames

    for t in ts:
        frames.append(_sample_at(video_path, t, duration, tmp_dir))
    return frames


def _sample_at(video_path, t, duration, tmp_dir):
    """(t, 540x960 Image, full-size PNG path) for one timestamp."""
    im = extract_frame_at(video_path, t, duration)
    full = os.path.join(tmp_dir, f"anchor-{t:010.3f}.png")
    im.save(full)
    return (round(t, 3), _fit_540x960(im), full)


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

    if x1 > S["col"] + 8 and y1 > S["colTop"] + 8 and y0 < S["bottom"] - 8:   # wholly under the bottom band: reported there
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
        ranked = sorted(   # text and graphics before soft-edged hits
            issues,
            key=lambda it: (it.get("kind") == "soft", 0 if it["severity"] == "fail" else 1, -it.get("_intrusion", 0), it["t_peak"]),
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
            best = sorted(in_bin, key=lambda it: (it.get("kind") == "soft", 0 if it["severity"] == "fail" else 1, -it.get("_intrusion", 0)))[0]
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

    for idx, (t, im, *_) in enumerate(chosen):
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


# Every detection is judged on its own full-size frame, on the part of it inside the band it crosses. Rendered text, cards and
# box strokes change in one pixel step; the camera picture over several (lens, motion, compression). CRISP_STEP: share of a
# 4 px edge one pixel step must carry to count as crisp. A detection is "graphic" when CAMERA_CRISP or more of its strong
# edges are crisp, or when TWO_TONE or more of its pixels fall in two brightness levels (soft or upscaled text on a plain
# background), or when there is too little to judge (under MIN_EDGES strong edges, or no area). Only then is it "soft".
# Measured: talking-head camera detections 0.00 to 0.14 crisp and at most 0.63 two-tone; text at 1x 0.35 to 0.57 crisp;
# text upscaled 1.5x to 3x or blurred 1 px 0.03 to 0.13 crisp but 0.69 to 0.79 two-tone. Both extra tests only ever move a
# hit to "graphic". A label, never a drop: every hit stays listed for review.
CRISP_STEP, CAMERA_CRISP, STRONG_EDGE, TWO_TONE, MIN_EDGES = 0.9, 0.15, 48.0, 0.65, 8


def _band_region(zone, bbox, S):
    """The part of a hit's box that lies inside the band it crosses."""
    x0, y0, x1, y1 = bbox
    if zone == "top_danger":
        return [x0, y0, x1, min(y1, S["top"])]
    if zone == "bottom_danger":
        return [x0, max(y0, S["bottom"]), x1, y1]
    if zone == "right_ui_l_zone":
        return [max(x0, S["col"]), max(y0, S["colTop"]), x1, min(y1, S["bottom"])]
    if zone == "side_bleed":
        return [x0, y0, min(x1, S["left"]), y1] if x0 < S["left"] else [max(x0, S["right"]), y0, x1, y1]
    return list(bbox)


def edge_crispness(im, region):
    """(strong edges, share of them that are one-pixel steps) inside region [x0, y0, x1, y1] of a 1080x1920 RGB image."""
    a = np.asarray(im, dtype=np.float32)
    sx, sy = a.shape[1] / 1080.0, a.shape[0] / 1920.0
    x0, y0, x1, y1 = [int(round(v)) for v in (region[0] * sx, region[1] * sy, region[2] * sx, region[3] * sy)]
    c = a[max(0, y0 - 3):max(0, y1 + 3), max(0, x0 - 3):max(0, x1 + 3)]
    if c.shape[0] < 8 or c.shape[1] < 8:
        return 0, 0.0
    ratios = []
    for arr in (c, c.transpose(1, 0, 2)):
        d1 = np.abs(arr[:, 1:] - arr[:, :-1])                  # one-pixel steps
        d4 = np.abs(arr[:, 4:] - arr[:, :-4])                  # the same edge over 4 px
        step = np.maximum.reduce([d1[:, 0:-3], d1[:, 1:-2], d1[:, 2:-1], d1[:, 3:]])
        k = d4.argmax(axis=2)[..., None]                       # judge each spot on its strongest colour channel
        d4c, stc = np.take_along_axis(d4, k, 2)[..., 0], np.take_along_axis(step, k, 2)[..., 0]
        m = d4c >= STRONG_EDGE
        ratios.append(stc[m] / d4c[m])
    r = np.concatenate(ratios)
    return int(r.size), (float((r >= CRISP_STEP).mean()) if r.size else 0.0)


def two_tone_share(im, region):
    """Share of the region's pixels in its two most common brightness levels (64 levels) of a 1080x1920 RGB image."""
    a = np.asarray(im, dtype=np.float32)
    sx, sy = a.shape[1] / 1080.0, a.shape[0] / 1920.0
    x0, y0, x1, y1 = [int(round(v)) for v in (region[0] * sx, region[1] * sy, region[2] * sx, region[3] * sy)]
    c = a[max(0, y0):max(0, y1), max(0, x0):max(0, x1)]
    if c.shape[0] < 4 or c.shape[1] < 4:
        return 0.0
    Y = 0.299 * c[..., 0] + 0.587 * c[..., 1] + 0.114 * c[..., 2]
    hist = np.histogram(Y, bins=64, range=(0, 256))[0]
    return float(np.sort(hist)[-2:].sum() / max(1, hist.sum()))


def classify_region(im, region):
    """("graphic" or "soft", crisp share, two-tone share) for the part of a detection inside a band (see above)."""
    n, crisp = edge_crispness(im, region)
    tone = two_tone_share(im, region)
    if n < MIN_EDGES or crisp >= CAMERA_CRISP or tone >= TWO_TONE:
        return "graphic", crisp, tone
    return "soft", crisp, tone


# Camera footage (--camera, --camera-region): sharp video of a person (skin, arms, a desk edge, a microphone) has crisp
# edges too, so inside the camera region crispness says nothing. There a detection counts as an overlay only on overlay
# evidence: TEXT_STROKES or more of its strong edges (a luma step of STROKE_STEP over 2 px) meet an opposite edge within
# STROKE_PAIR px (the two sides of a letter's stroke), or FLAT_CARD or more of its 6 px blocks are flat to 2 levels (a
# drawn card or badge; a camera picture always carries noise). Anything else there is "camera": set aside in camera_hits,
# never a raw hit. Measured on synthetic frames: a crisp camera picture 0.00 to 0.07 paired and 0.00 flat; captions with
# and without an outline 0.86 to 0.97 paired; a plain card 0.997 flat. The same test picks the opening headline (text)
# for the hook check and the overlays checked against the speaker's eyes.
STROKE_STEP, STROKE_PAIR, TEXT_STROKES, MIN_STROKES, FLAT_CARD = 40.0, 28, 0.5, 40, 0.30


def _crop(im, region):
    a = np.asarray(im, dtype=np.float32)
    sx, sy = a.shape[1] / 1080.0, a.shape[0] / 1920.0
    x0, y0, x1, y1 = [int(round(v)) for v in (region[0] * sx, region[1] * sy, region[2] * sx, region[3] * sy)]
    return a[max(0, y0):max(0, y1), max(0, x0):max(0, x1)]


def stroke_share(im, region):
    """(strong edges, share of them paired with an opposite edge within STROKE_PAIR px) in region of a 1080x1920 image."""
    c = _crop(im, region)
    if c.shape[0] < 6 or c.shape[1] < 6:
        return 0, 0.0
    Y = 0.299 * c[..., 0] + 0.587 * c[..., 1] + 0.114 * c[..., 2]
    events = paired = 0
    for A in (Y, Y.T):
        g = A[:, 2:] - A[:, :-2]
        s = np.where(g >= STROKE_STEP, 1, np.where(g <= -STROKE_STEP, -1, 0))
        start = (s != 0) & np.concatenate([np.ones((s.shape[0], 1), bool), s[:, 1:] != s[:, :-1]], axis=1)
        rr, cc = np.nonzero(start)   # one event per run of same-sign edge pixels, in row order
        if not rr.size:
            continue
        sign, pos = s[rr, cc], rr * (A.shape[1] + STROKE_PAIR + 10) + cc   # rows never pair with each other
        opp = (sign[1:] != sign[:-1]) & (np.diff(pos) <= STROKE_PAIR)
        p = np.zeros(rr.size, bool)
        p[1:] |= opp
        p[:-1] |= opp
        events, paired = events + rr.size, paired + int(p.sum())
    return events, (paired / events if events else 0.0)


def flat_share(im, region, k=6):
    """Share of region's k x k blocks whose every channel stays within 2 levels (a drawn fill) of a 1080x1920 image."""
    c = _crop(im, region)
    h, w = (c.shape[0] // k) * k, (c.shape[1] // k) * k
    if h < k or w < k:
        return 0.0
    b = c[:h, :w].reshape(h // k, k, w // k, k, 3)
    return float(((b.max(axis=(1, 3)) - b.min(axis=(1, 3))).max(axis=-1) <= 2).mean())


def is_text(im, region):
    n, share = stroke_share(im, region)
    return n >= MIN_STROKES and share >= TEXT_STROKES


def overlay_evidence(im, region):
    """True when region holds text or a drawn flat fill (see above), whatever is behind it."""
    return is_text(im, region) or flat_share(im, region) >= FLAT_CARD


def _inside_share(box, region):
    """Share of box's area inside region (0 when box has no area)."""
    w = max(0, min(box[2], region[2]) - max(box[0], region[0]))
    h = max(0, min(box[3], region[3]) - max(box[1], region[1]))
    area = max(0, box[2] - box[0]) * max(0, box[3] - box[1])
    return (w * h / area) if area else 0.0


def classify_hit(im, region, camera=None):
    """classify_region, except inside the camera region (camera: [x0, y0, x1, y1] or None): "graphic" on overlay
    evidence, else "camera"."""
    if camera and _inside_share(region, camera) >= 0.5:
        n, crisp = edge_crispness(im, region)
        return ("graphic" if overlay_evidence(im, region) else "camera"), crisp, two_tone_share(im, region)
    return classify_region(im, region)


HOOK_TOL = 8   # px a headline may reach past its hook zone


def _merge(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def headline_block(text_boxes):
    """The largest block of text lines: the biggest box grown by every box within 60 px below or above and 120 px aside."""
    if not text_boxes:
        return None
    rest = sorted(text_boxes, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1]))
    block, rest = list(rest[0]), rest[1:]
    grown = True
    while grown:
        grown = False
        for b in list(rest):
            if b[1] <= block[3] + 60 and b[3] >= block[1] - 60 and b[0] <= block[2] + 120 and b[2] >= block[0] - 120:
                block, grown = _merge(block, b), True
                rest.remove(b)
    return block


def hook_gap(box, zone):
    """{side: px} by which box reaches past zone on each side, past HOOK_TOL."""
    gap = {"above": zone[1] - box[1], "below": box[3] - zone[3], "left of": zone[0] - box[0], "right of": box[2] - zone[2]}
    return {k: int(round(v)) for k, v in gap.items() if v > HOOK_TOL}


def _hook_and_eyes(sampled, frame_boxes, hook_seconds, cap_top, vision_on):
    """From the full-size frames: the opening headline per frame (text above cap_top in the first hook_seconds) and the
    overlay boxes over a speaker's eyes (Apple Vision landmark outlines, see vision.py). Returns (headlines [(t, box)],
    eye hits [(t, box, [(eye, share)], found_at)], eyes summary)."""
    times = [t for t, _, _ in sampled]
    faces = [[] for _ in sampled]
    note = "turned off (--no-vision)"
    if vision_on:
        try:
            res, why = vision.landmarks([p for _, _, p in sampled])
        except Exception as exc:   # never let the optional pass stop the scan
            res, why = None, f"the Vision pass failed ({type(exc).__name__})"
        if res is not None:
            for i, (_, _, p) in enumerate(sampled):
                with Image.open(p) as shot:
                    w, h = shot.size
                faces[i] = vision.scale_faces(res.get(p, []), 1080.0 / w, 1920.0 / h)
            note = None
        else:
            note = why
    carried = vision.carry_faces(times, faces) if note is None else [([], None)] * len(times)
    headlines, eye_hits = [], []
    for i, (t, boxes) in enumerate(frame_boxes):
        fs, found_at = carried[i]
        opening = t <= hook_seconds
        if not boxes or not (opening or fs):
            continue
        im = Image.open(sampled[i][2]).convert("RGB")
        text = [b for b in boxes if is_text(im, b)]
        if opening:
            block = headline_block([b for b in text if b[3] <= cap_top])
            if block:
                headlines.append((t, block))
        if fs:
            # only text or a drawn fill counts: a bare eye or brow has no paired strokes and no flat fill
            over = [b for b in boxes if b in text or flat_share(im, b) >= FLAT_CARD]
            for _, label, box, hit in vision.eye_problems(fs, [("overlay", b) for b in over]):
                eye_hits.append((t, box, hit, found_at))
    eyes = {"checked": note is None, "detector": "apple-vision-face-landmarks" if note is None else None,
            "frames_with_faces": sum(1 for f in faces if f), "frames_scanned": len(sampled),
            "note": ("Eyes from Apple Vision's face landmark outlines; a frame where Vision found no face uses the nearest "
                     f"frame's within {vision.EYE_CARRY:g} s, and frames with no face near them are not checked" if note is None
                     else f"Eyes not checked: {note}; inspect the stills")}
    return headlines, eye_hits, eyes


def _face_detector():
    """OpenCV's bundled frontal-face detector, or (None, why) when OpenCV is missing or incomplete. Never required."""
    try:
        import cv2
    except Exception:
        return None, "OpenCV is not installed (optional: pip install opencv-python-headless)"
    try:
        casc = cv2.CascadeClassifier(os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml"))
        if casc.empty():
            return None, "OpenCV's face model did not load"
    except Exception as exc:   # an OpenCV build without the bundled models (cv2.data), for example
        return None, f"OpenCV's face detector could not start ({type(exc).__name__})"
    return (cv2, casc), None


def _detect_faces(det, im540):
    """Face boxes on 1080x1920 for one 540x960 frame. A box whose middle holds almost no skin-coloured pixels (by colour
    only, Cr/Cb, above a low brightness floor) is dropped: on dark graphics the detector finds large false faces. A face
    in a very dark shot can be dropped too; the report says faces are not fully checked either way."""
    cv2, casc = det
    rgb = np.asarray(im540)
    g = cv2.equalizeHist(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
    found = casc.detectMultiScale(g, scaleFactor=1.1, minNeighbors=8, minSize=(36, 36))
    out = []
    for (x, y, w, h) in (found if len(found) else []):
        mid = cv2.cvtColor(np.ascontiguousarray(rgb[y + h // 4:y + h - h // 4, x + w // 4:x + w - w // 4]), cv2.COLOR_RGB2YCrCb)
        lum, cr, cb = mid[..., 0].astype(int), mid[..., 1].astype(int), mid[..., 2].astype(int)
        if ((lum >= 40) & (cr >= 133) & (cr <= 173) & (cb >= 77) & (cb <= 127)).mean() >= 0.2:
            out.append([int(x) * 2, int(y) * 2, int(x + w) * 2, int(y + h) * 2])
    return out


def _scan_boxes(feats, sampled, layout):
    """Per sampled frame, the crisp text/graphic boxes the scan finds: ([(t, boxes)], [(t, area)], layout used)."""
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
    for i, (t, _, _) in enumerate(sampled):
        boxes = _extract_overlay_boxes(feats[i], dyn_masks[i], effective_layout)
        frame_boxes.append((t, boxes))
        activity_by_t.append((t, sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes)))
    return frame_boxes, activity_by_t, effective_layout


def audit_video(
    video_path,
    apps=("instagram", "tiktok", "youtube"),
    every=0.5,
    profiles_path=None,
    layout="auto",
    save_stills_path=None,
    faces=True,
    camera=None,
    hook_seconds=3.0,
    vision_on=True,
):
    """Run the automated safe-zone scan on video_path and return the audit dict: raw hits needing review, never a verdict.

    camera: [x0, y0, x1, y1] on 1080x1920 where the picture is camera footage ([0, 0, 1080, 1920] for full-frame
    footage), or None. hook_seconds: the opening window searched for the headline. vision_on: the Apple Vision eye pass."""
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

        feats = [_compute_frame_features(im) for _, im, _ in sampled]
        det, face_note = _face_detector() if faces else (None, "turned off (--no-faces)")
        face_boxes = []
        if det:
            try:
                face_boxes = [(t, _detect_faces(det, im)) for t, im, _ in sampled]
            except Exception as exc:
                det, face_note, face_boxes = None, f"OpenCV's face detector failed ({type(exc).__name__})", []

        for app in apps:
            assert app in P["profiles"], f"unknown app {app}; known: {list(P['profiles'])}"
        bands = {app: {**P["profiles"][app], "left": P["left"], "right": P["right"], "colTop": P["colTop"]} for app in apps}
        frame_boxes, activity_by_t, effective_layout = _scan_boxes(feats, sampled, layout)

        # Judge every detection on its own full-size frame, once per app and band it crosses (one frame in memory at a time)
        judged = {}
        for i, (t, boxes) in enumerate(frame_boxes):
            todo = [(j, b, app, zone) for j, b in enumerate(boxes) for app in apps
                    for zone, _, _ in _evaluate_box_against_profile(b, bands[app])]
            if not todo:
                continue
            im = Image.open(sampled[i][2]).convert("RGB")
            for j, b, app, zone in todo:
                judged[(i, j, app, zone)] = classify_hit(im, _band_region(zone, b, bands[app]), camera)

        cap_top = ((P["profiles"].get("all") or {}).get("zones") or {}).get("captions", [0, 1120])[1]
        headlines, eye_hits, eyes = _hook_and_eyes(sampled, frame_boxes, hook_seconds, cap_top, vision_on)

    platforms_out = {}
    for app in apps:
        S = bands[app]
        prof = P["profiles"][app]
        Z = prof.get("zones") or {}
        label = labels.get(app, app.title())

        # Cluster detections across time: one cluster holds one zone and one label (graphic, soft or face), so a crisp
        # caption is never folded into a soft camera hit in the same band.
        clusters = []  # list of dicts
        for source, per_frame in (("scan", frame_boxes), ("face", face_boxes)):
            for i, (t, boxes) in enumerate(per_frame):
                for j, b in enumerate(boxes):
                    for zone, sev, intr in _evaluate_box_against_profile(b, S):
                        kind, crisp, tone = judged[(i, j, app, zone)] if source == "scan" else ("face", None, None)
                        matched = None
                        for cl in clusters:
                            if cl["zone"] == zone and cl["_kind"] == kind and (t - cl["t_end"]) <= max(every * 2.2, 1.2):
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
                                "_kind": kind,
                                "_n": 1,
                                "_crisp": crisp,
                                "_tone": tone,
                            })
                        else:
                            matched["t_end"] = t
                            matched["_n"] += 1
                            if crisp is not None:
                                matched["_crisp"], matched["_tone"] = max(matched["_crisp"], crisp), max(matched["_tone"], tone)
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
                "kind": "measured",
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
                "kind": "measured",
                "_intrusion": 10,
            })

        camera_hits = [{"zone": cl["zone"], "t_start": round(cl["t_start"], 2), "t_end": round(cl["t_end"], 2),
                        "bbox": cl["bbox"]} for cl in clusters if cl["_kind"] == "camera"]
        clusters = [cl for cl in clusters if cl["_kind"] != "camera"]

        # The opening headline against this app's hook zone: the frame where the text block is largest.
        hook = {"checked": False, "note": f"no headline text found in the first {hook_seconds:g} s: check the hook by eye"}
        if headlines and Z.get("hook"):
            t_h, box_h = max(headlines, key=lambda x: (x[1][2] - x[1][0]) * (x[1][3] - x[1][1]))
            far = hook_gap(box_h, Z["hook"])
            hook = {"checked": True, "t": t_h, "box": box_h, "zone": Z["hook"], "inside": not far}
            if far:
                ts = [t for t, b in headlines if hook_gap(b, Z["hook"])]
                where = ", ".join(f"{v} px {k}" for k, v in far.items())
                clusters.append({"zone": "hook_placement", "severity": "fail" if max(far.values()) >= 16 else "warn",
                                 "t_start": min(ts), "t_end": max(ts), "t_peak": t_h, "bbox": box_h, "_intrusion": max(far.values()),
                                 "_kind": "graphic", "_n": len(ts), "_crisp": None, "_tone": None,
                                 "_msg": (f"Opening headline spans x={box_h[0]}-{box_h[2]}, y={box_h[1]}-{box_h[3]}, outside the {label} "
                                          f"hook zone {Z['hook']}: {where} it.",
                                          f"Move the headline inside the hook zone (x={Z['hook'][0]}-{Z['hook'][2]}, y={Z['hook'][1]}-{Z['hook'][3]}).")})
        # Overlays over the speaker's eyes (the same for every app; listed under each so each column shows it).
        eye_cl = []
        for t, box, hit, found_at in eye_hits:
            m = next((c for c in eye_cl if t - c["t_end"] <= max(every * 2.2, 1.2) and _boxes_overlap_similar(c["bbox"], box)), None)
            share = max(s for _, s in hit)
            if m:
                m["t_end"] = t
                m["_n"] += 1
                if share > m["_intrusion"] / 100.0:
                    m.update(t_peak=t, bbox=list(box), _intrusion=int(round(share * 100)), _hit=hit, _found=found_at)
                continue
            eye_cl.append({"zone": "eyeline", "severity": "fail", "t_start": t, "t_end": t, "t_peak": t, "bbox": list(box),
                           "_intrusion": int(round(share * 100)), "_kind": "graphic", "_n": 1, "_crisp": None, "_tone": None,
                           "_hit": hit, "_found": found_at})
        for c in eye_cl:
            eyes_s = " and ".join(f"{'left' if e == 'leftEye' else 'right'} eye ({s:.0%})" for e, s in c["_hit"])
            seen = "" if c["_found"] == c["t_peak"] else f" (eyes as Vision found them at {c['_found']:.2f} s: the face is hidden here)"
            c["_msg"] = (f"Overlay x={c['bbox'][0]}-{c['bbox'][2]}, y={c['bbox'][1]}-{c['bbox'][3]} covers the speaker's {eyes_s} of "
                         f"Apple Vision's eye outline{seen}.",
                         "Move the overlay off the eyes: above the brows, beside the face, or into the caption zone.")
        clusters += eye_cl

        for cl in clusters:
            if cl["_kind"] == "face" and (cl["_n"] < 2 or cl["zone"] == "side_bleed"):
                continue   # one sampled frame only is most likely the detector's mistake; faces are checked against the apps' UI, not the edge margin
            msg, fix = cl.get("_msg") or _issue_copy(cl["zone"], cl["bbox"], cl["_intrusion"], label, S, Z)
            kind, crisp = cl["_kind"], cl["_crisp"]
            if kind == "face":
                msg = "Face (found by OpenCV, which can be wrong) " + msg[len("Text/graphic "):]
                fix = "Open the frame: if it is a face the viewer must see, move it out of the band; else note it as not a face."
            elif kind == "soft":
                msg = "Soft edges (the camera picture, or soft/upscaled text) " + msg[len("Text/graphic "):]
                fix = "Open the frame at each time in this span: if any of it is text or a graphic, " + fix[0].lower() + fix[1:]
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
                "kind": kind,
                **({"crisp": round(crisp, 3), "two_tone": round(cl["_tone"], 3)} if crisp is not None else {}),
                "_intrusion": cl["_intrusion"],
            })

        order = {"measured": 0, "graphic": 1, "face": 2, "soft": 3}
        issues.sort(key=lambda it: (order.get(it.get("kind"), 1), 0 if it["severity"] == "fail" else 1, it["t_start"], -it.get("_intrusion", 0)))
        for idx, it in enumerate(issues, 1):
            it["id"] = idx

        rec = _pick_recommended_times(duration, issues, activity_by_t)
        # Strip internal helper keys
        clean_issues = [{k: v for k, v in it.items() if not k.startswith("_")} for it in issues]
        kinds = {k: sum(1 for it in clean_issues if it.get("kind") == k) for k in ("graphic", "soft", "face", "measured")}
        platforms_out[app] = {
            # A raw scan never says PASS or FAIL: only a verified issues.json does (SKILL.md).
            "status": "NEEDS REVIEW" if clean_issues else "NO RAW HITS",
            "raw_hits": len(clean_issues),
            "kinds": kinds,
            "issues": clean_issues,
            "recommended_times": rec,
            "hook": hook,
            "camera_hits": camera_hits,
        }

    return {
        "verified": False,
        "reviewer": "automated",
        "camera": {"region": list(camera) if camera else None,
                   "note": ("Inside the camera region a detection is a raw hit only on overlay evidence (text strokes or a "
                            "flat drawn fill); the rest is listed under each platform's camera_hits, not judged") if camera
                   else "No camera region given (--camera / --camera-region): sharp camera footage can show as text/graphic hits"},
        "eyes": eyes,
        "faces": {
            "checked": bool(det),
            "detector": "opencv-haar-frontalface" if det else None,
            "frames_with_faces": sum(1 for _, b in face_boxes if b),
            "frames_scanned": len(sampled),
            "note": ("Faces found by OpenCV's frontal-face detector: it misses drawn, turned, small or covered faces and can "
                     "mistake other shapes for one; inspect the stills" if det else f"Faces not checked: {face_note}; inspect the stills"),
        },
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
    ap.add_argument("--no-faces", action="store_true", help="Skip the optional OpenCV face pass")
    ap.add_argument("--camera", action="store_true", help="The whole frame is camera footage (a talking head): see camera_hits")
    ap.add_argument("--camera-region", metavar="X0,Y0,X1,Y1", help="Only this part of the 1080x1920 frame is camera footage")
    ap.add_argument("--hook-seconds", type=float, default=3.0, help="Opening window searched for the headline (default: 3)")
    ap.add_argument("--no-vision", action="store_true", help="Skip the Apple Vision eye pass (macOS)")
    a = ap.parse_args()
    camera = [0, 0, 1080, 1920] if a.camera else None
    if a.camera_region:
        camera = [float(v) for v in a.camera_region.split(",")]
        assert len(camera) == 4 and camera[0] < camera[2] and camera[1] < camera[3], "--camera-region takes X0,Y0,X1,Y1 on 1080x1920"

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
        faces=not a.no_faces,
        camera=camera,
        hook_seconds=a.hook_seconds,
        vision_on=not a.no_vision,
    )

    out_json = os.path.join(a.out, "audit.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)

    v = result["video"]
    audio_str = f"{v['lufs']} LUFS / {v['peak_dbfs']} dBFS" if v["lufs"] is not None else "no audio"
    print(f"Audited: {v['name']} ({v['width']}x{v['height']}, {v['fps']} fps, {v['frames']} fr, {v['duration']:.2f}s, {audio_str})")
    print(f"Layout mode: {v['layout_detected']} | Frames scanned: {v['frames_scanned']}")
    print("Raw scan, not verified: hits are for you to check on the frames, not PASS or FAIL.")
    for app, data in result["platforms"].items():
        k = data["kinds"]
        if data["issues"]:
            parts = [f"{k['graphic']} text/graphic", f"{k['soft']} soft edges (camera picture, or soft/upscaled text)"]
            parts += [f"{k['face']} face"] if k["face"] else []
            parts += [f"{k['measured']} size/aspect"] if k["measured"] else []
            print(f"  {app:10s}  NEEDS REVIEW  {data['raw_hits']} raw hits: {', '.join(parts)}  hero={data['recommended_times']['hero']}s")
        else:
            print(f"  {app:10s}  NO RAW HITS  (not verified)  hero={data['recommended_times']['hero']}s")
        shown = [it for it in data["issues"] if it.get("kind") != "soft"][:6]
        shown += [it for it in data["issues"] if it.get("kind") == "soft"][:max(0, 4 - len(shown))]
        for it in shown:
            print(f"    #{it['id']} [{it.get('kind', 'graphic')}] {it['t_start']:.1f}-{it['t_end']:.1f}s {it['zone']}: {it['message']}")
        if len(data["issues"]) > len(shown):
            print(f"    ... {len(data['issues']) - len(shown)} more in audit.json")
        hk = data["hook"]
        print(f"    hook: headline {hk['box']} at {hk['t']:.2f} s " + ("inside" if hk["inside"] else "OUTSIDE") + f" the hook zone {hk['zone']}"
              if hk["checked"] else f"    hook NOT CHECKED: {hk['note']}")
        if data["camera_hits"]:
            print(f"    camera: {len(data['camera_hits'])} detections in the camera picture set aside (camera_hits in audit.json)")
    print(f"Camera: {result['camera']['note']}")
    print(f"Eyes: {result['eyes']['note']}" + (f" ({result['eyes']['frames_with_faces']} of {result['eyes']['frames_scanned']} frames had a face)" if result["eyes"]["checked"] else ""))
    print(f"Faces: {result['faces']['note']}" + (f" ({result['faces']['frames_with_faces']} of {result['faces']['frames_scanned']} frames had one)" if result["faces"]["checked"] else ""))
    print("Next: open inspect-frames.png and every hit's frame, then write a verified issues.json (SKILL.md) before saying PASS or FAIL.")
    print(f"Wrote: {out_json}")
    if stills_path:
        print(f"Wrote: {stills_path}")


if __name__ == "__main__":
    main()
