#!/usr/bin/env python3
"""Render platform-safe 9:16 MP4s from clean footage + .srt/.ass subtitles (and optional hook text).

  python3 render_subtitled.py --video clean.mp4 --subtitles subs.srt --out-dir ./clip-safe-export
          [--name clip] [--hook-text "Stop doing this"] [--hook-duration 3.0]
          [--apps instagram,tiktok,youtube] [--profiles FILE] [--font Arial]
          [--font-size 62] [--crf 17] [--no-review]

Renders crisp Pillow RGBA PNG overlays strictly inside each platform's zones.captions and
zones.hook boxes from scripts/profiles.json, composites them with FFmpeg's built-in overlay
filter (no libass or libfreetype required), writes H.264 MP4s into
<out-dir>/{instagram,tiktok,youtube}/, and builds ONE final <out-dir>/review.png.
"""
import argparse
import os
import re
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from audit import load_profiles, probe_video
from review_png import build_review_png, load_font, text_width


def _parse_timecode(s):
    s = s.strip().replace(",", ".")
    parts = s.split(":")
    if len(parts) == 3:
        h, m, sec = parts
        return int(h) * 3600 + int(m) * 60 + float(sec)
    if len(parts) == 2:
        m, sec = parts
        return int(m) * 60 + float(sec)
    return float(s)


def parse_subtitles(path):
    """Parse .srt or .ass subtitles into a sorted list of (start_sec, end_sec, plain_text)."""
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = f.read()

    ext = os.path.splitext(path)[1].lower()
    cues = []

    if ext == ".ass" or "[Events]" in raw:
        in_events = False
        fields = None
        for line in raw.splitlines():
            s = line.strip()
            if s.startswith("["):
                in_events = (s.lower() == "[events]")
                continue
            if not in_events:
                continue
            if s.lower().startswith("format:"):
                fields = [x.strip().lower() for x in s.split(":", 1)[1].split(",")]
            elif s.lower().startswith("dialogue:"):
                body = s.split(":", 1)[1].lstrip()
                ncols = len(fields) if fields else 10
                parts = body.split(",", ncols - 1)
                if fields and len(parts) >= len(fields):
                    row = dict(zip(fields, parts))
                    st = _parse_timecode(row.get("start", "0:00:00.00"))
                    et = _parse_timecode(row.get("end", "0:00:01.00"))
                    txt = row.get("text", "")
                elif len(parts) >= 10:
                    st = _parse_timecode(parts[1])
                    et = _parse_timecode(parts[2])
                    txt = parts[9]
                else:
                    continue
                txt = re.sub(r"\{[^}]*\}", "", txt)
                txt = txt.replace("\\N", " ").replace("\\n", " ")
                txt = re.sub(r"\s+", " ", txt).strip()
                if txt and et > st:
                    cues.append((st, et, txt))
    else:
        blocks = re.split(r"\r?\n\s*\r?\n", raw.strip())
        time_re = re.compile(r"(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})")
        for blk in blocks:
            lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
            if not lines:
                continue
            t_idx = None
            st = et = 0.0
            for i, ln in enumerate(lines):
                m = time_re.search(ln)
                if m:
                    t_idx = i
                    st = _parse_timecode(m.group(1))
                    et = _parse_timecode(m.group(2))
                    break
            if t_idx is None:
                continue
            txt = " ".join(lines[t_idx + 1:])
            txt = re.sub(r"<[^>]+>", "", txt)
            txt = re.sub(r"\s+", " ", txt).strip()
            if txt and et > st:
                cues.append((st, et, txt))

    cues.sort(key=lambda x: (x[0], x[1]))
    # Prevent single-frame overlap at exact touching boundaries (e.g. 2.000 -> 2.000)
    normalized = []
    for idx, (st, et, txt) in enumerate(cues):
        if idx + 1 < len(cues):
            next_st = cues[idx + 1][0]
            if et >= next_st - 0.004:
                et = max(st + 0.02, next_st - 0.005)
        normalized.append((st, et, txt))
    return normalized


def _load_overlay_font(font_spec, size):
    sz = max(12, int(round(size)))
    if font_spec and os.path.isfile(font_spec):
        try:
            return ImageFont.truetype(font_spec, sz)
        except Exception:
            pass
    return load_font(sz, bold=True)


def _wrap_balanced(text, font, max_px):
    """Wrap text into balanced lines that stay strictly inside max_px."""
    words = text.split()
    if not words:
        return []
    lines = []
    cur = words[0]
    for w in words[1:]:
        cand = cur + " " + w
        if text_width(font, cand) <= max_px:
            cur = cand
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)

    # Rebalance 2 lines to avoid a lone orphan word on line 2
    if len(lines) == 2 and len(words) >= 3:
        best = lines
        best_diff = abs(text_width(font, lines[0]) - text_width(font, lines[1]))
        for split in range(1, len(words)):
            a = " ".join(words[:split])
            b = " ".join(words[split:])
            wa, wb = text_width(font, a), text_width(font, b)
            if wa <= max_px and wb <= max_px:
                diff = abs(wa - wb)
                if diff < best_diff:
                    best_diff = diff
                    best = [a, b]
        lines = best
    return lines


def _measure_block(draw, lines, font, stroke_w, line_gap):
    """Measure per-line bounding boxes and total width/height including stroke."""
    metrics = []
    max_w = 0
    total_h = 0
    for idx, ln in enumerate(lines):
        bbox = draw.textbbox((0, 0), ln, font=font, stroke_width=stroke_w)
        lw = bbox[2] - bbox[0]
        lh = bbox[3] - bbox[1]
        metrics.append((ln, bbox, lw, lh))
        max_w = max(max_w, lw)
        total_h += lh + (line_gap if idx > 0 else 0)
    return metrics, max_w, total_h


def render_caption_png(text, zone_box, font_spec, font_size, out_path):
    """Render a transparent RGBA PNG strictly sized to zone_box [x0, y0, x1, y1]."""
    x0, y0, x1, y1 = [int(v) for v in zone_box]
    box_w, box_h = max(1, x1 - x0), max(1, y1 - y0)
    pad_x, pad_top, pad_bot = 20, 10, 14
    max_px = max(120, box_w - 2 * pad_x)
    max_h = max(60, box_h - pad_top - pad_bot)

    img = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    use_size = int(font_size)
    while True:
        font = _load_overlay_font(font_spec, use_size)
        stroke_w = max(4, int(round(use_size * 0.09)))
        line_gap = max(8, int(round(use_size * 0.22)))
        lines = _wrap_balanced(text, font, max_px - stroke_w * 2)
        metrics, max_w, total_h = _measure_block(draw, lines, font, stroke_w, line_gap)
        if (total_h + 6 <= max_h and max_w <= max_px) or use_size <= 30:
            break
        use_size = max(30, int(round(use_size * 0.88)))

    # Bottom-aligned inside the caption sweet spot so text stays far above the bottom danger band
    cur_y = max(pad_top, box_h - pad_bot - total_h - 4)
    for ln, bbox, lw, lh in metrics:
        tx = int(round((box_w - lw) / 2.0 - bbox[0]))
        ty = int(round(cur_y - bbox[1]))
        # Subtle drop shadow
        draw.text(
            (tx, ty + 4), ln, font=font,
            fill=(0, 0, 0, 185), stroke_width=stroke_w + 1, stroke_fill=(0, 0, 0, 175),
        )
        # Crisp bold white caption with dark outline
        draw.text(
            (tx, ty), ln, font=font,
            fill=(255, 255, 255, 255), stroke_width=stroke_w, stroke_fill=(13, 17, 23, 255),
        )
        cur_y += lh + line_gap

    img.save(out_path)
    return x0, y0


def render_hook_png(text, zone_box, font_spec, font_size, out_path):
    """Render a transparent RGBA PNG hook banner strictly sized to zone_box [x0, y0, x1, y1]."""
    x0, y0, x1, y1 = [int(v) for v in zone_box]
    box_w, box_h = max(1, x1 - x0), max(1, y1 - y0)
    margin_x, margin_y = 14, 12
    pill_px, pill_py = 24, 16
    max_text_w = max(120, box_w - 2 * (margin_x + pill_px))
    max_text_h = max(60, box_h - 2 * (margin_y + pill_py))

    img = Image.new("RGBA", (box_w, box_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    use_size = int(round(font_size * 1.12))
    while True:
        font = _load_overlay_font(font_spec, use_size)
        stroke_w = max(4, int(round(use_size * 0.08)))
        line_gap = max(8, int(round(use_size * 0.22)))
        lines = _wrap_balanced(text, font, max_text_w - stroke_w * 2)
        metrics, max_w, total_h = _measure_block(draw, lines, font, stroke_w, line_gap)
        if (total_h <= max_text_h and max_w <= max_text_w) or use_size <= 32:
            break
        use_size = max(32, int(round(use_size * 0.88)))

    pill_w = min(box_w - 2 * margin_x, max_w + 2 * pill_px)
    pill_h = min(box_h - 2 * margin_y, total_h + 2 * pill_py)
    px0 = int(round((box_w - pill_w) / 2.0))
    py0 = int(round(max(margin_y, (box_h - pill_h) / 2.0)))
    draw.rounded_rectangle(
        [px0, py0, px0 + pill_w, py0 + pill_h],
        radius=18,
        fill=(13, 17, 23, 185),
        outline=(250, 204, 21, 180),
        width=2,
    )

    cur_y = py0 + int(round((pill_h - total_h) / 2.0))
    for ln, bbox, lw, lh in metrics:
        tx = int(round((box_w - lw) / 2.0 - bbox[0]))
        ty = int(round(cur_y - bbox[1]))
        draw.text(
            (tx, ty + 3), ln, font=font,
            fill=(0, 0, 0, 170), stroke_width=stroke_w + 1, stroke_fill=(0, 0, 0, 160),
        )
        draw.text(
            (tx, ty), ln, font=font,
            fill=(255, 255, 255, 255), stroke_width=stroke_w, stroke_fill=(13, 17, 23, 255),
        )
        cur_y += lh + line_gap

    img.save(out_path)
    return x0, y0


def _has_audio_stream(video_path):
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type", "-of", "csv=p=0", video_path],
        capture_output=True, text=True,
    )
    return bool(res.stdout.strip())


def render_platform(video_path, overlays, filter_script_path, out_mp4, width, height, crf=17, has_audio=True):
    """Composite RGBA PNG overlays onto video_path using FFmpeg's universal built-in overlay filter."""
    os.makedirs(os.path.dirname(os.path.abspath(out_mp4)), exist_ok=True)
    tmp_mp4 = out_mp4 + ".part.mp4"

    cmd = ["ffmpeg", "-v", "error", "-y", "-i", video_path]
    for ov in overlays:
        cmd += ["-i", ov["path"]]

    fc_lines = []
    if (width, height) != (1080, 1920):
        fc_lines.append("[0:v]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,format=rgba[v0]")
    else:
        fc_lines.append("[0:v]format=rgba[v0]")

    cur = "v0"
    for idx, ov in enumerate(overlays):
        inp = idx + 1
        nxt = f"v{inp}"
        enable_expr = "+".join(f"between(t,{st:.3f},{et:.3f})" for st, et in ov["intervals"])
        fc_lines.append(
            f"[{cur}][{inp}:v]overlay={ov['x']}:{ov['y']}:format=auto:eof_action=repeat:enable='{enable_expr}'[{nxt}]"
        )
        cur = nxt

    fc_lines.append(f"[{cur}]scale=out_color_matrix=bt709:out_range=tv,format=yuv420p[vout]")
    with open(filter_script_path, "w", encoding="utf-8") as f:
        f.write(";\n".join(fc_lines) + "\n")

    cmd += ["-/filter_complex", filter_script_path, "-map", "[vout]"]
    if has_audio:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "256k", "-ar", "48000"]
    else:
        cmd += ["-an"]

    cmd += [
        "-c:v", "libx264", "-preset", "slow", "-crf", str(crf),
        "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-movflags", "+faststart",
        tmp_mp4,
    ]

    # Try modern -/filter_complex first (FFmpeg 7+); fall back to -filter_complex_script for older FFmpeg (< 7.0)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 and "/filter_complex" in res.stderr:
        cmd_legacy = [("-filter_complex_script" if x == "-/filter_complex" else x) for x in cmd]
        subprocess.run(cmd_legacy, check=True)
    elif res.returncode != 0:
        raise subprocess.CalledProcessError(res.returncode, cmd, output=res.stdout, stderr=res.stderr)

    os.replace(tmp_mp4, out_mp4)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--video", required=True, help="Clean unrendered/captionless 9:16 source video")
    ap.add_argument("--subtitles", help="Path to .srt or .ass subtitle file")
    ap.add_argument("--out-dir", required=True, help="Single output directory holding instagram/, tiktok/, youtube/, and review.png")
    ap.add_argument("--name", help="Output filename stem (defaults to source video stem)")
    ap.add_argument("--hook-text", help="Optional text hook anchored inside each platform's hook zone")
    ap.add_argument("--hook-duration", type=float, default=3.0, help="Hook display duration in seconds (default: 3.0)")
    ap.add_argument("--apps", default="instagram,tiktok,youtube", help="Comma-separated platforms to render")
    ap.add_argument("--profiles", default=os.path.join(HERE, "profiles.json"), help="Path to profiles.json")
    ap.add_argument("--font", default="Arial", help="Font path or family for captions/hook (default: Arial)")
    ap.add_argument("--font-size", type=int, default=62, help="Caption font size on 1080x1920 (default: 62)")
    ap.add_argument("--crf", type=int, default=17, help="x264 CRF quality (default: 17)")
    ap.add_argument("--no-review", action="store_true", help="Skip generating <out-dir>/review.png")
    a = ap.parse_args()

    if not a.subtitles and not a.hook_text:
        ap.error("Provide --subtitles and/or --hook-text to render.")

    P = load_profiles(a.profiles)
    apps = [x.strip().lower() for x in a.apps.split(",") if x.strip()]
    for app in apps:
        assert app in P["profiles"] and app != "all", f"unknown export app {app}; use instagram, tiktok, youtube"

    meta = probe_video(a.video)
    w, h, dur = meta["width"], meta["height"], float(meta["duration"] or 0.0)
    has_audio = _has_audio_stream(a.video)
    raw_cues = parse_subtitles(a.subtitles) if a.subtitles else []
    cues = [(max(0.0, st), min(dur, et), txt) for st, et, txt in raw_cues if st < dur and et > 0.0]
    name = a.name or os.path.splitext(os.path.basename(a.video))[0]

    os.makedirs(a.out_dir, exist_ok=True)
    rendered = {}

    with tempfile.TemporaryDirectory() as tmp:
        for app in apps:
            Z = P["profiles"][app]["zones"]
            overlays = []

            if a.hook_text and a.hook_text.strip():
                h_end = min(float(a.hook_duration), max(0.2, dur))
                hook_png = os.path.join(tmp, f"{app}_hook.png")
                hx, hy = render_hook_png(a.hook_text.strip(), Z["hook"], a.font, a.font_size, hook_png)
                overlays.append({"path": hook_png, "x": hx, "y": hy, "intervals": [(0.0, h_end)]})

            # Deduplicate unique caption strings so repeated lines share one RGBA PNG input
            by_text = {}
            for st, et, txt in cues:
                by_text.setdefault(txt, []).append((st, et))
            for idx, (txt, intervals) in enumerate(by_text.items()):
                cap_png = os.path.join(tmp, f"{app}_cap_{idx:04d}.png")
                cx, cy = render_caption_png(txt, Z["captions"], a.font, a.font_size, cap_png)
                overlays.append({"path": cap_png, "x": cx, "y": cy, "intervals": intervals})

            script_path = os.path.join(tmp, f"{app}_filter.txt")
            out_mp4 = os.path.join(a.out_dir, app, f"{name}-{app}.mp4")
            print(f"Rendering {app} -> {out_mp4} ({len(overlays)} overlay layer(s)) ...", flush=True)
            render_platform(a.video, overlays, script_path, out_mp4, w, h, crf=a.crf, has_audio=has_audio)
            rendered[app] = out_mp4

    if not a.no_review and all(k in rendered for k in ("instagram", "tiktok", "youtube")):
        review_path = os.path.join(a.out_dir, "review.png")
        print(f"Generating side-by-side review -> {review_path} ...", flush=True)
        build_review_png(
            mode="export",
            video_map={k: rendered[k] for k in ("instagram", "tiktok", "youtube")},
            out_path=review_path,
            title=name,
            profiles_path=a.profiles,
        )
        print(f"Wrote: {review_path}", flush=True)

    print("Done.")
    print(f"Next: one post caption per app, {a.out_dir}/<app>/{name}-<app>-caption.txt, drafted from the subtitles and hook "
          "(SKILL.md, \"Post captions\"); verify_exports.py lists any that are missing.")


if __name__ == "__main__":
    main()
