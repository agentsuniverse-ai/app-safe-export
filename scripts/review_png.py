#!/usr/bin/env python3
"""Generate ONE polished side-by-side review.png across Instagram Reels, TikTok, and YouTube Shorts.

Audit Mode (1 rendered video checked across all 3 platforms):
  python3 review_png.py --mode audit --video path/to/video.mp4 --out path/to/review.png
          [--issues issues.json] [--times 0.5,4.0,9.0] [--hero-time 4.0]
          [--zones | --no-zones] [--title "My Video"] [--profiles FILE]

Export Mode (3 platform-specific rendered videos verified side by side):
  python3 review_png.py --mode export --instagram ig.mp4 --tiktok tt.mp4 --youtube yt.mp4
          --out path/to/review.png [--issues issues.json] [--times 0.5,4.0,9.0]
          [--zones | --no-zones] [--title "My Video"] [--profiles FILE]

When --issues is omitted, review_png.py runs audit.py's automated scanner in-process. Only an issues.json written after
looking, marked "reviewer": "agent" (or "verified": true) and with no platform status left at NEEDS REVIEW or NO RAW
HITS, is drawn as PASS / WARN / FAIL. Anything else is drawn as NEEDS REVIEW with its raw hits: never PASS, FAIL, CLEAN
or EXPORT FAILED.

Accepted issues.json schema (also accepts audit.py's audit.json directly):
{
  "title": "Optional Title",
  "reviewer": "agent",
  "hero_time": 4.5,
  "strip_times": [1.0, 4.5, 12.0],
  "platforms": {
    "instagram": {
      "status": "FAIL",
      "hero_time": 4.5,
      "strip_times": [1.0, 4.5, 12.0],
      "issues": [
        {
          "id": 1,
          "severity": "fail",
          "zone": "bottom_danger",
          "t_start": 3.5,
          "t_end": 7.0,
          "t_peak": 4.5,
          "bbox": [180, 1470, 900, 1590],
          "message": "Captions cross Instagram bottom UI band.",
          "fix": "Lift captions into y=1180-1460."
        }
      ],
      "notes": ["Optional bullet note shown below checks."]
    },
    "tiktok": { ... },
    "youtube": { ... }
  }
}
"""
import argparse
import datetime
import json
import os
import sys

from PIL import Image, ImageDraw, ImageFont

LANCZOS = getattr(Image, "Resampling", Image).LANCZOS

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from audit import audit_video, extract_frame_at, load_profiles, probe_video

PLATFORMS = ("instagram", "tiktok", "youtube")
BRAND_ACCENT = {
    "instagram": (225, 48, 108),   # #E1306C
    "tiktok": (37, 244, 238),      # #25F4EE
    "youtube": (255, 59, 48),      # #FF3B30
}
ZONE_TITLES = {
    "top_danger": "Top Bar",
    "bottom_danger": "Bottom UI",
    "right_ui_l_zone": "Right UI L-Zone",
    "side_bleed": "Side Margin",
    "caption_placement": "Captions",
    "hook_placement": "Hook Zone",
    "eyeline": "Eyeline",
    "image_placement": "Graphic Zone",
    "aspect_ratio": "Aspect / Res",
    "parity": "Export Parity",
}

BG_CANVAS = (13, 17, 23)        # #0D1117
BG_HEADER = (17, 22, 30)        # #11161E
BG_CARD = (22, 27, 34)          # #161B22
BORDER_CARD = (48, 54, 61)      # #30363D
BORDER_SUBTLE = (38, 46, 58)    # #262E3A
TXT_WHITE = (248, 250, 252)
TXT_LIGHT = (226, 232, 240)
TXT_MUTED = (148, 163, 184)
TXT_DIM = (116, 130, 148)

COLOR_PASS = (22, 163, 74)      # #16A34A
COLOR_WARN = (217, 119, 6)      # #D97706
COLOR_FAIL = (220, 38, 38)      # #DC2626
COLOR_RAW = COLOR_WARN          # a raw hit: to be looked at, not a verdict
COLOR_NEUTRAL = (71, 85, 105)   # #475569: a raw scan with nothing to show
KIND_TAGS = {"graphic": "TEXT/GRAPHIC", "soft": "SOFT EDGES", "face": "FACE?", "measured": "MEASURED"}
EMPTY_VERIFIED = "No text, captions, or graphics cross danger bands across all checked frames."
EMPTY_RAW = ("The automated scan found no raw hits. Not verified: faces, hook and caption placement and overlaps "
             "were not checked; look at the frames before calling it clean.")

_FONT_CACHE = {}


def load_font(size, bold=False):
    sz = max(8, int(round(size)))
    key = (sz, bool(bold))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]

    bold_paths = [
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "/System/Library/Fonts/SFNS.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
    ]
    reg_paths = [
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/System/Library/Fonts/SFNS.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
    ]
    candidates = bold_paths if bold else reg_paths
    font = None
    for path in candidates:
        if os.path.isfile(path):
            try:
                font = ImageFont.truetype(path, sz)
                break
            except Exception:
                continue
    if font is None:
        try:
            font = ImageFont.load_default(size=sz)
        except TypeError:
            font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def fmt_time(sec):
    sec = max(0.0, float(sec))
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins}:{rem:04.1f}"


def text_width(font, text):
    try:
        return float(font.getlength(text))
    except AttributeError:
        box = font.getbbox(text)
        return float(box[2] - box[0]) if box else len(text) * 8.0


def wrap_text(text, font, max_width):
    """Word-wrap text to fit cleanly within max_width pixels."""
    if not text:
        return []
    words = str(text).split()
    if not words:
        return []
    lines = []
    cur = words[0]
    for w in words[1:]:
        cand = cur + " " + w
        if text_width(font, cand) <= max_width:
            cur = cand
        else:
            lines.append(cur)
            # Break single super-long token if needed
            if text_width(font, w) > max_width:
                chunk = ""
                for ch in w:
                    if text_width(font, chunk + ch) <= max_width or not chunk:
                        chunk += ch
                    else:
                        lines.append(chunk)
                        chunk = ch
                cur = chunk
            else:
                cur = w
    if cur:
        lines.append(cur)
    return lines


def measure_pill(text, font, pad_x=11, pad_y=4):
    tw = text_width(font, text)
    bbox = font.getbbox(text)
    th = (bbox[3] - bbox[1]) if bbox else 14
    return int(round(tw + pad_x * 2)), int(round(th + pad_y * 2 + 2))


def draw_pill(draw, x, y, text, font, bg, fg=(255, 255, 255), pad_x=11, pad_y=4, radius=8, outline=None, align_right=False):
    bbox = font.getbbox(text)
    th = (bbox[3] - bbox[1]) if bbox else 14
    pw, ph = measure_pill(text, font, pad_x=pad_x, pad_y=pad_y)
    x0 = int(round(x - pw)) if align_right else int(round(x))
    y0 = int(round(y))
    draw.rounded_rectangle([x0, y0, x0 + pw, y0 + ph], radius=radius, fill=bg, outline=outline, width=1 if outline else 0)
    tx = x0 + pad_x
    ty = y0 + (ph - th) / 2.0 - (bbox[1] if bbox else 0)
    draw.text((tx, ty), text, font=font, fill=fg)
    return pw, ph


def draw_dashed_rect(draw, box, color, width=2, dash=8, gap=6):
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    for x in range(x0, x1, dash + gap):
        draw.line([(x, y0), (min(x + dash, x1), y0)], fill=color, width=width)
        draw.line([(x, y1), (min(x + dash, x1), y1)], fill=color, width=width)
    for y in range(y0, y1, dash + gap):
        draw.line([(x0, y), (x0, min(y + dash, y1))], fill=color, width=width)
        draw.line([(x1, y), (x1, min(y + dash, y1))], fill=color, width=width)


def draw_dashed_hline(draw, x0, x1, y, color, width=2, dash=10, gap=6):
    x0, x1, y = int(round(x0)), int(round(x1)), int(round(y))
    for x in range(x0, x1, dash + gap):
        draw.line([(x, y), (min(x + dash, x1), y)], fill=color, width=width)


def fit_frame_9x16(im, target_w, target_h):
    """Resize 9:16 image cleanly, or letterbox non-9:16 onto dark studio canvas with flag."""
    w, h = im.size
    ratio = w / max(1, h)
    non_9x16 = abs(ratio - 9.0 / 16.0) / (9.0 / 16.0) > 0.025
    if not non_9x16:
        return im.resize((target_w, target_h), LANCZOS), False
    scale = min(target_w / max(1, w), target_h / max(1, h))
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    canvas = Image.new("RGB", (target_w, target_h), (9, 13, 18))
    canvas.paste(im.resize((nw, nh), LANCZOS), ((target_w - nw) // 2, (target_h - nh) // 2))
    return canvas, True


def issue_active_at(issue, t, point_tol=0.35):
    ts = issue.get("t_start")
    te = issue.get("t_end")
    tp = issue.get("t_peak", issue.get("t"))
    if ts is not None and te is not None:
        ts_f, te_f = float(ts), float(te)
        if (te_f - ts_f) >= 0.05:
            return (ts_f - 0.03) <= t < (te_f - 0.02)
        return abs(ts_f - t) <= point_tol
    if tp is not None:
        return abs(float(tp) - t) <= point_tol
    return True


def render_annotated_frame(raw_im, target_w, target_h, S, Z, issues_at_t, show_zones=True, mini=False, raw=False):
    """Render one 9:16 preview frame with danger bands, UI silhouettes, guides, and violation boxes."""
    base_rgb, non_9x16 = fit_frame_9x16(raw_im, target_w, target_h)
    sx = target_w / 1080.0
    sy = target_h / 1920.0

    overlay = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)

    # 1. Red danger perimeter & L-Zone
    red_band = (239, 68, 68, 92)
    red_col = (239, 68, 68, 98)
    side_tint = (249, 115, 22, 56)

    top_y = S["top"] * sy
    bot_y = S["bottom"] * sy
    col_x = S["col"] * sx
    col_top_y = S["colTop"] * sy
    left_x = S["left"] * sx
    right_x = S["right"] * sx

    d.rectangle([0, 0, target_w, top_y], fill=red_band)
    d.rectangle([0, bot_y, target_w, target_h], fill=red_band)
    d.rectangle([col_x, col_top_y, target_w, bot_y], fill=red_col)
    d.rectangle([0, top_y, left_x, bot_y], fill=side_tint)
    d.rectangle([right_x, top_y, target_w, col_top_y], fill=side_tint)

    # 2. Subtle platform UI silhouettes inside Red L-Zone
    sil_fill = (255, 255, 255, 50)
    sil_stroke = (255, 255, 255, 118)
    btn_cx = (col_x + target_w) / 2.0
    btn_r = max(4.5, (target_w - col_x) * 0.25)
    span_y = max(10.0, bot_y - col_top_y)
    icon_count = 4
    for i in range(icon_count):
        cy = col_top_y + span_y * (0.16 + i * 0.22)
        d.ellipse([btn_cx - btn_r, cy - btn_r, btn_cx + btn_r, cy + btn_r], fill=sil_fill, outline=sil_stroke, width=1)
        if not mini:
            # Tiny engagement counter pill under each action button
            cw = btn_r * 1.15
            d.rounded_rectangle([btn_cx - cw / 2, cy + btn_r + 4, btn_cx + cw / 2, cy + btn_r + 8], radius=2, fill=(255, 255, 255, 78))

    # Bottom-left handle & caption bar silhouettes
    bar_x0 = left_x + (4 if mini else 8)
    bar_max_w = max(20.0, (col_x - left_x) * 0.72)
    bar_h = 5 if mini else 10
    b_gap = 10 if mini else 20
    b_start = bot_y + (12 if mini else 24)
    for idx, frac in enumerate((0.42, 0.92, 0.68)):
        by = b_start + idx * b_gap
        if by + bar_h < target_h - 6:
            d.rounded_rectangle([bar_x0, by, bar_x0 + bar_max_w * frac, by + bar_h], radius=bar_h // 2, fill=(255, 255, 255, 82 if idx == 0 else 58))

    if not mini:
        # Subtle top-bar navigation hint
        tw_hint = target_w * 0.22
        ty_hint = top_y * 0.42
        d.rounded_rectangle([target_w / 2 - tw_hint / 2, ty_hint, target_w / 2 + tw_hint / 2, ty_hint + 8], radius=4, fill=(255, 255, 255, 70))

    # 3. Crisp green safe interior L-polygon border
    safe_poly = [
        (left_x, top_y),
        (right_x, top_y),
        (right_x, col_top_y),
        (col_x, col_top_y),
        (col_x, bot_y),
        (left_x, bot_y),
        (left_x, top_y),
    ]
    d.line(safe_poly, fill=(34, 197, 94, 225), width=2 if not mini else 1)

    # 4. Positive placement guides (Hero view when show_zones=True)
    if show_zones and not mini and Z:
        tag_font = load_font(11, bold=True)
        if "hook" in Z:
            hb = [Z["hook"][0] * sx, Z["hook"][1] * sy, Z["hook"][2] * sx, Z["hook"][3] * sy]
            d.rectangle(hb, fill=(234, 179, 8, 22))
            draw_dashed_rect(d, hb, (234, 179, 8, 195), width=2, dash=7, gap=5)
            draw_pill(d, hb[0] + 5, hb[1] + 5, "HOOK", tag_font, (13, 17, 23, 200), (250, 204, 21, 255), pad_x=6, pad_y=2, radius=4)

        if "eyeline" in Z:
            ey = Z["eyeline"] * sy
            draw_dashed_hline(d, left_x + 2, right_x - 2, ey, (250, 204, 21, 220), width=2, dash=9, gap=6)
            draw_pill(d, left_x + 5, ey - 20, "EYELINE", tag_font, (13, 17, 23, 200), (250, 204, 21, 255), pad_x=6, pad_y=2, radius=4)

        if "captions" in Z:
            cb = [Z["captions"][0] * sx, Z["captions"][1] * sy, Z["captions"][2] * sx, Z["captions"][3] * sy]
            d.rectangle(cb, fill=(34, 197, 94, 24))
            draw_dashed_rect(d, cb, (34, 197, 94, 210), width=2, dash=7, gap=5)
            draw_pill(d, cb[0] + 5, cb[1] + 5, "CAPTIONS", tag_font, (13, 17, 23, 200), (74, 222, 128, 255), pad_x=6, pad_y=2, radius=4)

    # 5. Violation callout boxes (warns first, fails on top) + non-overlapping numbered pills
    badge_font = load_font(12 if not mini else 10, bold=True)
    b_pad_x, b_pad_y = (6, 2) if not mini else (4, 1)
    boxed = [it for it in issues_at_t if it.get("bbox") and len(it["bbox"]) == 4]
    ordered = sorted(
        boxed,
        key=lambda it: (0 if str(it.get("severity", "fail")).lower() == "warn" else 1, int(it.get("id", 0) or 0)),
    )

    scaled_boxes = []
    for it in ordered:
        bbox = it["bbox"]
        bx0 = max(2, min(target_w - 4, int(round(bbox[0] * sx))))
        by0 = max(2, min(target_h - 4, int(round(bbox[1] * sy))))
        bx1 = max(bx0 + 6, min(target_w - 2, int(round(bbox[2] * sx))))
        by1 = max(by0 + 6, min(target_h - 2, int(round(bbox[3] * sy))))
        sev = str(it.get("severity", "fail")).lower()
        stroke_col = (255, 230, 0, 255) if sev == "fail" else (250, 204, 21, 240)
        lw = 4 if not mini else 2
        if raw:   # raw hits: amber for text and graphics, light slate for soft edges (still a hit to open)
            stroke_col = (203, 213, 225, 235) if it.get("kind") == "soft" else (245, 158, 11, 245)
        d.rectangle([bx0, by0, bx1, by1], outline=stroke_col, width=lw)
        scaled_boxes.append((it, sev, bx0, by0, bx1, by1))

    def _rects_overlap(a, b):
        return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])

    placed_badges = []
    for it, sev, bx0, by0, bx1, by1 in scaled_boxes:
        pill_bg = (220, 38, 38, 245) if sev == "fail" else (217, 119, 6, 245)
        if raw:
            pill_bg = (71, 85, 105, 235) if it.get("kind") == "soft" else (217, 119, 6, 245)
        tag = f"#{it.get('id', '?')}"
        pw, ph = measure_pill(tag, badge_font, pad_x=b_pad_x, pad_y=b_pad_y)
        px = min(max(3, bx0), max(3, target_w - pw - 3))
        py = by0 - ph - 2
        if py < 3:
            py = min(max(3, target_h - ph - 3), by0 + 3)

        for _ in range(10):
            cand = (px, py, px + pw, py + ph)
            hit = next((r for r in placed_badges if _rects_overlap(cand, r)), None)
            if hit is None:
                break
            next_px = hit[2] + 4
            if next_px + pw <= target_w - 3:
                px = next_px
            else:
                px = min(max(3, bx0), max(3, target_w - pw - 3))
                py = min(max(3, target_h - ph - 3), hit[3] + 3)

        placed_badges.append((px, py, px + pw, py + ph))
        draw_pill(d, px, py, tag, badge_font, pill_bg, (255, 255, 255, 255), pad_x=b_pad_x, pad_y=b_pad_y, radius=4)

    if non_9x16:
        wf = load_font(13 if not mini else 10, bold=True)
        draw_pill(d, target_w / 2 - (75 if not mini else 52), target_h / 2 - 12, "NON-9:16 ASPECT", wf, (185, 28, 28, 235), (255, 255, 255, 255), pad_x=10, pad_y=4, radius=6)

    return Image.alpha_composite(base_rgb.convert("RGBA"), overlay).convert("RGB")


def _normalize_platform_data(app, raw_plat, duration, global_hero=None, global_strip=None, cli_times=None, cli_hero=None):
    """Normalize issues, status, notes, hero_time, and 3 strip_times for one platform."""
    raw_plat = raw_plat or {}
    issues = []
    for idx, it in enumerate(raw_plat.get("issues") or [], 1):
        sev = str(it.get("severity", "fail")).lower()
        if sev not in ("fail", "warn"):
            sev = "fail"
        tp = it.get("t_peak", it.get("t", it.get("t_start", 0.0)))
        ts = it.get("t_start", tp)
        te = it.get("t_end", tp)
        issues.append({
            "id": it.get("id", idx),
            "severity": sev,
            "zone": str(it.get("zone", "bottom_danger")),
            "t_start": float(ts) if ts is not None else 0.0,
            "t_end": float(te) if te is not None else 0.0,
            "t_peak": float(tp) if tp is not None else 0.0,
            "bbox": it.get("bbox"),
            "message": str(it.get("message", "")),
            "fix": str(it.get("fix", "")),
            "kind": it.get("kind"),
        })

    derived_status = "FAIL" if any(x["severity"] == "fail" for x in issues) else ("WARN" if any(x["severity"] == "warn" for x in issues) else "PASS")
    raw_status = str(raw_plat.get("status") or "").upper()
    rank = {"PASS": 0, "WARN": 1, "FAIL": 2}
    if raw_status in rank and rank[raw_status] > rank[derived_status]:
        status = raw_status
    else:
        status = derived_status

    notes = [str(n) for n in (raw_plat.get("notes") or [])]
    rec = raw_plat.get("recommended_times") or {}

    max_t = max(0.0, duration - 0.05) if duration > 0 else 0.0
    default_strip = [
        round(min(max_t, max(0.2, duration * 0.15)), 2),
        round(min(max_t, duration * 0.50), 2),
        round(min(max_t, max(0.0, duration * 0.85)), 2),
    ]

    if cli_times:
        strip = list(cli_times[:3])
        while len(strip) < 3:
            strip.append(default_strip[len(strip)])
    elif raw_plat.get("strip_times"):
        strip = [float(x) for x in raw_plat["strip_times"][:3]]
        while len(strip) < 3:
            strip.append(default_strip[len(strip)])
    elif rec.get("strip"):
        strip = [float(x) for x in rec["strip"][:3]]
    elif global_strip:
        strip = [float(x) for x in global_strip[:3]]
        while len(strip) < 3:
            strip.append(default_strip[len(strip)])
    else:
        strip = default_strip

    if cli_hero is not None:
        hero = float(cli_hero)
    elif raw_plat.get("hero_time") is not None:
        hero = float(raw_plat["hero_time"])
    elif rec.get("hero") is not None:
        hero = float(rec["hero"])
    elif global_hero is not None:
        hero = float(global_hero)
    elif issues:
        hero = issues[0]["t_peak"]
    else:
        hero = strip[1] if len(strip) > 1 else round(duration * 0.35, 2)

    return {
        "status": status,
        "issues": issues,
        "notes": notes,
        "hero_time": max(0.0, min(max_t, hero)),
        "strip_times": [max(0.0, min(max_t, t)) for t in strip[:3]],
    }


def _measure_findings_height(pdata, inner_w, verified=True):
    """Pre-compute exact pixel height of the findings & notes panel for a column."""
    f_sec = load_font(13, bold=True)
    f_hdr = load_font(14, bold=True)
    f_msg = load_font(13.5, bold=False)
    f_fix = load_font(12.5, bold=False)

    y = 42  # divider + section heading
    issues = pdata["issues"]
    notes = pdata["notes"]

    if not issues:
        msg_lines = wrap_text(EMPTY_VERIFIED if verified else EMPTY_RAW, f_msg, inner_w - (72 if verified else 14))
        y += 0 if verified else 4
        y += max(26, len(msg_lines) * 19) + 12
        for n in notes[:6]:
            n_lines = wrap_text(n, f_fix, inner_w - 22)
            y += len(n_lines) * 18 + 8
        return y + 18

    shown = issues[:8]
    for it in shown:
        y += 24  # badge + timestamp + zone header row
        msg_lines = wrap_text(it["message"], f_msg, inner_w - 14)
        y += len(msg_lines) * 19 + 4
        if it.get("fix"):
            fix_lines = wrap_text("Fix: " + it["fix"], f_fix, inner_w - 24)
            y += len(fix_lines) * 17 + 4
        y += 10  # spacing between issues

    if len(issues) > 8:
        y += 24
    if notes:
        y += 8
        for n in notes[:4]:
            n_lines = wrap_text(n, f_fix, inner_w - 22)
            y += len(n_lines) * 18 + 6
    return y + 18


RAW_STATUSES = ("NEEDS REVIEW", "NO RAW HITS")


def issues_verified(issues_data):
    """True only for an issues.json a reviewer wrote after looking: "reviewer": "agent" or "verified": true, and no
    platform still carrying a raw-scan status. Anything else (none, audit.py's audit.json, its platforms copied into a
    new file) is drawn as raw hits, never as PASS or FAIL."""
    if not isinstance(issues_data, dict):
        return False
    plats = issues_data.get("platforms") or {}
    if any(str((p or {}).get("status") or "").upper() in RAW_STATUSES for p in plats.values()):
        return False
    return issues_data.get("verified") is True or issues_data.get("reviewer") == "agent"


def build_review_png(
    mode,
    video_map,
    out_path,
    issues_data=None,
    cli_times=None,
    cli_hero=None,
    show_zones=True,
    title=None,
    profiles_path=None,
    every=0.5,
    layout="auto",
):
    """Build and save the 3-platform side-by-side review.png."""
    P = load_profiles(profiles_path)
    labels = P.get("labels") or {
        "instagram": "Instagram Reels",
        "tiktok": "TikTok",
        "youtube": "YouTube Shorts",
    }

    # Probe every video once
    metas = {}
    for app in PLATFORMS:
        vp = video_map[app]
        if vp not in metas:
            metas[vp] = probe_video(vp)
    meta_by_app = {app: metas[video_map[app]] for app in PLATFORMS}

    # Run automated scan when --issues is omitted
    verified = issues_verified(issues_data)
    reviewer_label = "Agent + Automated Review" if verified else "Automated Scan · not verified"
    if issues_data is None:
        if mode == "audit":
            scan = audit_video(video_map["instagram"], apps=PLATFORMS, every=every, profiles_path=profiles_path, layout=layout)
            issues_data = {"platforms": scan["platforms"]}
        else:
            plats = {}
            for app in PLATFORMS:
                scan = audit_video(video_map[app], apps=(app,), every=every, profiles_path=profiles_path, layout=layout)
                plats[app] = scan["platforms"][app]
            issues_data = {"platforms": plats}

    # In export mode, check cross-platform frame count & resolution parity
    parity_warnings = {}
    if mode == "export":
        frame_counts = {app: meta_by_app[app]["frames"] for app in PLATFORMS}
        if len(set(frame_counts.values())) > 1:
            fc_str = ", ".join(f"{a}:{n}" for a, n in frame_counts.items())
            for app in PLATFORMS:
                parity_warnings.setdefault(app, []).append({
                    "id": 99,
                    "severity": "warn",
                    "zone": "parity",
                    "t_start": 0.0,
                    "t_end": 0.0,
                    "t_peak": 0.0,
                    "bbox": None,
                    "message": f"Frame count mismatch across platform builds ({fc_str}).",
                    "fix": "Verify all 3 platform exports render the exact same duration and frame count.",
                })

    # Normalize platform payloads
    plat_data = {}
    raw_plats = issues_data.get("platforms") or {}
    g_hero = issues_data.get("hero_time")
    g_strip = issues_data.get("strip_times")

    for app in PLATFORMS:
        rp = dict(raw_plats.get(app) or {})
        if app in parity_warnings:
            existing = list(rp.get("issues") or [])
            next_id = max([int(x.get("id", 0) or 0) for x in existing], default=0) + 1
            for pw_item in parity_warnings[app]:
                item_copy = dict(pw_item)
                item_copy["id"] = next_id
                next_id += 1
                existing.append(item_copy)
            rp["issues"] = existing
            rp.pop("status", None)
        plat_data[app] = _normalize_platform_data(
            app, rp, float(meta_by_app[app]["duration"] or 0.0),
            global_hero=g_hero, global_strip=g_strip,
            cli_times=cli_times, cli_hero=cli_hero,
        )

    # Extract frames with caching by (video_path, rounded timestamp)
    frame_cache = {}
    def get_frame(app, t):
        vp = video_map[app]
        key = (vp, round(float(t), 2))
        if key not in frame_cache:
            frame_cache[key] = extract_frame_at(vp, t, meta_by_app[app]["duration"])
        return frame_cache[key]

    # Layout geometry
    canvas_w = 2280
    margin_x = 40
    col_w = 700
    col_gap = 50
    header_h = 132
    top_pad = 24
    col_header_h = 112
    hero_w, hero_h = 450, 800
    strip_gap_top = 20
    mini_w, mini_h, mini_gap = 206, 366, 16
    findings_gap_top = 22
    inner_pad = 24
    inner_w = col_w - inner_pad * 2

    max_findings_h = max(_measure_findings_height(plat_data[app], inner_w, verified) for app in PLATFORMS)
    card_h = col_header_h + hero_h + strip_gap_top + mini_h + findings_gap_top + max_findings_h
    footer_h = 58
    canvas_h = header_h + top_pad + card_h + 26 + footer_h

    img = Image.new("RGB", (canvas_w, canvas_h), BG_CANVAS)
    draw = ImageDraw.Draw(img)

    # ---- Top Header Bar ----
    draw.rectangle([0, 0, canvas_w, header_h], fill=BG_HEADER)
    draw.line([(0, header_h), (canvas_w, header_h)], fill=BORDER_SUBTLE, width=2)

    f_title = load_font(30, bold=True)
    f_sub = load_font(16, bold=False)
    f_pill = load_font(14, bold=True)
    f_leg = load_font(13.5, bold=False)

    draw.text((margin_x, 20), "APP-SAFE PLATFORM REVIEW", font=f_title, fill=TXT_WHITE)

    first_meta = meta_by_app["instagram"]
    display_title = title or issues_data.get("title") or os.path.splitext(os.path.basename(video_map["instagram"]))[0]
    fps_str = f"{first_meta['fps']:.2f}".rstrip("0").rstrip(".")
    subtitle = f"{display_title}   ·   {first_meta['width']}x{first_meta['height']}  ·  {fps_str} fps  ·  {first_meta['duration']:.1f} s"
    draw.text((margin_x, 59), subtitle, font=f_sub, fill=TXT_MUTED)

    if not verified:
        n_raw = sum(len(plat_data[a]["issues"]) for a in PLATFORMS)
        what = "EXPORT" if mode == "export" else "AUDIT"
        draw_pill(
            draw, canvas_w - margin_x, 24,
            f"{what} NEEDS REVIEW · RAW SCAN, NOT VERIFIED" if n_raw else f"{what} · NO RAW HITS · NOT VERIFIED",
            f_pill, bg=(146, 64, 14) if n_raw else (30, 41, 59), fg=(254, 243, 199) if n_raw else TXT_LIGHT,
            outline=(245, 158, 11) if n_raw else (100, 116, 139), pad_x=16, pad_y=7, radius=10, align_right=True,
        )
    elif mode == "export":
        all_statuses = [plat_data[a]["status"] for a in PLATFORMS]
        if "FAIL" in all_statuses:
            draw_pill(
                draw, canvas_w - margin_x, 24, "EXPORT FAILED",
                f_pill, bg=(127, 29, 29), fg=(254, 202, 202), outline=(239, 68, 68),
                pad_x=16, pad_y=7, radius=10, align_right=True,
            )
        elif "WARN" in all_statuses:
            draw_pill(
                draw, canvas_w - margin_x, 24, "EXPORT WARNINGS",
                f_pill, bg=(146, 64, 14), fg=(254, 243, 199), outline=(245, 158, 11),
                pad_x=16, pad_y=7, radius=10, align_right=True,
            )
        else:
            draw_pill(
                draw, canvas_w - margin_x, 24, "EXPORT VERIFIED · 3 PLATFORM BUILDS",
                f_pill, bg=(6, 95, 70), fg=(209, 250, 229), outline=(16, 185, 129),
                pad_x=16, pad_y=7, radius=10, align_right=True,
            )
    else:
        draw_pill(
            draw, canvas_w - margin_x, 24, "AUDIT MODE · RENDERED VIDEO",
            f_pill, bg=(146, 64, 14), fg=(254, 243, 199), outline=(245, 158, 11),
            pad_x=16, pad_y=7, radius=10, align_right=True,
        )

    # Legend row
    lx = margin_x
    ly = 95
    legend_items = [
        ("box", (34, 197, 94), "Safe Zone / Captions"),
        ("box", (239, 68, 68), "Danger & UI L-Zone"),
        ("box", (234, 179, 8), "Hook Zone"),
        ("dash", (250, 204, 21), "Eyeline Guide"),
        ("outline", (255, 230, 0) if verified else (245, 158, 11), "Flagged Violation" if verified else "Raw Hit (light: soft edges, camera picture or soft text)"),
    ]
    for kind, col, txt in legend_items:
        if kind == "box":
            draw.rounded_rectangle([lx, ly + 2, lx + 14, ly + 16], radius=3, fill=col)
        elif kind == "dash":
            draw.line([(lx, ly + 9), (lx + 6, ly + 9)], fill=col, width=3)
            draw.line([(lx + 9, ly + 9), (lx + 15, ly + 9)], fill=col, width=3)
        else:
            draw.rectangle([lx, ly + 2, lx + 14, ly + 16], outline=col, width=2)
        draw.text((lx + 21, ly), txt, font=f_leg, fill=TXT_LIGHT)
        lx += int(text_width(f_leg, txt)) + 52

    # ---- 3 Platform Columns ----
    card_y = header_h + top_pad
    f_plat = load_font(23, bold=True)
    f_dims = load_font(14, bold=False)
    f_spec = load_font(13, bold=False)
    f_badge = load_font(12.5, bold=True)
    f_sec = load_font(13, bold=True)
    f_ihdr = load_font(14, bold=True)
    f_imsg = load_font(13.5, bold=False)
    f_ifix = load_font(12.5, bold=False)

    for idx, app in enumerate(PLATFORMS):
        cx = margin_x + idx * (col_w + col_gap)
        prof = P["profiles"][app]
        S = {**prof, "left": P["left"], "right": P["right"], "colTop": P["colTop"]}
        Z = prof.get("zones") or {}
        pdata = plat_data[app]
        meta = meta_by_app[app]
        status = pdata["status"]
        issues = pdata["issues"]

        # Card body
        draw.rounded_rectangle([cx, card_y, cx + col_w, card_y + card_h], radius=16, fill=BG_CARD, outline=BORDER_CARD, width=2)
        # Brand top accent bar (inset cleanly along top edge)
        draw.rounded_rectangle([cx + 12, card_y + 2, cx + col_w - 12, card_y + 8], radius=3, fill=BRAND_ACCENT[app])

        # 1. Column header
        hx = cx + inner_pad
        hy = card_y + 20
        draw.text((hx, hy), labels.get(app, app.title()), font=f_plat, fill=TXT_WHITE)

        n_fail = sum(1 for it in issues if it["severity"] == "fail")
        n_warn = sum(1 for it in issues if it["severity"] == "warn")
        if not verified:
            pill_txt, pill_col = (f"REVIEW · {len(issues)} RAW", COLOR_RAW) if issues else ("NO RAW HITS", COLOR_NEUTRAL)
        elif status == "PASS":
            pill_txt, pill_col = "PASS", COLOR_PASS
        elif status == "WARN":
            pill_txt, pill_col = f"WARN · {n_warn}", COLOR_WARN
        else:
            pill_txt = f"FAIL · {n_fail} · {n_warn}W" if n_warn > 0 else f"FAIL · {n_fail}"
            pill_col = COLOR_FAIL
        draw_pill(draw, cx + col_w - inner_pad, hy + 1, pill_txt, f_pill, bg=pill_col, fg=(255, 255, 255), pad_x=13, pad_y=5, radius=8, align_right=True)

        bottom_cov = 1920 - S["bottom"]
        col_cov = 1080 - S["col"]
        dims_str = f"Top {S['top']}px  ·  Bottom {bottom_cov}px (y={S['bottom']})  ·  Right Col {col_cov}px"
        draw.text((hx, hy + 36), dims_str, font=f_dims, fill=TXT_MUTED)

        if meta["lufs"] is not None and meta["peak_dbfs"] is not None:
            audio_s = f"{meta['lufs']:.1f} LUFS · {meta['peak_dbfs']:.1f} dBFS"
        elif meta["lufs"] is not None:
            audio_s = f"{meta['lufs']:.1f} LUFS"
        else:
            audio_s = "no audio"
        m_fps = f"{meta['fps']:.2f}".rstrip("0").rstrip(".")
        specs_str = f"{meta['width']}x{meta['height']} · {m_fps}fps · {meta['frames']} fr · {audio_s}"
        draw.text((hx, hy + 59), specs_str, font=f_spec, fill=TXT_LIGHT)

        # 2. Hero 9:16 preview frame (450x800 centered)
        hero_t = pdata["hero_time"]
        hero_issues = [it for it in issues if issue_active_at(it, hero_t)]
        hero_img = render_annotated_frame(
            get_frame(app, hero_t), hero_w, hero_h, S, Z, hero_issues, show_zones=show_zones, mini=False, raw=not verified
        )
        hero_x = cx + (col_w - hero_w) // 2
        hero_y = card_y + col_header_h
        draw.rectangle([hero_x - 2, hero_y - 2, hero_x + hero_w + 2, hero_y + hero_h + 2], outline=BORDER_CARD, width=2)
        img.paste(hero_img, (hero_x, hero_y))

        draw_pill(draw, hero_x + 10, hero_y + 10, f"Hero @ {fmt_time(hero_t)}", f_badge, bg=(13, 17, 23), fg=TXT_WHITE, outline=BORDER_CARD, pad_x=9, pad_y=4, radius=6)
        boxed_hero = [it for it in hero_issues if it.get("bbox") and len(it["bbox"]) == 4]
        unboxed_hero = [it for it in hero_issues if not (it.get("bbox") and len(it["bbox"]) == 4)]
        bf = sum(1 for x in boxed_hero if x["severity"] == "fail")
        bw = sum(1 for x in boxed_hero if x["severity"] == "warn")
        uf = sum(1 for x in unboxed_hero if x["severity"] == "fail")
        uw = sum(1 for x in unboxed_hero if x["severity"] == "warn")
        if not verified:
            n_h = len(hero_issues)
            lbl = (f"{n_h} RAW HIT" + ("S" if n_h > 1 else "")) if n_h else "NO RAW HITS"
            draw_pill(draw, hero_x + hero_w - 10, hero_y + 10, lbl, f_badge, bg=COLOR_RAW if n_h else COLOR_NEUTRAL, fg=(255, 255, 255), pad_x=9, pad_y=4, radius=6, align_right=True)
        elif not hero_issues:
            draw_pill(draw, hero_x + hero_w - 10, hero_y + 10, "CLEAN", f_badge, bg=COLOR_PASS, fg=(255, 255, 255), pad_x=9, pad_y=4, radius=6, align_right=True)
        else:
            parts = []
            if bf:
                parts.append(f"{bf} FAIL" if bf == 1 else f"{bf} FAILS")
            if bw:
                parts.append(f"{bw} WARN" if bw == 1 else f"{bw} WARNS")
            if uf:
                parts.append(f"{uf} GLOBAL FAIL" if not parts else (f"{uf} NOTE" if uf == 1 else f"{uf} NOTES"))
            if uw:
                parts.append(f"{uw} NOTE" if uw == 1 else f"{uw} NOTES")
            lbl = " · ".join(parts) or "ISSUE"
            hc = COLOR_FAIL if (bf > 0 or uf > 0) else COLOR_WARN
            draw_pill(draw, hero_x + hero_w - 10, hero_y + 10, lbl, f_badge, bg=hc, fg=(255, 255, 255), pad_x=9, pad_y=4, radius=6, align_right=True)

        # 3. Timeline proof strip (3 x 206x366)
        strip_y = hero_y + hero_h + strip_gap_top
        strip_x0 = cx + (col_w - (mini_w * 3 + mini_gap * 2)) // 2
        f_mini_t = load_font(12, bold=True)
        for si, st in enumerate(pdata["strip_times"]):
            mx = strip_x0 + si * (mini_w + mini_gap)
            m_issues = [it for it in issues if issue_active_at(it, st)]
            m_img = render_annotated_frame(
                get_frame(app, st), mini_w, mini_h, S, Z, m_issues, show_zones=False, mini=True, raw=not verified
            )
            draw.rectangle([mx - 1, strip_y - 1, mx + mini_w + 1, strip_y + mini_h + 1], outline=BORDER_CARD, width=1)
            img.paste(m_img, (mx, strip_y))
            t_lbl = fmt_time(st)
            _, t_ph = measure_pill(t_lbl, f_mini_t, pad_x=6, pad_y=2)
            draw_pill(draw, mx + 6, strip_y + mini_h - t_ph - 6, t_lbl, f_mini_t, bg=(13, 17, 23), fg=TXT_WHITE, outline=BORDER_CARD, pad_x=6, pad_y=2, radius=4)
            # Status dot top-right
            dot_c = COLOR_PASS if not m_issues else (COLOR_FAIL if any(x["severity"] == "fail" for x in m_issues) else COLOR_WARN)
            if not verified:
                dot_c = COLOR_RAW if m_issues else COLOR_NEUTRAL
            dx_c, dy_c, dr = mx + mini_w - 14, strip_y + 14, 7
            draw.ellipse([dx_c - dr, dy_c - dr, dx_c + dr, dy_c + dr], fill=dot_c, outline=(13, 17, 23), width=2)

        # 4. Findings & Notes Panel
        fy = strip_y + mini_h + findings_gap_top
        draw.line([(hx, fy), (cx + col_w - inner_pad, fy)], fill=BORDER_CARD, width=1)
        fy += 14

        if not issues and not verified:
            draw.text((hx, fy), "RAW SCAN · NOT VERIFIED", font=f_sec, fill=TXT_MUTED)
            fy += 28
            lines = wrap_text(EMPTY_RAW, f_imsg, inner_w - 14)
            for li, line in enumerate(lines):
                draw.text((hx + 4, fy + 2 + li * 19), line, font=f_imsg, fill=TXT_LIGHT)
            fy += max(26, len(lines) * 19) + 16
            for note in pdata["notes"][:6]:
                draw.ellipse([hx + 4, fy + 6, hx + 9, fy + 11], fill=(100, 116, 139))
                nlines = wrap_text(note, f_ifix, inner_w - 20)
                for li, line in enumerate(nlines):
                    draw.text((hx + 18, fy + li * 18), line, font=f_ifix, fill=TXT_MUTED)
                fy += len(nlines) * 18 + 8
        elif not issues:
            draw.text((hx, fy), "VERIFICATION CHECKS", font=f_sec, fill=(134, 239, 172))
            fy += 28
            pw, _ = draw_pill(draw, hx, fy, "PASS", f_badge, bg=COLOR_PASS, fg=(255, 255, 255), pad_x=9, pad_y=3, radius=5)
            lines = wrap_text(EMPTY_VERIFIED, f_imsg, inner_w - pw - 12)
            for li, line in enumerate(lines):
                draw.text((hx + pw + 10, fy + 2 + li * 19), line, font=f_imsg, fill=TXT_LIGHT)
            fy += max(26, len(lines) * 19) + 12

            for note in pdata["notes"][:6]:
                draw.ellipse([hx + 4, fy + 6, hx + 9, fy + 11], fill=(100, 116, 139))
                nlines = wrap_text(note, f_ifix, inner_w - 20)
                for li, line in enumerate(nlines):
                    draw.text((hx + 18, fy + li * 18), line, font=f_ifix, fill=TXT_MUTED)
                fy += len(nlines) * 18 + 8
        else:
            hdr_col = (252, 165, 165) if status == "FAIL" and verified else (253, 230, 138)
            n_soft = sum(1 for it in issues if it.get("kind") == "soft")
            hdr = f"ISSUES FOUND ({len(issues)})" if verified else f"RAW HITS ({len(issues)}) · {len(issues) - n_soft} TEXT/GRAPHIC/FACE · {n_soft} SOFT EDGES · OPEN EACH"
            draw.text((hx, fy), hdr, font=f_sec, fill=hdr_col)
            fy += 28
            for it in issues[:8]:
                sev = it["severity"]
                sev_col = COLOR_FAIL if sev == "fail" else COLOR_WARN
                sev_txt = (252, 165, 165) if sev == "fail" else (253, 230, 138)
                tag = sev.upper()
                if not verified:   # a raw hit says what it probably is, never FAIL or WARN
                    soft = it.get("kind") == "soft"
                    sev_col, sev_txt = (COLOR_NEUTRAL, TXT_LIGHT) if soft else (COLOR_RAW, (253, 230, 138))
                    tag = KIND_TAGS.get(it.get("kind"), "RAW")
                pw1, _ = draw_pill(draw, hx, fy, f"#{it['id']}", f_badge, bg=sev_col, fg=(255, 255, 255), pad_x=7, pad_y=2, radius=5)
                pw2, _ = draw_pill(draw, hx + pw1 + 6, fy, tag, f_badge, bg=(55, 24, 29) if sev == "fail" and verified else (30, 41, 59) if not verified else (66, 42, 14), fg=sev_txt, outline=sev_col, pad_x=7, pad_y=2, radius=5)
                t_span = fmt_time(it["t_peak"]) if abs(it["t_end"] - it["t_start"]) < 0.2 else f"{fmt_time(it['t_start'])}-{fmt_time(it['t_end'])}"
                z_lbl = ZONE_TITLES.get(it["zone"], it["zone"].replace("_", " ").title())
                draw.text((hx + pw1 + pw2 + 16, fy + 2), f"{t_span}  ·  {z_lbl}", font=f_ihdr, fill=TXT_WHITE)
                fy += 24

                mlines = wrap_text(it["message"], f_imsg, inner_w - 14)
                for li, line in enumerate(mlines):
                    draw.text((hx + 10, fy + li * 19), line, font=f_imsg, fill=TXT_LIGHT)
                fy += len(mlines) * 19 + 4

                if it.get("fix"):
                    flines = wrap_text("Fix: " + it["fix"], f_ifix, inner_w - 24)
                    for li, line in enumerate(flines):
                        draw.text((hx + 18, fy + li * 17), line, font=f_ifix, fill=TXT_MUTED)
                    fy += len(flines) * 17 + 4
                fy += 10

            if len(issues) > 8:
                draw.text((hx + 10, fy), f"... and {len(issues) - 8} more issue(s) in review-report.md", font=f_ifix, fill=TXT_DIM)
                fy += 22

            if pdata["notes"]:
                fy += 6
                for note in pdata["notes"][:4]:
                    draw.ellipse([hx + 4, fy + 6, hx + 9, fy + 11], fill=(100, 116, 139))
                    nlines = wrap_text(note, f_ifix, inner_w - 20)
                    for li, line in enumerate(nlines):
                        draw.text((hx + 18, fy + li * 18), line, font=f_ifix, fill=TXT_MUTED)
                    fy += len(nlines) * 18 + 6

    # ---- Footer Strip ----
    foot_y = canvas_h - footer_h
    draw.rectangle([0, foot_y, canvas_w, canvas_h], fill=BG_HEADER)
    draw.line([(0, foot_y), (canvas_w, foot_y)], fill=BORDER_SUBTLE, width=1)

    f_foot = load_font(13, bold=False)
    f_foot_r = load_font(13, bold=True)
    disclaimer = "Safe-zone measurements are conservative normal-post profiles on 1080x1920 (paid ads need ~35% bottom clearance). Not previewed inside native apps; calibrate with phone screenshots if needed."
    draw.text((margin_x, foot_y + 20), disclaimer, font=f_foot, fill=TXT_MUTED)

    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    right_txt = f"{reviewer_label}  ·  {stamp}"
    rw = text_width(f_foot_r, right_txt)
    draw.text((canvas_w - margin_x - rw, foot_y + 20), right_txt, font=f_foot_r, fill=TXT_LIGHT)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    img.save(out_path, optimize=True)
    return out_path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["audit", "export"], help="audit (1 video across 3 platforms) or export (3 platform videos)")
    ap.add_argument("--video", help="Single rendered video path (audit mode)")
    ap.add_argument("--instagram", help="Instagram Reels exported video (export mode)")
    ap.add_argument("--tiktok", help="TikTok exported video (export mode)")
    ap.add_argument("--youtube", help="YouTube Shorts exported video (export mode)")
    ap.add_argument("--out", required=True, help="Output path for review.png")
    ap.add_argument("--issues", help="Optional path to issues.json or audit.json")
    ap.add_argument("--times", help="Optional comma-separated timestamps for the 3-frame proof strip (e.g. 0.5,4.0,9.0)")
    ap.add_argument("--hero-time", type=float, help="Optional fixed Hero frame timestamp in seconds")
    ap.add_argument("--zones", dest="zones", action="store_true", default=True, help="Show hook, eyeline, and caption guides (default)")
    ap.add_argument("--no-zones", dest="zones", action="store_false", help="Hide hook, eyeline, and caption guides")
    ap.add_argument("--title", help="Display title in review header")
    ap.add_argument("--profiles", default=os.path.join(HERE, "profiles.json"), help="Path to profiles.json")
    ap.add_argument("--every", type=float, default=0.5, help="Scan interval if --issues is omitted")
    ap.add_argument("--layout", choices=["auto", "talking-head", "graphics"], default="auto")
    a = ap.parse_args()

    mode = a.mode
    if not mode:
        if a.instagram or a.tiktok or a.youtube:
            mode = "export"
        elif a.video:
            mode = "audit"
        else:
            ap.error("Provide --video (audit mode) or --instagram/--tiktok/--youtube (export mode).")

    if mode == "audit":
        if not a.video:
            ap.error("--mode audit requires --video")
        video_map = {app: a.video for app in PLATFORMS}
    else:
        missing = [k for k in PLATFORMS if not getattr(a, k)]
        if missing:
            ap.error(f"--mode export requires --instagram, --tiktok, and --youtube (missing: {', '.join(missing)})")
        video_map = {"instagram": a.instagram, "tiktok": a.tiktok, "youtube": a.youtube}

    issues_data = None
    if a.issues:
        with open(a.issues, "r", encoding="utf-8") as f:
            issues_data = json.load(f)

    cli_times = None
    if a.times:
        cli_times = [float(x.strip()) for x in a.times.split(",") if x.strip()]

    out = build_review_png(
        mode=mode,
        video_map=video_map,
        out_path=a.out,
        issues_data=issues_data,
        cli_times=cli_times,
        cli_hero=a.hero_time,
        show_zones=a.zones,
        title=a.title,
        profiles_path=a.profiles,
        every=a.every,
        layout=a.layout,
    )
    print(f"Wrote: {out}")


if __name__ == "__main__":
    main()
