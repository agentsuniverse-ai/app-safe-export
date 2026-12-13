#!/usr/bin/env python3
"""Measure finished exports so reports quote actual measured specs rather than estimates.

  verify_exports.py DIR_OR_FILE... [--json]
        Per file: codec, width, height, fps, frame count, duration, loudness (LUFS), true peak (dBFS).

  verify_exports.py --compare OLD NEW --at 3.0,17.0 [--box 0,300,1080,1250]
        Mean and max pixel difference between two videos at those seconds inside a region that
        should not have changed. ~2 levels is normal compression noise; much higher suggests a
        frame shift or color slip.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def parse_fps(rate_str):
    """Safely parse ffprobe r_frame_rate strings such as '30/1' or '30000/1001'."""
    s = (rate_str or "").strip().rstrip(",")
    if not s:
        return 30.0
    if "/" in s:
        num, _, den = s.partition("/")
        try:
            n, d = float(num), float(den)
            return n / d if d != 0 else 30.0
        except ValueError:
            return 30.0
    try:
        return float(s)
    except ValueError:
        return 30.0


def measure_file(path):
    """Return measured video and audio properties for a single media file."""
    probe = run([
        "ffprobe", "-v", "error", "-count_frames",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,width,height,r_frame_rate,nb_read_frames:stream_tags=rotate:stream_side_data=rotation:format=duration",
        "-of", "json", path,
    ])
    info = json.loads(probe.stdout) if probe.stdout.strip() else {}
    stream = (info.get("streams") or [{}])[0]
    fmt = info.get("format") or {}

    codec = stream.get("codec_name") or ""
    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    raw_rate = stream.get("r_frame_rate") or "30/1"
    fps = round(parse_fps(raw_rate), 3)
    frames = int(stream.get("nb_read_frames") or 0)
    duration = round(float(fmt.get("duration") or 0.0), 3)

    # Check display rotation metadata (common on phone captures)
    rot = 0
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            rot = int(float(tags["rotate"]))
        except ValueError:
            rot = 0
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(float(sd["rotation"]))
            except ValueError:
                pass
    if abs(rot) % 180 == 90:
        width, height = height, width

    lo = run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-af", "ebur128=peak=true", "-f", "null", "-"]).stderr
    i_vals = re.findall(r"I:\s+(-?[\d.]+) LUFS", lo)
    pk_vals = re.findall(r"Peak:\s+(-?[\d.]+) dBFS", lo)
    lufs = float(i_vals[-1]) if i_vals else None
    peak_dbfs = float(pk_vals[-1]) if pk_vals else None

    return {
        "path": path,
        "codec": codec,
        "width": width,
        "height": height,
        "fps": fps,
        "r_frame_rate": raw_rate,
        "frames": frames,
        "duration": duration,
        "lufs": lufs,
        "peak_dbfs": peak_dbfs,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--compare", nargs=2)
    ap.add_argument("--at", default="1.0")
    ap.add_argument("--box", default="0,300,1080,1250")
    ap.add_argument("--json", action="store_true", help="Output structured JSON array instead of text")
    a = ap.parse_args()

    if a.compare:
        from PIL import Image, ImageChops, ImageStat
        box = tuple(int(x) for x in a.box.split(","))
        with tempfile.TemporaryDirectory() as tmp:
            for t in [float(x) for x in a.at.split(",")]:
                ims = []
                for i, v in enumerate(a.compare):
                    raw_fps = run([
                        "ffprobe", "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=r_frame_rate", "-of", "csv=p=0", v,
                    ]).stdout
                    fps = parse_fps(raw_fps)
                    p = os.path.join(tmp, f"{i}.png")
                    subprocess.run([
                        "ffmpeg", "-v", "error", "-y", "-i", v,
                        "-vf", f"select=eq(n\\,{round(t * fps)})", "-frames:v", "1", p,
                    ], check=True)
                    ims.append(Image.open(p).convert("RGB").crop(box))
                d = ImageChops.difference(*ims)
                st = ImageStat.Stat(d)
                print(f"{t:6.2f} s  mean difference per channel {[round(x, 2) for x in st.mean]}  max {[e[1] for e in d.getextrema()]}")
        sys.exit(0)

    files = []
    for p in a.paths:
        if os.path.isdir(p):
            for r, _, fs in os.walk(p):
                files += [
                    os.path.join(r, f) for f in fs
                    if f.lower().endswith((".mp4", ".mov", ".webm")) and ".part." not in f
                ]
        else:
            files.append(p)

    results = [measure_file(f) for f in sorted(files)]
    if a.json:
        out = [
            {
                "path": r["path"],
                "codec": r["codec"],
                "width": r["width"],
                "height": r["height"],
                "fps": r["fps"],
                "frames": r["frames"],
                "duration": r["duration"],
                "lufs": r["lufs"],
                "peak_dbfs": r["peak_dbfs"],
            }
            for r in results
        ]
        print(json.dumps(out, indent=2))
        return

    for r in results:
        v = f"{r['codec']},{r['width']},{r['height']},{r['r_frame_rate']},{r['frames']}"
        lufs_s = f"{r['lufs']}" if r["lufs"] is not None else "no audio"
        pk_s = f"{r['peak_dbfs']}" if r["peak_dbfs"] is not None else "-"
        print(f"{r['path']}\n    video {v}   {r['duration']:.3f} s   loudness {lufs_s} LUFS   peak {pk_s} dBFS")


if __name__ == "__main__":
    main()
