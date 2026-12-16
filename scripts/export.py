#!/usr/bin/env python3
"""Check and export a canvas-page video once per platform, each laid out for that platform's safe area.

Copy this file next to the project's page together with an app-export.json (see references/page-contract.md), then:

  python3 export.py                              every app x every variant into <out>/<app>/<variant>/ (or <out>/<app>/ with "flat")
  python3 export.py tiktok                       one app, all its variants
  python3 export.py youtube b                    one video
  python3 export.py all [variant]                one file of the tightest ("all") layout, for audit.py; never posted
  python3 export.py --check [app] [variant]      no export: step every frame, list what crosses that app's bands, where
                                                 boxes marked with a role (hook, caption, face) sit wrong, which boxes cover a
                                                 speaker's eyes (Apple Vision landmarks, macOS; --eyes-every 0 skips it), when
                                                 the registered content sits off-centre, and what it could not check
  python3 export.py --boxes DIR [app] [variant]  no export: dump every frame's registered boxes (to compare before/after)
  python3 export.py <app> <variant> --stills DIR --at 0.5 3 12.4 [--safe]   exact stills at those seconds (names first: --at takes every number after it)
  python3 export.py --diff DIR_A DIR_B [--ignore LABEL ...]                 compare two --boxes dumps
  python3 export.py --post [app] [variant]       no render: copy configured post files (caption, DM) beside exported videos
  python3 export.py --captions [app] [variant]   no render: list each app folder's post caption: supplied, on file, or MISSING
  python3 export.py --review [--issues FILE]     no render: build <out>/review.png from existing instagram/tiktok/youtube exports
  python3 export.py --render-as-is OUT.mp4 [variant]   one video of the page as it is (no ?app=, no per-app layout), for audit.py

Optional config settings:
  "post": {"caption": ..., "dm": ...}  optional caption and DM files placed beside exported videos (null omits one)
                                       Every export should end with one caption per app folder: with no "caption" here,
                                       the agent drafts <out>/<app>/<name>-<app>-caption.txt (SKILL.md, "Post captions")
  "apps": ["instagram"]                on a variant: limit which apps it is made, checked, and posted for ("all" takes all)
  "flat": true                         put videos and variant post files directly in <out>/<app>/ (variant "main" drops suffix)
  "strip_metadata": true               drop container metadata, chapters, and version tags in the same ffmpeg pass

"all" is the combined-tightest layout; it can be checked, dumped and stilled, and `export.py all [variant]` renders it to one
file, <out>/all/<name>-all.mp4, for audit.py (Mode A on an editable page). It is never posted and gets no caption.
--render-as-is opens the page with no ?app= (what a browser shows; "all" on a page that loads safe_area.js) and writes one
.mp4 with the variant's audio, so audit.py can show what the current layout gets wrong before anything is changed.

How it works: headless Chrome opens <page>?<variant query>&app=<app>, stops the page's animation clock, draws each frame
at its exact timestamp once every video has finished seeking, and pipes PNG frames to ffmpeg. Requires `playwright`,
Google Chrome (`channel="chrome"`), and `ffmpeg`. Serves the project root itself on the configured port, or on a free
port when that one is taken, so it never captures another server's page. To export from a server you already run on that
port (for example a dev server that compiles the page), set "use_existing_server": true in app-export.json.
"""
import argparse
import asyncio
import base64
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
READY = "() => document.fonts.status === 'loaded' && typeof frame === 'function' && typeof DUR === 'number' && (window.__EXPORT_READY === undefined || window.__EXPORT_READY === true) && (typeof VD !== 'object' || Object.values(VD).every(v => v.readyState >= 2 && v.duration))"
READY_AWAIT = "async () => { if (window.__EXPORT_READY !== undefined && window.ready && typeof window.ready.then === 'function') await window.ready; }"
SETUP = "() => { if (typeof loop === 'function') window.loop = () => {}; }"
SETTLED = "() => typeof VD !== 'object' || Object.values(VD).every(v => !v.seeking && v.readyState >= 2)"


def load_config(path):
    path = path or os.path.join(HERE, "app-export.json")
    assert os.path.isfile(path), f"no config at {path}; see references/page-contract.md in the app-safe-export skill"
    c = json.load(open(path))
    c["_root"] = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), c.get("root", ".")))
    c.setdefault("port", 8810)
    c.setdefault("fps", 30)
    c.setdefault("canvas", "#c")
    c.setdefault("apps", ["instagram", "tiktok", "youtube"])
    c.setdefault("audio_gain_db", 0)
    c.setdefault("crf", 17)
    c.setdefault("hooks", {})
    assert c.get("variants"), 'config needs at least one variant, for example {"main": {"query": "", "audio": "mix.wav"}}'
    assert "variants" not in (c.get("post") or {}), 'a variant\'s own caption or DM goes in "variants.<v>.post", not "post.variants"'
    for v, d in c["variants"].items():
        assert not {"caption", "dm"} & set(d), f'variants.{v}: its own caption or DM goes in "variants.{v}.post": {{"caption": ..., "dm": ...}}'
        assert d.get("apps", c["apps"]) and set(d.get("apps", c["apps"])) <= set(c["apps"]), f'variants.{v}.apps must name one or more of {c["apps"]}'
    return c


def opt(c, v, key):
    return c["variants"][v].get(key, c.get(key, False))


def for_app(c, app, vs):
    return [v for v in vs if app == "all" or app in c["variants"][v].get("apps", c["apps"])]


def port_busy(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def serve(c):
    if c.get("use_existing_server"):
        assert port_busy(c["port"]), f'"use_existing_server" is set but nothing listens on port {c["port"]}: start that server first'
        return None
    if port_busy(c["port"]):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        print(f"port {c['port']} is taken by another server; serving {c['_root']} on port {free} instead", flush=True)
        c["port"] = free
    code = (
        "import http.server, os\n"
        "class H(http.server.SimpleHTTPRequestHandler):\n"
        "    def log_message(self, *a): pass\n"
        "    def send_head(self):\n"
        "        r = self.headers.get('Range'); p = self.translate_path(self.path)\n"
        "        if not r or not os.path.isfile(p): return super().send_head()\n"
        "        size = os.path.getsize(p); a, _, b = r.replace('bytes=', '').partition('-'); a = int(a or 0); b = min(int(b) if b else size - 1, size - 1)\n"
        "        f = open(p, 'rb'); f.seek(a); self.send_response(206); self.send_header('Content-Type', self.guess_type(p)); self.send_header('Accept-Ranges', 'bytes')\n"
        "        self.send_header('Content-Range', f'bytes {a}-{b}/{size}'); self.send_header('Content-Length', str(b - a + 1)); self.end_headers(); self._left = b - a + 1; return f\n"
        "    def copyfile(self, src, dst):\n"
        "        n = getattr(self, '_left', None)\n"
        "        if n is None: return super().copyfile(src, dst)\n"
        "        while n > 0:\n"
        "            d = src.read(min(65536, n))\n"
        "            if not d: break\n"
        "            dst.write(d); n -= len(d)\n"
        "class S(http.server.ThreadingHTTPServer):\n"
        "    request_queue_size = 256\n"   # parallel exports of a page that loads many files at once: none is dropped
        "    allow_reuse_address = True\n"
        f"S(('127.0.0.1', {c['port']}), H).serve_forever()\n"
    )
    p = subprocess.Popen([sys.executable, "-c", code], cwd=c["_root"])
    time.sleep(1.0)
    return p


def url(c, app, v, safe):
    q = [x for x in [c["variants"][v].get("query", ""), "" if app in ("all", None) else f"app={app}", "safe" if safe else "", f"fresh={int(time.time())}"] if x]
    return f"http://127.0.0.1:{c['port']}/{c['page']}?" + "&".join(q)


async def open_page(pw, c, app, v, safe=False):
    b = await pw.chromium.launch(channel="chrome", headless=True, args=["--autoplay-policy=no-user-gesture-required"])
    is_dom = c.get("capture") == "dom"
    pg = await b.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1) if is_dom else await b.new_page(viewport={"width": 1200, "height": 900})
    await pg.goto(url(c, app, v, safe))
    ready = c["hooks"].get("ready")
    await pg.wait_for_function(ready or READY, timeout=120000)
    if not ready:   # a page that sets __EXPORT_READY: also await its window.ready promise
        await pg.evaluate(READY_AWAIT)
    if is_dom:
        stage = c.get("stage", "#stage")
        c["_dom_stage"] = stage if stage and await pg.locator(stage).count() > 0 else None
    got = await pg.evaluate("() => typeof APP === 'string' ? APP : null")
    if app is None:   # --render-as-is: whatever the page does with no ?app=
        print(f"as is: the page's APP is {got!r}" if got else "as is: the page sets no APP (no safe_area.js)", flush=True)
    else:
        assert got == app, f"the page says its app is {got!r}, not {app!r}"
    await pg.evaluate(c["hooks"].get("setup", SETUP))
    await pg.wait_for_timeout(300)
    return b, pg


async def close(b):
    # Browser teardown can occasionally hang after long renders; bound teardown wait.
    try:
        await asyncio.wait_for(b.close(), 20)
    except Exception:
        pass


async def draw(pg, c, t):
    settled = c["hooks"].get("settled", SETTLED)
    await pg.evaluate("t => frame(t)", t)
    for _ in range(3):
        await pg.wait_for_function(settled, timeout=30000)
        await pg.evaluate("t => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => { frame(t); r(); })))", t)
        if await pg.evaluate(settled):
            break


async def png(pg, c):
    if c.get("capture") == "dom":
        stage = c.get("_dom_stage", c.get("stage", "#stage"))
        return await (pg.locator(stage).screenshot(type="png") if stage else pg.screenshot(type="png"))
    return base64.b64decode((await pg.evaluate("s => document.querySelector(s).toDataURL('image/png')", c["canvas"])).split(",")[1])


# Role checks (safe_area.js mark(..., { role })): where a hook, a caption or a face sits, not only whether it crosses a band.
ROLE_TOL = 4   # px a box may reach past its zone, or into a face, before it counts
BALANCE_TOL = 30   # px; used only when no scripts/profiles.json with "balance" is found (export.py may be copied on its own)
BALANCE_LINES = 8   # off-centre spans printed before "and N more"


def _px(n):
    return f"{int(round(n))} px"


def _overlap(a, b):
    """Width and height of the overlap of two [x0, y0, x1, y1] boxes (0, 0 when they do not meet)."""
    return max(0, min(a[2], b[2]) - max(a[0], b[0])), max(0, min(a[3], b[3]) - max(a[1], b[1]))


def _bands_under(box, safe):
    """The app bands a box reaches into, as [(name, px)], the same rules as safe_area.js's band check."""
    x0, y0, x1, y1 = box
    out = []
    if y0 < safe["top"] - 0.5:
        out.append(("the top bar", safe["top"] - y0))
    if y1 > safe["bottom"] + 0.5:
        out.append(("the bottom band", y1 - safe["bottom"]))
    if x1 > safe["col"] + 0.5 and y1 > safe["colTop"]:
        out.append(("the button column", x1 - safe["col"]))
    if x0 < safe["left"] - 0.5:
        out.append(("the left edge", safe["left"] - x0))
    if x1 > safe["right"] + 0.5:
        out.append(("the right edge", x1 - safe["right"]))
    return out


def role_problems(items, safe, zones):
    """What a frame's role-marked boxes get wrong, as [(key, text, size, label)]: key groups the same problem across frames
    and labels (every caption word outside the caption zone is one problem), size ranks the worst, label is the box named.

    items: window.SAFE_ITEMS of one frame ({label, role, box, eyes}); safe: SAFE; zones: ZONES (scripts/profiles.json)."""
    out = []
    for it in items:
        role, box, label = it.get("role"), it["box"], it["label"]
        if role in ("hook", "caption"):
            name = "hook" if role == "hook" else "captions"
            z = zones.get(name)
            if not z:
                continue
            gap = {"above": z[1] - box[1], "below": box[3] - z[3], "left of": z[0] - box[0], "right of": box[2] - z[2]}
            far = {k: v for k, v in gap.items() if v > ROLE_TOL}
            if far:
                where = ", ".join(f"{_px(v)} {k}" for k, v in far.items())
                out.append((f"{role} outside zone", f"{role} outside the {name} zone {z}: {label} {box}, {where} it", max(far.values()), label))
        if role == "face":
            for band, px in _bands_under(box, safe):
                if px > ROLE_TOL:
                    out.append((f"face under band|{label}|{band}", f"face under {band}: {label} {box}, {_px(px)} in", px, label))
            for other in items:
                if other is it or other.get("role") == "face":
                    continue
                w, h = _overlap(box, other["box"])
                if w > ROLE_TOL and h > ROLE_TOL:
                    out.append((f"face covered|{label}", f"face covered: {other['label']} {other['box']} over {label} {box}, {w} x {h} px", w * h, other["label"]))
                eyes = it.get("eyes")
                if eyes:
                    w, h = _overlap(eyes, other["box"])
                    if w > 0 and h > 0:
                        out.append((f"over eyes|{label}", f"over the eyes: {other['label']} {other['box']} on {label}'s eye area {eyes}", w * h, other["label"]))
    return out


def _skill_dirs():
    """Where the skill's scripts may be: beside this file, then the project's or the user's installed skill."""
    return (HERE, os.path.join(os.getcwd(), ".claude", "skills", "app-safe-export", "scripts"),
            os.path.expanduser("~/.claude/skills/app-safe-export/scripts"))


def _vision():
    """scripts/vision.py beside this file or in the installed skill, or None (export.py may be copied on its own)."""
    for d in _skill_dirs():
        if os.path.isfile(os.path.join(d, "vision.py")):
            if d not in sys.path:
                sys.path.insert(0, d)
            import vision
            return vision
    return None


def eye_problems(times, faces, frames_items):
    """[(i, key, text, size, label)] for registered boxes over a speaker's eyes as Apple Vision outlines them, on the
    sampled frames. times: their seconds; faces: Vision's faces per frame (1080 x 1920); frames_items: SAFE_ITEMS per frame.
    A frame where Vision found no face (an overlay can hide it) uses the faces of the nearest frame with one (vision.py)."""
    vision = _vision()
    out = []
    for i, (fs, found_at) in enumerate(vision.carry_faces(times, faces)):
        boxes = [(it["label"], it["box"]) for it in frames_items[i] if it.get("role") != "face"]
        for _, label, box, hit in vision.eye_problems(fs, boxes):
            eyes = " and ".join(f"{'left' if e == 'leftEye' else 'right'} eye {s:.0%}" for e, s in hit)
            seen = "" if found_at == times[i] else f", eyes from {found_at:.2f} s (hidden here)"
            out.append((i, f"over eyes (Vision)|{label}", f"over the speaker's eyes (Apple Vision outline): {label} {box} covers the {eyes}{seen}",
                        int(round(100 * max(s for _, s in hit))), label))
    return out


def balance_tolerance():
    """balance.tolerance_px from scripts/profiles.json beside this file or in the installed skill, else BALANCE_TOL."""
    for d in _skill_dirs():
        try:
            with open(os.path.join(d, "profiles.json")) as f:
                return float(json.load(f)["balance"]["tolerance_px"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return BALANCE_TOL


def frame_content(items, col_top=880, width=1080, height=1920):
    """The x extent of a frame's registered boxes (every role, clipped to the frame) as {x0, x1, x1_low}, x1_low being
    the right edge of the boxes that reach below col_top (where the button column is; None when none does), or None
    when nothing registered is on screen."""
    on = [(max(0, b[0]), min(width, b[2]), b[3]) for b in (it["box"] for it in items)
          if b[2] > 0 and b[0] < width and b[3] > 0 and b[1] < height]
    if not on:
        return None
    low = [x1 for _, x1, y1 in on if y1 > col_top]
    return {"x0": min(x0 for x0, _, _ in on), "x1": max(x1 for _, x1, _ in on), "x1_low": max(low) if low else None}


def balance_spans(frames, fps, tol, col_top=880, width=1080, height=1920):
    """Runs of frames whose registered content sits off-centre: the union of the frame's registered boxes (every role,
    clipped to the frame) has its centre more than tol px from x = width / 2. One run per side, as
    [{first, last, n, typical, worst}]: typical is the frame with the median offset, worst the one furthest off, each
    {t, x0, x1, x1_low, centre, offset} (offset < 0: left of centre; x1_low as in frame_content), so a few extreme
    frames (a title popping in) do not speak for the run. A frame with nothing registered on screen neither starts nor
    ends a run. frames: SAFE_ITEMS per frame."""
    spans, cur = [], None
    for i, items in enumerate(frames):
        fc = frame_content(items, col_top, width, height)
        if fc is None:
            continue
        x0, x1 = fc["x0"], fc["x1"]
        centre = (x0 + x1) / 2.0
        offset = centre - width / 2.0
        if abs(offset) <= tol:
            cur = None
            continue
        t = i / fps
        if cur is None or (cur[-1]["offset"] < 0) != (offset < 0):
            cur = []
            spans.append(cur)
        cur.append({"t": t, "x0": x0, "x1": x1, "x1_low": fc["x1_low"], "centre": centre, "offset": offset})
    out = []
    for run in spans:
        by_size = sorted(run, key=lambda f: (abs(f["offset"]), f["t"]))
        out.append({"first": run[0]["t"], "last": run[-1]["t"], "n": len(run),
                    "typical": by_size[(len(run) - 1) // 2], "worst": max(run, key=lambda f: abs(f["offset"]))})
    return out


def balance_lines(bal, col):
    """The --check lines for balance_spans() output: raw, for a person to judge (a layout can be off-centre on purpose)."""
    tol = bal["tol"]
    if bal.get("frames") == 0:
        return ["  balance: nothing registered on any frame"]
    if not bal["spans"]:
        return [f"  balance: registered content centred within {tol:g} px of x 540 on every frame"]
    lines = [f"  balance (the union of registered boxes, its centre more than {tol:g} px from x 540; can be on purpose,"
             " a face on one side and an inset on the other):"]
    def where(f):
        side = "left" if f["offset"] < 0 else "right"
        return (f"{f['t']:.2f} s: content x {int(round(f['x0']))}-{int(round(f['x1']))}, centre {int(round(f['centre']))},"
                f" {_px(abs(f['offset']))} {side} of 540")
    for sp in bal["spans"][:BALANCE_LINES]:
        ty, wo = sp["typical"], sp["worst"]
        low = ty.get("x1_low")   # only boxes reaching below colTop meet the column
        gap = ("" if col is None or low is None else f", gap to the column (x {col}) {_px(col - low)}" if low <= col
               else f", {_px(low - col)} past the column's x {col}")
        lines.append(f"  {sp['first']:6.2f}-{sp['last']:6.2f} s  {sp['n']:4d} fr  off-centre, look at it: typical frame {where(ty)};"
                     f" left gap {_px(ty['x0'])}{gap}")
        if int(round(wo["offset"])) != int(round(ty["offset"])):
            lines.append(f"    worst frame {where(wo)}")
    if len(bal["spans"]) > BALANCE_LINES:
        lines.append(f"    and {len(bal['spans']) - BALANCE_LINES} more off-centre spans")
    return lines


def check_report(app, v, res):
    """The lines --check prints for one app and variant from what the page returned (see check())."""
    s = res["safe"] or {}
    lines = [f"{app} {v}: {res['frames']} frames, bands top {s.get('top')} bottom {s.get('bottom')} column {s.get('col')}"]
    for k, o in sorted(res["out"].items(), key=lambda kv: kv[1]["first"]):
        lines.append(f"  {o['first']:6.2f}-{o['last']:6.2f} s  {o['n']:4d} fr  {o['at']}")
    if not res["out"]:
        lines.append("  nothing crosses a band")
    roles = res.get("roles")
    if roles is None:   # the page's safe_area.js is an older copy without window.SAFE_ITEMS
        lines.append("  NOT CHECKED: hook and caption placement, faces, balance: the page sets no window.SAFE_ITEMS (an older safe_area.js, or none);")
        lines.append("    copy scripts/safe_area.js into the page and register them with mark(..., { role: \"hook\" | \"caption\" | \"face\" })")
    else:
        if res["problems"]:
            lines.append("  roles (hook, caption and face against this app's zones; eyes by Apple Vision):")
            for k, o in sorted(res["problems"].items(), key=lambda kv: kv[1]["first"]):
                own = o["spans"][o["label"]]   # each label's own first and last second, never one span for the group
                more = sorted((l for l in o["spans"] if l != o["label"]), key=lambda l: o["spans"][l][0])
                tail = "; also " + ", ".join(f"{l} {o['spans'][l][0]:.2f}-{o['spans'][l][1]:.2f} s" for l in more[:5]) if more else ""
                tail += f" and {len(more) - 5} more" if len(more) > 5 else ""
                lines.append(f"  {own[0]:6.2f}-{own[1]:6.2f} s  {own[2]:4d} fr  {o['at']}{tail}")
        counts = ", ".join(f"{roles.get(r, 0)} {r}" for r in ("hook", "caption", "face", "graphic"))
        lines.append(f"  registered: {res['labels']} labels; with a role: {counts}" + ("" if res["problems"] else "; no role problems"))
        seen = (res.get("eyes") or {}).get("faces")
        face_what = ("faces not checked under a band or covered (eyes: by Apple Vision, below): inspect the stills" if seen
                     else "faces not checked (under a band, covered, eyes): inspect the stills")
        for r, what in (("hook", "hook placement not checked"), ("caption", "caption placement not checked"), ("face", face_what)):
            if not roles.get(r):
                lines.append(f"  NOT CHECKED: 0 {r}s registered: {what}")
    eyes = res.get("eyes")
    if eyes and eyes.get("checked"):
        lines.append(f"  eyes: Apple Vision found a face in {eyes['faces']} of {eyes['samples']} frames sampled every {eyes['every']:g} s"
                     + ("" if eyes["faces"] else "; NOT CHECKED: no face it could see (a drawn face, or none)"))
    elif eyes:
        lines.append(f"  NOT CHECKED: the speaker's eyes by Apple Vision: {eyes['note']}")
    if res.get("balance") is not None:
        lines += balance_lines(res["balance"], s.get("col"))
    lines.append("  NOT CHECKED: anything the page does not register, boxes over each other (except on faces), readability:")
    lines.append("    look at --stills DIR --at <seconds> --safe before calling this clean")
    return lines


async def eye_frames(pw, c, app, v, every, tmp):
    """Clean frames (no ?safe guides) every `every` seconds as PNGs in tmp: [(frame index, path)]."""
    b, pg = await open_page(pw, c, app, v)
    n = await pg.evaluate("fps => typeof NFRAMES === 'number' ? NFRAMES : Math.round(DUR * fps)", c["fps"])
    out = []
    for i in range(0, n, max(1, int(round(every * c["fps"])))):
        await draw(pg, c, i / c["fps"])
        p = os.path.join(tmp, f"{app}-{v}-{i:06d}.png")
        open(p, "wb").write(await png(pg, c))
        out.append((i, p))
    await close(b)
    return out


async def check(pw, c, app, v, eyes_every=0.5):
    b, pg = await open_page(pw, c, app, v, True)
    res = await pg.evaluate("""fps => { const out = {}; const n = typeof NFRAMES === "number" ? NFRAMES : Math.round(DUR * fps);
      const items = []; let hasItems = false;
      for (let i = 0; i < n; i++) { const t = i / fps; frame(t); for (const h of (window.SAFE_HITS || [])) { const k = h.replace(/\\[.*$/, '').trim(); (out[k] = out[k] || { first: t, last: t, n: 0, at: h }); out[k].last = t; out[k].n++; }
        if (Array.isArray(window.SAFE_ITEMS)) { hasItems = true; items.push(window.SAFE_ITEMS); } }
      return { frames: n, out, items: hasItems ? items : null, safe: typeof SAFE === 'object' ? SAFE : null, zones: typeof ZONES === 'object' ? ZONES : null }; }""", c["fps"])
    await close(b)
    frames = res.pop("items")
    res["roles"] = None
    if frames is not None:
        zones, safe = res["zones"] or {}, {**{"colTop": 880, "left": 75, "right": 1005}, **(res["safe"] or {})}
        roles, labels, problems = {}, set(), {}
        for i, items in enumerate(frames):
            t = i / c["fps"]
            for it in items:
                labels.add(it["label"])
                if it.get("role"):
                    roles.setdefault(it["role"], set()).add(it["label"])
            seen = set()
            for key, text, px, label in role_problems(items, safe, zones):
                o = problems.setdefault(key, {"first": t, "last": t, "n": 0, "at": text, "px": px, "label": label, "spans": {}})
                span = o["spans"].setdefault(label, [t, t, 0])
                if (key, label) not in seen:
                    seen.add((key, label))
                    span[1], span[2] = t, span[2] + 1
                if key not in seen:   # frames, not boxes
                    seen.add(key)
                    o["last"], o["n"] = t, o["n"] + 1
                if px > o["px"]:
                    o["at"], o["px"], o["label"] = text, px, label
        res.update(roles={r: len(ls) for r, ls in roles.items()}, labels=len(labels), problems=problems)
        tol = balance_tolerance()
        res["balance"] = {"tol": tol, "spans": balance_spans(frames, c["fps"], tol, safe["colTop"]),
                          "frames": sum(1 for items in frames if frame_content(items, safe["colTop"]) is not None)}
        if eyes_every:
            vision = _vision()
            res["eyes"] = {"checked": False, "note": "vision.py is not beside export.py nor in the installed skill"}
            if vision:
                import tempfile
                with tempfile.TemporaryDirectory() as tmp:
                    shots = await eye_frames(pw, c, app, v, eyes_every, tmp)
                    found, why = vision.landmarks([p for _, p in shots])
                    if found is None:
                        res["eyes"]["note"] = why
                    else:
                        faces = []
                        for _, p in shots:
                            from PIL import Image
                            with Image.open(p) as shot:
                                w, h = shot.size
                            faces.append(vision.scale_faces(found.get(p, []), 1080.0 / w, 1920.0 / h))
                        res["eyes"] = {"checked": True, "faces": sum(1 for f in faces if f), "samples": len(shots), "every": eyes_every}
                        times = [i / c["fps"] for i, _ in shots]
                        for k, key, text, px, label in eye_problems(times, faces, [frames[i] for i, _ in shots]):
                            t = times[k]
                            o = problems.setdefault(key, {"first": t, "last": t, "n": 0, "at": text, "px": px, "label": label, "spans": {}})
                            span = o["spans"].setdefault(label, [t, t, 0])
                            span[1], span[2] = t, span[2] + 1
                            o["last"], o["n"] = t, o["n"] + 1
                            if px > o["px"]:
                                o["at"], o["px"], o["label"] = text, px, label
    print("\n".join(check_report(app, v, res)), flush=True)


async def boxes(pw, c, app, v, out):
    os.makedirs(out, exist_ok=True)
    b, pg = await open_page(pw, c, app, v, True)
    res = await pg.evaluate("fps => { const out = []; const n = typeof NFRAMES === 'number' ? NFRAMES : Math.round(DUR * fps); for (let i = 0; i < n; i++) { frame(i / fps); out.push(window.SAFE_BOXES || []); } return out; }", c["fps"])
    await close(b)
    s = json.dumps(res)
    open(os.path.join(out, f"{app}-{v}.json"), "w").write(s)
    print(f"{app} {v}: {len(res)} frames, {sum(len(f) for f in res)} boxes, {hashlib.sha1(s.encode()).hexdigest()[:12]}", flush=True)


def diff(a, b, ignore):
    for name in sorted(set(os.listdir(a)) & set(os.listdir(b))):
        A, B = json.load(open(os.path.join(a, name))), json.load(open(os.path.join(b, name)))
        bad = []
        labels = set()
        for i, (fa, fb) in enumerate(zip(A, B)):
            fa, fb = [x for x in fa if x[0] not in ignore], [x for x in fb if x[0] not in ignore]
            if fa != fb:
                bad.append(i)
                labels |= {x[0] for x in fa + fb if x not in fa or x not in fb}
        print(f"{name}: " + ("identical" if not bad and len(A) == len(B) else f"{len(bad)} frames differ (frames {bad[0]} to {bad[-1]}), {len(labels)} labels, e.g. {sorted(labels)[:6]}" if bad else f"frame counts differ: {len(A)} and {len(B)}"))


async def stills(pw, c, app, v, out, safe, ts):
    os.makedirs(out, exist_ok=True)
    b, pg = await open_page(pw, c, app, v, safe)
    for t in ts:
        await draw(pg, c, t)
        open(os.path.join(out, f"{app}-{v}-{t:06.2f}.png"), "wb").write(await png(pg, c))
    await close(b)


def target(c, app, v):
    flat = opt(c, v, "flat")
    sub = [] if v in ("", "-", "main") and (flat or len(c["variants"]) == 1) else [v]
    return os.path.join(c["_root"], c["out"], app, *([] if flat else sub)), "-".join([c["name"], app] + sub)


# Optional sidecar post files (caption and DM text) placed beside rendered platform videos.
POST = (("caption", "caption.txt"), ("dm", "bundle-dm.txt"))


def has_post_config(c):
    if isinstance(c.get("post"), dict):
        return True
    return any(isinstance(d.get("post"), dict) for d in c["variants"].values())


def post_value(block, kind, app, where):
    assert kind in block, f'{where} has no "{kind}": give a path, a map by app, or null to leave it out on purpose'
    val = block[kind]
    if isinstance(val, dict):
        assert app in val, f'{where}.{kind} has no entry for {app}: add one (null leaves it out on purpose)'
        val = val[app]
    return val


def post_plan(c, app, vs):
    plan = []
    vs = for_app(c, app, vs)
    top_post = c.get("post")
    for kind, _ in POST:
        shared = [v for v in vs if kind not in (c["variants"][v].get("post") or {})]
        if shared and isinstance(top_post, dict):
            plan.append((kind, post_value(top_post, kind, app, "post"), os.path.join(c["_root"], c["out"], app), f"{c['name']}-{app}"))
        for v in vs:
            if v not in shared:
                plan.append((kind, post_value(c["variants"][v]["post"], kind, app, f"variants.{v}.post"), *target(c, app, v)))
    return plan


def check_post(c, apps, vs):
    for app in apps:
        plan = post_plan(c, app, vs)
        dst = [os.path.join(*target(c, app, v)) + ".mp4" for v in for_app(c, app, vs)] + [os.path.join(f, f"{s}-{dict(POST)[k]}") for k, src, f, s in plan if src is not None]
        assert len(dst) == len(set(dst)), f"{app}: two files would land on one path: {sorted({d for d in dst if dst.count(d) > 1})}"
        for kind, src, _, _ in plan:
            if src is None:
                continue
            p = os.path.join(c["_root"], src)
            assert os.path.isfile(p), f"{app} {kind}: {p} does not exist; write it before the export"
            if kind == "dm" and p.endswith(".json"):
                assert (json.load(open(p)).get("dmText") or "").strip(), f"{p} holds no dmText"


def write_post(c, apps, vs):
    if not has_post_config(c):
        return
    for app in apps:
        for kind, src, folder, stem in post_plan(c, app, vs):
            if src is None:
                print(f"{app}: no {kind} (null in app-export.json)", flush=True)
                continue
            src = os.path.join(c["_root"], src)
            os.makedirs(folder, exist_ok=True)
            dst = os.path.join(folder, f"{stem}-{dict(POST)[kind]}")
            if kind == "dm" and src.endswith(".json"):
                open(dst, "w").write(json.load(open(src))["dmText"].strip() + "\n")
            else:
                shutil.copyfile(src, dst)
            print(f"{app}: {kind} -> {dst}", flush=True)


def caption_plan(c, app, vs):
    """[(path, how)] for the caption files this app's folder should end with. how: "supplied" (copied from the path in
    app-export.json), "omitted" (null there: none on purpose) or "draft" (nothing configured: the agent writes it)."""
    vs = for_app(c, app, vs)
    rows = []
    if has_post_config(c):
        rows = [(os.path.join(f, f"{s}-caption.txt"), "omitted" if src is None else "supplied")
                for kind, src, f, s in post_plan(c, app, vs) if kind == "caption"]
    own = [v for v in vs if "caption" in (c["variants"][v].get("post") or {})]
    if not isinstance(c.get("post"), dict) and len(own) < len(vs):
        rows.append((os.path.join(c["_root"], c["out"], app, f"{c['name']}-{app}-caption.txt"), "draft"))
    return rows


def _has_text(path):
    if not os.path.isfile(path):
        return False
    with open(path, encoding="utf-8") as f:
        return bool(f.read().strip())


def caption_report(c, apps, vs):
    """Print each app folder's caption file and whether it is there; returns the paths still missing."""
    missing = []
    print("captions (one per app folder, pasted when posting):", flush=True)
    for app in [x for x in apps if x != "all"]:
        for path, how in caption_plan(c, app, vs):
            rel = os.path.relpath(path, c["_root"])
            there = _has_text(path)
            if how == "draft" and not there:   # or one <stem>-caption.txt beside every exported video, as verify_exports.py accepts
                own = [os.path.join(*target(c, app, v)) + "-caption.txt" for v in for_app(c, app, vs)
                       if os.path.isfile(os.path.join(*target(c, app, v)) + ".mp4")]
                if own and all(_has_text(p) for p in own):
                    there, rel = True, ", ".join(os.path.relpath(p, c["_root"]) for p in own)
            if how == "omitted":
                print(f"  {app:9s}  none on purpose (caption: null in app-export.json)", flush=True)
            elif there:
                note = "copied from the path in app-export.json" if how == "supplied" else "not in app-export.json: an agent draft unless the user wrote it"
                print(f"  {app:9s}  on file   {rel}  ({note})", flush=True)
            else:
                missing.append(path)
                todo = "run --post to copy it" if how == "supplied" else "draft it from the video's words and on-screen text (SKILL.md, \"Post captions\")"
                print(f"  {app:9s}  MISSING   {rel}: {todo}", flush=True)
    return missing


def _find_review_script():
    candidates = [
        os.path.join(HERE, "review_png.py"),
        os.path.expanduser("~/.claude/skills/app-safe-export/scripts/review_png.py"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def try_generate_review(c, strict=False, issues=None):
    """Build <out>/review.png if primary MP4s exist for instagram, tiktok, and youtube.

    Without issues (a verified issues.json) the sheet shows the raw scan, marked NEEDS REVIEW: never a PASS or FAIL."""
    req_apps = ("instagram", "tiktok", "youtube")
    all_vs = list(c["variants"])
    # Prefer "main", else first variant present across all 3 platforms
    order = (["main"] if "main" in all_vs else []) + [v for v in all_vs if v != "main"]
    chosen = None
    paths = {}
    for v in order:
        cand = {}
        ok = True
        for app in req_apps:
            if app not in c["variants"][v].get("apps", c["apps"]):
                ok = False
                break
            folder, stem = target(c, app, v)
            mp4 = os.path.join(folder, stem + ".mp4")
            if not os.path.isfile(mp4):
                ok = False
                break
            cand[app] = mp4
        if ok:
            chosen = v
            paths = cand
            break

    if not chosen:
        if strict:
            print("review skipped: need exported instagram, tiktok, and youtube MP4s for a shared variant", flush=True)
        return

    script = _find_review_script()
    if not script:
        msg = "review skipped: review_png.py not found alongside export.py or in ~/.claude/skills/app-safe-export/scripts/"
        if strict:
            raise FileNotFoundError(msg)
        print(msg, flush=True)
        return

    out_png = os.path.join(c["_root"], c["out"], "review.png")
    cmd = [
        sys.executable, script,
        "--mode", "export",
        "--instagram", paths["instagram"],
        "--tiktok", paths["tiktok"],
        "--youtube", paths["youtube"],
        "--out", out_png,
        "--title", c["name"],
    ] + (["--issues", os.path.abspath(issues)] if issues else [])
    try:
        subprocess.run(cmd, check=True)
    except Exception as exc:
        if strict:
            raise
        print(f"review.png generation skipped ({exc})", flush=True)
        return
    if not issues:
        print("review.png shows the raw scan, NEEDS REVIEW (not verified): open every hit, write a verified issues.json, "
              "then rebuild it with --review --issues FILE", flush=True)


STRIP = ["-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact"]


async def export(pw, c, app, v):
    folder, stem = target(c, app, v)
    os.makedirs(folder, exist_ok=True)
    await render(pw, c, app, v, os.path.join(folder, stem + ".mp4"))


async def render(pw, c, app, v, out):
    """Capture every frame of the page for app (None: as is, no ?app=) and variant v into the .mp4 at out."""
    label = app or "as-is"
    tmp = out + ".part.mp4"
    audio = c["variants"][v].get("audio")
    audio = os.path.join(c["_root"], audio) if audio else None
    b, pg = await open_page(pw, c, app, v)
    fps = c["fps"]
    n = await pg.evaluate("fps => typeof NFRAMES === 'number' ? NFRAMES : Math.round(DUR * fps)", fps)   # the page's own NFRAMES when it sets one
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(fps), "-c:v", "png", "-i", "-"] + (["-i", audio] if audio else []) + ["-map", "0:v"] + (["-map", "1:a"] if audio else [])
    cmd += [
        "-c:v", "libx264", "-preset", "slow", "-crf", str(c["crf"]), "-profile:v", "high", "-pix_fmt", "yuv420p",
        "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709",
        "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
    ]
    if audio:
        cmd += ["-af", f"volume={c['audio_gain_db']}dB", "-c:a", "aac", "-b:a", "256k", "-ar", "48000"]
    if opt(c, v, "strip_metadata"):
        cmd += STRIP
    cmd += ["-t", f"{n / fps:.6f}", "-movflags", "+faststart", tmp]   # -t, never -shortest: -shortest can drop final frames
    ff = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    t0 = time.time()
    for i in range(n):
        await draw(pg, c, i / fps)
        ff.stdin.write(await png(pg, c))
        if i and i % 300 == 0:
            print(f"{label} {v}: frame {i} of {n}, {time.time() - t0:.0f} s", flush=True)
    ff.stdin.close()
    code = await asyncio.get_event_loop().run_in_executor(None, ff.wait)
    assert code == 0, f"ffmpeg failed on {label} {v}"
    os.replace(tmp, out)
    print(f"{label} {v}: done, {n} frames, {time.time() - t0:.0f} s -> {out}", flush=True)
    await close(b)


async def main():
    ap = argparse.ArgumentParser(add_help=True, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--port", type=int, help="serve on this port instead of the config's")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--boxes")
    ap.add_argument("--stills")
    ap.add_argument("--at", nargs="*", type=float, default=[])
    ap.add_argument("--safe", action="store_true")
    ap.add_argument("--diff", nargs=2)
    ap.add_argument("--ignore", nargs="*", default=[])
    ap.add_argument("names", nargs="*")
    ap.add_argument("--post", action="store_true", help="no render: copy configured post files beside exported videos")
    ap.add_argument("--captions", action="store_true", help="no render: list each app folder's caption file and which are missing")
    ap.add_argument("--review", action="store_true", help="no render: generate <out>/review.png from existing platform exports")
    ap.add_argument("--no-review", action="store_true", help="skip auto-generating <out>/review.png after export")
    ap.add_argument("--issues", help="with --review: build review.png from this verified issues.json (without it the sheet is a raw scan, marked NEEDS REVIEW)")
    ap.add_argument("--render-as-is", metavar="OUT.mp4", help="no per-app export: render the page as it is (no ?app=) to this one .mp4, for audit.py")
    ap.add_argument("--eyes-every", type=float, default=0.5, help="with --check: seconds between the frames Apple Vision reads for the speaker's eyes (0: skip)")
    ap.add_argument("--job", nargs=2, help=argparse.SUPPRESS)
    a = ap.parse_args()
    assert not (a.render_as_is and (a.check or a.boxes or a.stills or a.post or a.review or a.diff)), \
        "--render-as-is makes one video; run --check, --boxes, --stills, --post, --review and --diff on their own"

    if a.diff:
        diff(a.diff[0], a.diff[1], set(a.ignore))
        return

    c = load_config(a.config)
    if a.port:
        c["port"] = a.port
    known_apps = c["apps"] + ["all"]
    variants = list(c["variants"])
    bad = [x for x in a.names if x not in known_apps and x not in variants]
    assert not bad, f"unknown: {bad}. Apps: {known_apps}. Variants: {variants}."
    apps = [x for x in a.names if x in known_apps] or c["apps"]
    vs = [x for x in a.names if x in variants] or variants
    assert any(for_app(c, x, vs) for x in apps), f'none of {vs} is made for {apps}: see each variant\'s "apps"'

    assert not a.issues or a.review, "--issues goes with --review"
    if a.review:
        try_generate_review(c, strict=True, issues=a.issues)
        return

    if a.captions:
        caption_report(c, apps, vs)
        return

    if a.post:
        if not has_post_config(c):
            print("no 'post' block in config; nothing to write", flush=True)
            caption_report(c, apps, vs)
            return
        have = [x for x in apps if x != "all" and any(os.path.isfile(os.path.join(*target(c, x, v)) + ".mp4") for v in for_app(c, x, vs))]
        for x in apps:
            if x not in have and x != "all":
                print(f"{x}: no exported video yet, skipped", flush=True)
        check_post(c, have, vs)
        write_post(c, have, vs)
        caption_report(c, have, vs)
        return

    from playwright.async_api import async_playwright

    if a.render_as_is:
        assert not [x for x in a.names if x in known_apps], "--render-as-is renders the page with no ?app=; name a variant, not an app"
        v = vs[0] if len(vs) == 1 else ("main" if "main" in vs else vs[0])
        if len(vs) > 1:
            print(f"--render-as-is: rendering variant {v!r} (name one of {vs} to pick another)", flush=True)
        out = os.path.abspath(a.render_as_is)
        assert out.lower().endswith(".mp4"), "--render-as-is writes an MP4: give an output path ending in .mp4"
        os.makedirs(os.path.dirname(out), exist_ok=True)
        srv = serve(c)
        try:
            async with async_playwright() as pw:
                await render(pw, c, None, v, out)
        finally:
            if srv:
                srv.terminate()
        print(f"next: python3 {os.path.join(HERE, 'audit.py')} {out} --out <name>-safe-review --every 0.5 --save-stills", flush=True)
        return

    exporting = not (a.check or a.boxes or a.stills)
    if a.job:
        async with async_playwright() as pw:
            await export(pw, c, a.job[0], a.job[1])
        os._exit(0)

    srv = serve(c)
    try:
        if exporting:
            posting = [x for x in apps if x != "all"]   # "all" is one audit file of the tightest layout, never posted
            check_post(c, posting, vs)
            cfg = os.path.abspath(a.config or os.path.join(HERE, "app-export.json"))
            failed = []
            for app in apps:
                procs = [(v, await asyncio.create_subprocess_exec(sys.executable, os.path.abspath(__file__), "--config", cfg, "--port", str(c["port"]), "--job", app, v)) for v in for_app(c, app, vs)]
                for v, p in procs:
                    if await p.wait() != 0:
                        failed.append(f"{app} {v}")
            assert not failed, f"these exports failed: {failed}"
            for v in (for_app(c, "all", vs) if "all" in apps else []):
                mp4 = os.path.join(*target(c, "all", v)) + ".mp4"
                print(f"all {v}: one file of the tightest layout for audit.py (Mode A), not a build to post: "
                      f"python3 {os.path.join(HERE, 'audit.py')} {mp4} --out <name>-safe-review --every 0.5 --save-stills", flush=True)
            if not posting:
                return
            write_post(c, posting, vs)
            caption_report(c, posting, vs)
            if not a.no_review:
                try_generate_review(c, strict=False)
            return
        async with async_playwright() as pw:
            for app in apps:
                job = (
                    (lambda v: check(pw, c, app, v, a.eyes_every)) if a.check
                    else (lambda v: boxes(pw, c, app, v, a.boxes)) if a.boxes
                    else (lambda v: stills(pw, c, app, v, a.stills, a.safe, a.at))
                )
                await asyncio.gather(*[job(v) for v in for_app(c, app, vs)])
    finally:
        if srv:
            srv.terminate()


if __name__ == "__main__":
    asyncio.run(main())
