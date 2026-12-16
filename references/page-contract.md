# Page Contract, Config Schema, and Per-Platform Layout Rules

Contents: 1. Canvas/Web Page Contract · 2. `app-export.json` · 3. Layout Rules · 4. Readable Registration, Roles & Limits · 5. Non-Canvas Pipelines

## 1. Canvas / Web Page Contract

`scripts/export.py` drives an HTML5 page that renders a 1080 × 1920 video on a single `<canvas>` from a deterministic time clock. Expose these globals on the page:

| Global | Purpose |
|---|---|
| `frame(t)` | Renders the exact frame at second `t`. Must be stateless (depend only on `t` and settled `<video>` frames). |
| `DUR` | Total video duration in seconds. |
| `APP` | Active platform profile (`"all"`, `"instagram"`, `"tiktok"`, or `"youtube"`), parsed from `?app=`. Unknown values must throw an error instead of silently falling back. |
| `SAFE` | Active profile bounds (`top`, `bottom`, `col`, `left`, `right`, `colTop`, `colEdge`). |
| `ZONES` | Active placement zones (`safe`, `hook`, `eyeline`, `eyelineBand`, `captions`, `imageTop`, `imageMid`). |
| `window.SAFE_HITS` | Populated with `?safe`: list of registered element boxes crossing any danger band on the current frame. |
| `window.SAFE_BOXES` | Populated with `?safe`: list of `[label, x0, y0, x1, y1]` for every registered element on the current frame. |
| `window.SAFE_ITEMS` | Populated with `?safe`: every registered element as `{label, role, box, eyes, edge}`, read by `export.py --check` for its zone and face checks. |
| `VD` *(optional)* | Map of `<video>` elements so `export.py` waits for exact seeks before capturing each frame. |
| `loop` *(optional)* | Page animation loop; `export.py` replaces it with a no-op during frame-by-frame capture. |

Drop `scripts/safe_area.js` near the top of your page script to get `PROFILES`, `PROFILE_ZONES`, `APP`, `SAFE`, `ZONES`, `SAFE_VIEW`, `ZONES_VIEW`, `CAP_Y`, `dT`, `dC`, `mark`, `markText`, and `safeView`. A page holding an older copy keeps working; copy the current one to get roles. Call `mark(...)` in your drawing helpers and call `safeView(ctx)` at the end of `frame(t)`. Open the page with `?app=tiktok&safe&zones` to inspect danger bands and placement guides live.

**Exact video seeks:** For live playback, `<video>` elements usually play freely. During export, override the page's seek helper in `hooks.setup` so every video pauses and seeks to exact timestamp `ts` — preventing repeated/skipped frames and audio-lip drift.

## 2. `app-export.json`

Place `app-export.json` alongside `export.py`. Paths resolve relative to `root`, and `root` resolves relative to the config file.

```json
{
  "name": "product-demo",
  "root": "..",
  "page": "src/index.html",
  "out": "exports",
  "port": 8810,
  "fps": 30,
  "canvas": "#c",
  "audio_gain_db": 0,
  "crf": 17,
  "apps": ["instagram", "tiktok", "youtube"],
  "variants": {
    "main": { "query": "", "audio": "audio/mix.wav" }
  }
}
```

- `variants`: One or more named versions (e.g. `main`, or multiple hook variants `a`, `b`, `c`). Omit `audio` for silent renders.
- `audio_gain_db`: Adjust only after measuring true peak with `verify_exports.py` (target under `-1.0 dBFS`).
- Output paths: `<out>/<app>/<variant>/<name>-<app>-<variant>.mp4` (single `main` variant drops the variant folder and suffix).
- `apps` *(optional, per variant)*: Restrict a variant to specific platforms (e.g., `["instagram"]` for Reels-only experiments).
- `flat` *(optional, top-level or per variant)*: Write videos straight into `<out>/<app>/` without variant subfolders (`main` drops suffix).
- `strip_metadata` *(optional, top-level or per variant)*: Drops muxer metadata, chapters, and version strings in the same FFmpeg pass.
- `port` *(optional, default `8810`)*: `export.py` serves `root` itself on this port. If another server already holds it, a free port is used instead and printed, so another server's page is never captured. `--port N` overrides it for one run.
- `use_existing_server` *(optional)*: Set `true` to export from a server you already run on `port` (for example a dev server that compiles the page) instead of serving `root`. Fails if nothing listens there.
- `hooks` *(optional)*: Custom JS strings (`ready`, `setup`, `settled`) when the defaults in `export.py` do not match the page.
- **`all` render:** `export.py --config app-export.json all [variant]` writes the tightest layout to one file, `<out>/all/<name>-all.mp4`, for `audit.py` (Mode A on an editable page). It is never posted: no caption, no review sheet.
- **As-is render:** `export.py --config app-export.json --render-as-is OUT.mp4 [variant]` writes one video of the page with no `?app=` (what a browser shows) and the variant's audio, for `audit.py`, so the current layout can be audited before anything changes.
- `post` *(optional)*: Sidecar caption (`caption`) and DM text (`dm`, plain `.txt` or `.json` with `dmText`) copied beside rendered videos as `<stem>-caption.txt` and `<stem>-bundle-dm.txt`. Each field accepts a path, an app map, or `null` to omit. Variant overrides go under `variants.<v>.post`. Without a `caption`, the agent drafts `<out>/<app>/<name>-<app>-caption.txt` per app (SKILL.md, "Post captions"); `null` means none on purpose. After an export, and with `--captions`, `export.py` lists each app's caption file and which are missing.

## 3. Per-Platform Layout Rules

1. **Start from `all`.** Build a clean baseline against `all` (tightest on every edge), then let each platform profile reclaim its available space.
2. **Anchor to `SAFE` and `ZONES`.**
   - Top-anchored headers and hooks use `ZONES.hook` or add `dT = SAFE.top - 290` (negative on TikTok/YouTube, reclaiming top room).
   - Captions stay inside `ZONES.captions` (or baseline `CAP_Y = SAFE.bottom - 60`, shifting via `dC`).
   - Mirror the right column inset on the left (`1080 - SAFE.col`) so centered text stays visually centered while clearing the UI buttons.
   - Keep talking-head eyes near `ZONES.eyeline` (`y = 700`, band `620–780`).
3. **Re-anchor, do not uniformly shrink.** Scaling an entire scene down makes fine labels unreadable. Reposition titles, adjust chart/card heights, or narrow card widths instead.
4. **Spend reclaimed room deliberately.** Give reclaimed height back to bar charts, dense grids, card padding, or split-screen framing on TikTok (shorter top bar) and YouTube Shorts (lower bottom bar).
5. **Preserve timing and audio.** Never alter cut points, scene pacing, or soundtrack timing during a safe-area pass.
6. **Verify zero baseline drift.** Dump `--boxes` on `all` before and after refactoring and run `export.py --diff before after` to prove the default layout did not shift unexpectedly.

## 4. What to Register (`mark`), Roles & Check Limits

Register every element a viewer must read or recognize: headlines, captions, numbers, icons, logos, tags, cards, chart bars/labels, focal graphics, and every face (a speaker, an avatar, a mascot). Do not register backgrounds, subtle vignettes, or decorative glows. Pass `{ edge: true }` (or a plain `true`, as before) for a card whose blank outer padding may enter up to `SAFE.colEdge` while its inner text stops before `SAFE.col`.

Give an element a role and `--check` also checks where it sits, against the active profile's `ZONES` (`scripts/profiles.json`):

| Call | `--check` reports |
|---|---|
| `mark(ctx, x0, y0, x1, y1, "Opening title", { role: "hook" })` (or `"title"`) | the box reaching outside `zones.hook` |
| `markText(ctx, s, x, y, size, "center", { role: "caption" })` | the box reaching outside `zones.captions` |
| `mark(ctx, x0, y0, x1, y1, "host", { role: "face", eyes: [ey0, ey1] })` | the face under a band; any other registered box over the face; any box over its eye area (`eyes`: `[y0, y1]` across the face, or `[x0, y0, x1, y1]`) |
| no role, or `{ role: "graphic" }` | the band check only, as before |
| every registered box, any role | `balance`: frames where the union of the boxes has its centre more than `balance.tolerance_px` (`scripts/profiles.json`) from x 540, one span per side, with its typical (median) frame and its worst frame (time, x span, centre, offset) and the typical frame's left gap (`x0`) and gap to `SAFE.col` (from boxes reaching below `colTop` only); `nothing registered` when no frame has a box; raw, since a layout can be off-centre on purpose |

With Apple Vision available (macOS, `swiftc`), `--check` also renders clean frames every `--eyes-every` seconds (default 0.5; `0` skips it), finds each speaker's eyes with Vision's face landmarks, and lists every registered box (other than a face) over an eye outline, whether or not the face is registered. A frame where an overlay hides the face uses the eyes from the nearest frame where Vision saw them (within 3 s). Without Vision it prints `NOT CHECKED: the speaker's eyes by Apple Vision: <why>`.

An unknown role, or `eyes` that is not 2 or 4 numbers, throws, like an unknown `?app=`. Band lines print as before; role findings follow under `roles`, then a `registered:` count per role, then the `balance` lines.

**Check limits:** `export.py --check` only inspects registered boxes. It ends with `NOT CHECKED` lines: any role with nothing registered (`0 faces registered: faces not checked`), a page whose `safe_area.js` predates roles, and what no box check sees (unregistered elements, boxes over each other except over a face, readability). Treat those as open until you have looked at the stills (`--stills --safe`) and the final `review.png`. Transient off-screen slide-ins during motion are expected; list them explicitly in the report.

## 5. Adapting Non-Canvas Pipelines (Remotion / React / Python / FFmpeg)

Read `scripts/profiles.json` directly as your single source of truth:
- **Remotion / Motion Canvas / React:** Pass `platform: "instagram" | "tiktok" | "youtube"` as an input prop, load `profiles.json`, bind hook/caption/safe coordinates to `profiles[platform].zones`, and render each platform into `<out>/<platform>/<name>-<platform>.mp4`.
- **Python / MoviePy / Pillow / FFmpeg scripts:** Import `scripts/profiles.json`, parameterize overlay positions per platform, render all 3 into `<out>/{instagram,tiktok,youtube}/`, then verify with `verify_exports.py`, `audit.py`, and `review_png.py --mode export`.
