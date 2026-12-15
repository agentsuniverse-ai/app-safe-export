"""Synthetic test pictures drawn in code: a face Apple Vision can find, and a sharp camera-like frame. No real footage."""
import os
import subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont


def face(cx=540, cy=760, s=1.0, bg=(70, 86, 104)):
    """A drawn head (hair, skin, two eyes with brows, nose, mouth), softened and with sensor noise; eyes near y = 715."""
    W, H = 1080, 1920
    im = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(im)
    d.rectangle([cx - 90 * s, cy + 150 * s, cx + 90 * s, cy + 420 * s], fill=(196, 150, 120))
    d.ellipse([cx - 230 * s, cy - 330 * s, cx + 230 * s, cy + 120 * s], fill=(52, 36, 28))
    d.ellipse([cx - 190 * s, cy - 260 * s, cx + 190 * s, cy + 270 * s], fill=(222, 178, 146))
    for side in (-1, 1):
        ex, ey = cx + side * 78 * s, cy - 40 * s
        d.ellipse([ex - 50 * s, ey - 22 * s, ex + 50 * s, ey + 22 * s], fill=(250, 250, 248))
        d.ellipse([ex - 20 * s, ey - 20 * s, ex + 20 * s, ey + 20 * s], fill=(90, 60, 40))
        d.ellipse([ex - 9 * s, ey - 9 * s, ex + 9 * s, ey + 9 * s], fill=(10, 10, 10))
        d.polygon([(ex - 58 * s, ey - 52 * s), (ex + 55 * s, ey - 62 * s), (ex + 58 * s, ey - 48 * s), (ex - 56 * s, ey - 40 * s)], fill=(60, 40, 30))
    d.polygon([(cx, cy - 20 * s), (cx - 28 * s, cy + 70 * s), (cx + 28 * s, cy + 70 * s)], fill=(200, 150, 120))
    d.ellipse([cx - 70 * s, cy + 120 * s, cx + 70 * s, cy + 160 * s], fill=(170, 80, 80))
    im = im.filter(ImageFilter.GaussianBlur(3))
    a = np.asarray(im).astype(np.float32) + np.random.default_rng(1).normal(0, 3, (H, W, 3))
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def camera_frame(seed=2):
    """A sharp camera-like picture with no text: a lit room, a desk edge, a shirt, two arms and a hand reaching into the
    bottom band, a dark microphone at the right, sensor noise. Its edges are as crisp as rendered text's."""
    rng = np.random.default_rng(seed)
    W, H = 1080, 1920
    yy, xx = np.mgrid[0:H, 0:W]
    base = np.stack([60 + 40 * np.sin(xx / 170.0) + 20 * yy / H, 70 + 30 * np.cos(yy / 230.0), 80 + 25 * np.sin((xx + yy) / 300.0)], -1)
    im = Image.fromarray(np.clip(base, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 1250, 1080, 1320], fill=(150, 120, 90))
    d.ellipse([200, 900, 880, 2300], fill=(40, 60, 110))
    d.polygon([(250, 1300), (330, 1290), (520, 1880), (420, 1920)], fill=(214, 168, 136))
    d.polygon([(830, 1290), (900, 1300), (700, 1920), (610, 1890)], fill=(214, 168, 136))
    d.ellipse([560, 1600, 700, 1700], fill=(205, 160, 128))
    d.rectangle([880, 1000, 1000, 1600], fill=(30, 30, 34))
    d.ellipse([860, 940, 1020, 1060], fill=(25, 25, 28))
    a = np.asarray(im).astype(np.float32) + rng.normal(0, 3.0, (H, W, 3))
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def font(size):
    for p in ("/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf"):
        if os.path.isfile(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def words(im, text, xy, size=64, outline=True):
    """im with white text centred on xy (a black outline when outline)."""
    im = im.copy()
    ImageDraw.Draw(im).text(xy, text, font=font(size), fill=(255, 255, 255), anchor="mm",
                            **({"stroke_width": 4, "stroke_fill": (0, 0, 0)} if outline else {}))
    return im


def video(path, *shots):
    """An H.264 video of still shots [(image, seconds)], one after the other, at 30 fps."""
    d = os.path.dirname(path)
    args, chain = [], ""
    for i, (im, sec) in enumerate(shots):
        p = os.path.join(d, f"_shot{i}.png")
        im.save(p)
        args += ["-loop", "1", "-t", str(sec), "-i", p]
        chain += f"[{i}:v]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args, "-filter_complex", f"{chain}concat=n={len(shots)}:v=1,fps=30,format=yuv420p",
                    "-c:v", "libx264", "-crf", "18", path], check=True)
    return path
