#!/usr/bin/env python3
"""Overlay a platform's danger bands (and optional placement zones) on video frames tiled into sheets.

  band_sheet.py VIDEO --app tiktok [--every 1.0] [--out DIR] [--start 0] [--end 0] [--zones] [--profiles FILE]

Works on any 9:16 video; no source project required.
Red = covered by app UI (top bar, bottom caption area, right button column).
Amber = side bleed margins. Optional --zones also draws green safe border, gold hook zone,
yellow eyeline guide, and green caption sweet spot.
Sheets are written as <out>/<video name>-<app>-<n>.jpg, 12 frames per sheet.
"""
import argparse
import glob
import json
import os
import subprocess
import tempfile
from PIL import Image, ImageDraw


def draw_dashed_rect(draw, box, color, width=2, dash=8, gap=6):
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    for x in range(x0, x1, dash + gap):
        draw.line([(x, y0), (min(x + dash, x1), y0)], fill=color, width=width)
        draw.line([(x, y1), (min(x + dash, x1), y1)], fill=color, width=width)
    for y in range(y0, y1, dash + gap):
        draw.line([(x0, y), (x0, min(y + dash, y1))], fill=color, width=width)
        draw.line([(x1, y), (x1, min(y + dash, y1))], fill=color, width=width)


def draw_dashed_hline(draw, x0, x1, y, color, width=2, dash=10, gap=7):
    x0, x1, y = int(round(x0)), int(round(x1)), int(round(y))
    for x in range(x0, x1, dash + gap):
        draw.line([(x, y), (min(x + dash, x1), y)], fill=color, width=width)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video")
    ap.add_argument("--app", default="all")
    ap.add_argument("--every", type=float, default=1.0)
    ap.add_argument("--out", default=".")
    ap.add_argument("--start", type=float, default=0)
    ap.add_argument("--end", type=float, default=0)
    ap.add_argument("--zones", action="store_true", help="Also draw safe border, hook, eyeline, and caption zones")
    ap.add_argument("--profiles", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "profiles.json"))
    a = ap.parse_args()

    P = json.load(open(a.profiles))
    assert a.app in P["profiles"], f"unknown app {a.app}; known: {list(P['profiles'])}"
    prof = P["profiles"][a.app]
    S = {**prof, "left": P["left"], "right": P["right"], "colTop": P["colTop"]}
    Z = prof.get("zones") or {}
    os.makedirs(a.out, exist_ok=True)
    k = 0.5

    with tempfile.TemporaryDirectory() as tmp:
        cmd = (
            ["ffmpeg", "-v", "error", "-y"]
            + (["-ss", str(a.start)] if a.start else [])
            + (["-to", str(a.end)] if a.end else [])
            + ["-i", a.video, "-vf", f"fps={1 / a.every},scale=540:960", os.path.join(tmp, "f%05d.png")]
        )
        subprocess.run(cmd, check=True)
        files = sorted(glob.glob(os.path.join(tmp, "f*.png")))

        def bands(im):
            o = Image.new("RGBA", im.size, (0, 0, 0, 0))
            d = ImageDraw.Draw(o)
            red = (255, 40, 40, 95)
            amber = (255, 170, 0, 70)
            d.rectangle([0, 0, 540, S["top"] * k], fill=red)
            d.rectangle([0, S["bottom"] * k, 540, 960], fill=red)
            d.rectangle([S["col"] * k, S["colTop"] * k, 540, S["bottom"] * k], fill=red)
            d.rectangle([0, S["top"] * k, S["left"] * k, S["bottom"] * k], fill=amber)
            d.rectangle([S["right"] * k, S["top"] * k, 540, S["colTop"] * k], fill=amber)

            if a.zones and Z:
                # Safe interior L-polygon in green
                poly = [
                    (S["left"] * k, S["top"] * k),
                    (S["right"] * k, S["top"] * k),
                    (S["right"] * k, S["colTop"] * k),
                    (S["col"] * k, S["colTop"] * k),
                    (S["col"] * k, S["bottom"] * k),
                    (S["left"] * k, S["bottom"] * k),
                    (S["left"] * k, S["top"] * k),
                ]
                d.line(poly, fill=(34, 197, 94, 220), width=2)
                if "hook" in Z:
                    hb = [v * k for v in Z["hook"]]
                    d.rectangle(hb, fill=(234, 179, 8, 28))
                    draw_dashed_rect(d, hb, (234, 179, 8, 220), width=2)
                    d.text((hb[0] + 6, hb[1] + 4), "HOOK", fill=(250, 204, 21, 240))
                if "eyeline" in Z:
                    ey = Z["eyeline"] * k
                    draw_dashed_hline(d, S["left"] * k, S["right"] * k, ey, (250, 204, 21, 220), width=2)
                    d.text((S["left"] * k + 6, ey - 14), "EYELINE", fill=(250, 204, 21, 240))
                if "captions" in Z:
                    cb = [v * k for v in Z["captions"]]
                    d.rectangle(cb, fill=(34, 197, 94, 28))
                    draw_dashed_rect(d, cb, (34, 197, 94, 220), width=2)
                    d.text((cb[0] + 6, cb[1] + 4), "CAPTIONS", fill=(74, 222, 128, 240))

            return Image.alpha_composite(im.convert("RGBA"), o)

        cols, per = 6, 12
        base = os.path.splitext(os.path.basename(a.video))[0]
        for n in range(0, len(files), per):
            part = files[n:n + per]
            rows = (len(part) + cols - 1) // cols
            sheet = Image.new("RGB", (cols * 360, rows * 660), (20, 20, 20))
            d = ImageDraw.Draw(sheet)
            for i, f in enumerate(part):
                x, y = (i % cols) * 360, (i // cols) * 660
                sheet.paste(bands(Image.open(f)).resize((360, 640)).convert("RGB"), (x, y + 20))
                d.text((x + 6, y + 4), f"{a.start + (n + i) * a.every:.1f} s", fill=(255, 255, 255))
            out = os.path.join(a.out, f"{base}-{a.app}-{n // per + 1}.jpg")
            sheet.save(out, quality=88)
            print(out)


if __name__ == "__main__":
    main()
