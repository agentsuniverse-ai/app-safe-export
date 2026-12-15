#!/usr/bin/env python3
"""Speaker eyes from Apple Vision face landmarks, and which boxes cover them (used by audit.py and export.py --check).

  vision.py IMAGE...      print the faces and eye outlines Vision finds, as JSON (a quick look at what the check sees)

The eye area is the outline Vision's VNDetectFaceLandmarksRequest draws round each eye, not a padded face rectangle: a
box beside the face, or over the forehead, does not count; a box over any part of an eye does. macOS only: the small
Swift helper scripts/face_landmarks.swift is compiled once with swiftc into a cache folder outside the skill
($APP_SAFE_EXPORT_CACHE, else ~/Library/Caches/app-safe-export). Where Vision or swiftc is missing, landmarks() returns
None with the reason, and the callers print "NOT CHECKED" instead of failing.
"""
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(HERE, "face_landmarks.swift")
EYE_COVER_MIN = 0.05   # share of an eye's outline a box must cover before it counts (a box edge grazing a lash does not)
EYE_CARRY = 3.0        # s: a face Vision found this near stands in for one an overlay hides
_HELPER = {}


def cache_dir():
    return os.environ.get("APP_SAFE_EXPORT_CACHE") or os.path.expanduser("~/Library/Caches/app-safe-export")


def helper():
    """(path of the compiled helper, None) or (None, why it is not available). Compiled once per source version."""
    if "r" in _HELPER:
        return _HELPER["r"]
    if platform.system() != "Darwin":
        r = (None, "Apple Vision needs macOS")
    elif not shutil.which("swiftc"):
        r = (None, "swiftc is not installed (xcode-select --install)")
    elif not os.path.isfile(SOURCE):
        r = (None, f"the Vision helper source {os.path.basename(SOURCE)} is missing beside vision.py")
    else:
        tag = hashlib.sha1(open(SOURCE, "rb").read()).hexdigest()[:12]
        exe = os.path.join(cache_dir(), f"face_landmarks-{tag}")
        r = (exe, None)
        if not os.access(exe, os.X_OK):
            os.makedirs(cache_dir(), exist_ok=True)
            tmp = f"{exe}.{os.getpid()}.part"
            try:
                p = subprocess.run(["swiftc", "-O", SOURCE, "-o", tmp], capture_output=True, text=True, timeout=300)
                err = None if p.returncode == 0 and os.path.isfile(tmp) else (p.stderr.strip().splitlines() or ["no output"])[-1][:160]
            except subprocess.TimeoutExpired:
                err = "swiftc took over 300 s"
            if err:
                r = (None, "the Vision helper did not compile: " + err)
                if os.path.exists(tmp):
                    os.remove(tmp)
            else:
                os.replace(tmp, exe)
    _HELPER["r"] = r
    return r


def landmarks(paths, batch=40):
    """({path: [face, ...]}, None) or (None, why). A face: {box, confidence, leftEye, rightEye, ...} in the image's
    pixels, origin top left (see face_landmarks.swift). Images Vision could not read map to []."""
    exe, why = helper()
    if not exe:
        return None, why
    out = {}
    for i in range(0, len(paths), batch):
        part = paths[i:i + batch]
        try:
            p = subprocess.run([exe, *part], capture_output=True, text=True, timeout=300)
            data = json.loads(p.stdout)
        except Exception as exc:
            return None, f"the Vision helper failed ({type(exc).__name__})"
        for rec in data.get("images", []):
            out[rec["path"]] = rec.get("faces") or []
    return out, None


def scale_faces(faces, sx, sy):
    """The same faces with every box and point scaled by (sx, sy), for frames read at another size than 1080 x 1920."""
    def pt(p):
        return [p[0] * sx, p[1] * sy]
    res = []
    for f in faces:
        g = dict(f)
        b = f["box"]
        g["box"] = [b[0] * sx, b[1] * sy, b[2] * sx, b[3] * sy]
        for k in ("leftEye", "rightEye", "leftEyebrow", "rightEyebrow", "faceContour"):
            g[k] = [pt(p) for p in f.get(k) or []]
        res.append(g)
    return res


def _area(poly):
    return abs(sum(poly[i][0] * poly[i - 1][1] - poly[i - 1][0] * poly[i][1] for i in range(len(poly)))) / 2.0


def _clip(poly, box):
    """The part of polygon poly inside box [x0, y0, x1, y1] (Sutherland-Hodgman against the box's four edges)."""
    x0, y0, x1, y1 = box
    for inside, cut in (
        (lambda p: p[0] >= x0, lambda a, b: (x0, a[1] + (b[1] - a[1]) * (x0 - a[0]) / (b[0] - a[0]))),
        (lambda p: p[0] <= x1, lambda a, b: (x1, a[1] + (b[1] - a[1]) * (x1 - a[0]) / (b[0] - a[0]))),
        (lambda p: p[1] >= y0, lambda a, b: (a[0] + (b[0] - a[0]) * (y0 - a[1]) / (b[1] - a[1]), y0)),
        (lambda p: p[1] <= y1, lambda a, b: (a[0] + (b[0] - a[0]) * (y1 - a[1]) / (b[1] - a[1]), y1)),
    ):
        src, poly = poly, []
        for i, cur in enumerate(src):
            prev = src[i - 1]
            if inside(cur):
                if not inside(prev):
                    poly.append(cut(prev, cur))
                poly.append(cur)
            elif inside(prev):
                poly.append(cut(prev, cur))
        if not poly:
            return []
    return poly


def eyes_covered(face, box):
    """[(eye, share of it covered)] for each of the face's eye outlines that box covers by EYE_COVER_MIN or more."""
    out = []
    for eye in ("leftEye", "rightEye"):
        poly = [tuple(p) for p in face.get(eye) or []]
        whole = _area(poly) if len(poly) >= 3 else 0.0
        if whole <= 0:
            continue
        cut = _clip(poly, box)
        share = _area(cut) / whole if len(cut) >= 3 else 0.0
        if share >= EYE_COVER_MIN:
            out.append((eye, share))
    return out


def eye_box(face):
    """[x0, y0, x1, y1] round both eye outlines (rounded), or None."""
    pts = (face.get("leftEye") or []) + (face.get("rightEye") or [])
    if not pts:
        return None
    return [round(min(p[0] for p in pts)), round(min(p[1] for p in pts)), round(max(p[0] for p in pts)), round(max(p[1] for p in pts))]


def eye_problems(faces, boxes):
    """[(face index, label, box, [(eye, share)])] for each labelled box [(label, [x0, y0, x1, y1])] over a face's eyes."""
    out = []
    for i, f in enumerate(faces):
        for label, box in boxes:
            hit = eyes_covered(f, box)
            if hit:
                out.append((i, label, box, hit))
    return out


def carry_faces(times, faces):
    """faces[i] for each sampled time, a frame with none taking the faces of the nearest frame with one within EYE_CARRY
    seconds (an overlay over the eyes can hide the face from Vision): [(faces, time they were found at or None)]."""
    found = [i for i, f in enumerate(faces) if f]
    out = []
    for i, t in enumerate(times):
        if faces[i]:
            out.append((faces[i], t))
            continue
        near = min(found, key=lambda j: abs(times[j] - t), default=None)
        out.append((faces[near], times[near]) if near is not None and abs(times[near] - t) <= EYE_CARRY else ([], None))
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    res, why = landmarks([os.path.abspath(p) for p in sys.argv[1:]])
    if res is None:
        sys.exit(f"NOT CHECKED: {why}")
    print(json.dumps({p: [{"box": [round(v) for v in f["box"]], "eyes": eye_box(f), "confidence": round(f["confidence"], 3)} for f in fs]
                      for p, fs in res.items()}, indent=2))
