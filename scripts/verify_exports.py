#!/usr/bin/env python3
"""Measure finished exports so reports quote actual measured specs rather than estimates.

  verify_exports.py DIR_OR_FILE... [--json]
        Per file: codec, width, height, fps, frame count, duration, loudness (LUFS), true peak (dBFS).
        For a file in an instagram/, tiktok/ or youtube/ folder, also its post caption, at the path export.py plans
        (the app folder's <name>-<app>-caption.txt, or <stem>-caption.txt beside the video): its length and hashtags
        against the working limits in profiles.json, MISSING, or "none on purpose" for an app whose post.caption is null.
        Builds whose instagram, tiktok and youtube files decode to the same frames end with an IDENTICAL BUILDS notice
        (in --json, "same_frames_as" on each file): no app shifted the layout, which review-report.md must say.
        --config app-export.json reads the project's config (it is also found by itself in a folder above the videos).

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


HERE = os.path.dirname(os.path.abspath(__file__))
APPS = ("instagram", "tiktok", "youtube")


def caption_limits(path=None):
    try:
        return json.load(open(path or os.path.join(HERE, "profiles.json"))).get("captions", {})
    except (OSError, ValueError):
        return {}


def app_of(path):
    """(app, app folder) for an export inside instagram/, tiktok/ or youtube/ (directly or one variant folder down)."""
    d = os.path.dirname(os.path.abspath(path))
    for folder in (d, os.path.dirname(d)):
        if os.path.basename(folder) in APPS:
            return os.path.basename(folder), folder
    return None, None


def shared_caption(video):
    """The app folder's shared caption path for an export, as export.py's caption_plan names it with no post block:
    <app folder>/<name>-<app>-caption.txt, <name> read from the video's own <name>-<app>[-<variant>] stem."""
    app, folder = app_of(video)
    if not app:
        return None
    stem = os.path.splitext(os.path.basename(video))[0]
    cut = stem.rfind(f"-{app}")
    name = stem[:cut] if cut > 0 else stem
    return os.path.join(folder, f"{name}-{app}-caption.txt")


def caption_for(video):
    """The caption file that goes with an export: <stem>-caption.txt beside it, else its app folder's shared
    <name>-<app>-caption.txt. None when there is none."""
    own = os.path.splitext(video)[0] + "-caption.txt"
    if os.path.isfile(own):
        return own
    shared = shared_caption(video)
    return shared if shared and os.path.isfile(shared) else None


def find_config(video):
    """export.py's loaded app-export.json for this export, found in a folder above it whose out folder holds it, or None."""
    d = os.path.dirname(os.path.abspath(video))
    for _ in range(8):
        p = os.path.join(d, "app-export.json")
        if os.path.isfile(p):
            c = load_export_config(p)
            if c and os.path.abspath(video).startswith(os.path.abspath(os.path.join(c["_root"], c["out"])) + os.sep):
                return c
        if os.path.dirname(d) == d:
            break
        d = os.path.dirname(d)
    return None


def load_export_config(path):
    """export.py's load_config(path), or None when export.py or the config cannot be read."""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import export
        return export.load_config(path)
    except Exception:
        return None


def planned_caption(video, app, c):
    """(path, how) export.py's caption_plan gives this video: how is "supplied", "omitted" or "draft"; None when none."""
    import export
    rows = [(os.path.abspath(p), how) for p, how in export.caption_plan(c, app, list(c["variants"]))]
    own = os.path.abspath(os.path.splitext(video)[0] + "-caption.txt")
    _, folder = app_of(video)
    for wanted in (own, None):
        for p, how in rows:
            if p == wanted or (wanted is None and os.path.dirname(p) == folder):
                return p, how
    return rows[0] if rows else None


def check_caption(path, app, limits=None):
    """{chars, hashtags, problems} for one caption file against the app's working limits (profiles.json "captions")."""
    lim = (limits if limits is not None else caption_limits()).get(app, {})
    with open(path, encoding="utf-8") as f:
        text = f.read().strip()
    tags = [t for t in re.findall(r"(?<![\w#/&])#(\w+)", text) if not t.isdigit()]   # not "#1", not a URL's "/#part"
    problems = [] if text else ["empty"]
    if app == "youtube":
        title, _, desc = text.partition("\n")
        if len(title.strip()) > lim.get("title_max_chars", 10 ** 9):
            problems.append(f"title (first line) is {len(title.strip())} characters; working limit {lim['title_max_chars']}")
        if len(desc.strip()) > lim.get("description_max_chars", 10 ** 9):
            problems.append(f"description is {len(desc.strip())} characters; working limit {lim['description_max_chars']}")
    else:
        if len(text) > lim.get("max_chars", 10 ** 9):
            problems.append(f"{len(text)} characters; working limit {lim['max_chars']}")
        first = text.split("\n", 1)[0].strip()
        if len(first) > lim.get("first_line_chars", 10 ** 9):
            problems.append(f"first line is {len(first)} characters; about {lim['first_line_chars']} show before 'more'")
    if len(tags) > lim.get("max_hashtags", 10 ** 9):
        problems.append(f"{len(tags)} hashtags; working limit {lim['max_hashtags']}")
    return {"path": path, "chars": len(text), "hashtags": len(tags), "problems": problems}


def caption_info(video, limits=None, config=None):
    """None for a file outside an app folder; else {app, status, caption, expected, others}.

    status: "on file", "missing" or "omitted" (caption: null in app-export.json). expected is the path export.py's
    caption_plan gives (with config) or names by default, so the two scripts never disagree. others lists any other
    caption files in the app folder, a clash to resolve (only the expected one, or one beside the video, is used)."""
    app, folder = app_of(video)
    if not app:
        return None
    plan = planned_caption(video, app, config) if config else None
    if plan and plan[1] == "omitted":
        return {"app": app, "status": "omitted", "caption": None, "expected": None, "others": []}
    own = os.path.splitext(video)[0] + "-caption.txt"
    expected = plan[0] if plan else shared_caption(video)
    cap = own if os.path.isfile(own) else (expected if expected and os.path.isfile(expected) else None)
    others = sorted(os.path.join(folder, f) for f in os.listdir(folder)
                    if f.endswith(f"-{app}-caption.txt") and os.path.join(folder, f) not in (cap, expected))
    return {"app": app, "status": "on file" if cap else "missing", "caption": check_caption(cap, app, limits) if cap else None,
            "expected": expected, "others": others}


def frames_hash(path):
    """MD5 of every decoded video frame (the picture only, not the container), or None when ffmpeg cannot read it."""
    p = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", "0:v:0", "-f", "hash", "-hash", "md5", "-"], capture_output=True, text=True)
    return (p.stdout.strip().split("=", 1)[-1] or None) if p.returncode == 0 else None


def build_of(path, app):
    """The build an export belongs to: its stem without the last -<app> (<name>-<app>[-<variant>] gives <name>[-<variant>])."""
    stem = os.path.splitext(os.path.basename(path))[0]
    k = stem.rfind(f"-{app}")
    return stem[:k] + stem[k + len(app) + 1:] if k >= 0 else stem


def identical_builds(paths):
    """[(build, [apps])] for each build (name and variant) whose instagram, tiktok and youtube files show the same frames:
    no app shifted the layout. Builds made for fewer than two apps are left out."""
    groups = {}
    for p in paths:
        app, _ = app_of(p)
        if app:
            groups.setdefault(build_of(p, app), {})[app] = p
    out = []
    for build, by_app in sorted(groups.items()):
        if len(by_app) >= 2:
            hashes = {frames_hash(p) for p in by_app.values()}
            if len(hashes) == 1 and None not in hashes:
                out.append((build, sorted(by_app)))
    return out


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
    ap.add_argument("--config", help="the project's app-export.json, to read where captions go and which are null on purpose")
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
    limits = caption_limits()
    given = load_export_config(a.config) if a.config else None
    assert given or not a.config, f"could not read {a.config} as an app-export.json"
    for r in results:
        r["_caption"] = caption_info(r["path"], limits, given or find_config(r["path"]))
    same = identical_builds([r["path"] for r in results])
    same_by_path = {}
    for r in results:
        app, _ = app_of(r["path"])
        for build, apps in same:
            if app in apps and build_of(r["path"], app) == build:
                same_by_path[r["path"]] = [x for x in apps if x != app]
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
                **({"app": r["_caption"]["app"], "caption_status": r["_caption"]["status"], "caption": r["_caption"]["caption"],
                    "caption_clash": r["_caption"]["others"]} if r["_caption"] else {}),
                **({"same_frames_as": same_by_path[r["path"]]} if r["path"] in same_by_path else {}),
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
        ci = r["_caption"]
        if ci and ci["status"] == "omitted":
            print("    caption none on purpose (caption: null in app-export.json)")
        elif ci and ci["caption"]:
            cap = ci["caption"]
            print(f"    caption {cap['path']}   {cap['chars']} characters, {cap['hashtags']} hashtags")
            for p in cap["problems"]:
                print(f"    caption CHECK: {p}")
        elif ci:
            print(f"    caption MISSING: write {ci['expected']} (SKILL.md, \"Post captions\")")
        if ci and ci["others"]:
            print(f"    caption CLASH: this app folder also holds {', '.join(os.path.basename(x) for x in ci['others'])}; "
                  f"keep one caption, named {os.path.basename(ci['expected'] or '')}")
    for build, apps in same:
        print(f"IDENTICAL BUILDS: {build}: {', '.join(apps)} show the same frames: no app shifted the layout. "
              "Say so at the top of review-report.md (one layout already clears every app's bands, or the page ignores ?app=).")


if __name__ == "__main__":
    main()
