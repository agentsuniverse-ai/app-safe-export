---
name: app-safe-export
description: Audit and export 9:16 vertical videos so Instagram Reels, TikTok, and YouTube Shorts UI overlays never cover captions, hooks, faces, or graphics. Use when checking or auditing a rendered vertical video (.mp4/.mov/.webm) for safe zones, covered captions, cut-off text, or platform UI overlap; when fixing and exporting per-platform builds into instagram/, tiktok/, and youtube/ folders; when burning safe-zone-aware .srt/.ass subtitles onto clean footage; or when generating a side-by-side 3-platform visual review PNG.
---

# App-Safe 9:16 Export & Audit

Instagram Reels, TikTok, and YouTube Shorts each draw different UI overlays over a 9:16 video: a top bar, a bottom handle/caption block, and a right-edge button column forming a lower-right **L-zone**. A single one-size-fits-all layout wastes usable space, while an unadjusted layout gets captions, hooks, or graphics covered by app buttons.

Read `references/safe-areas.md` before quoting any pixel figures. All working coordinates live in `scripts/profiles.json` on a `1080 × 1920` canvas.

**Requirements:** Python 3.9+ with `Pillow` and `numpy`, and `ffmpeg` + `ffprobe` on the PATH. Mode B1 (canvas pages) also needs `playwright` and Google Chrome installed. If one is missing, tell the user what to install (`pip install -r requirements.txt`) before running anything. OpenCV (`opencv-python-headless`) is optional: with it, `audit.py` also looks for faces under the apps' UI; without it, it says faces were not checked. On macOS with `swiftc` (Xcode command line tools), `audit.py` and `export.py --check` also check the speaker's eyes with Apple Vision (`scripts/vision.py`, compiled once into `~/Library/Caches/app-safe-export`); elsewhere they say the eyes were not checked.

**No script gives a verdict.** `audit.py` and a `review.png` built without `--issues` show raw hits marked **NEEDS REVIEW**; `export.py --check` ends with what it could **NOT CHECK**. PASS, WARN and FAIL come only from an `issues.json` you write after looking at every hit and still.

## Honest Uncertainty & Paid Ads Check (Always Apply)

- **Conservative estimates, not live app previews:** Organic normal-post UI sizes vary across phones, OS font settings, caption lengths, and app updates. Always state in your report that profiles are conservative working estimates (set December 2026) and were not previewed inside native mobile apps (only Instagram's button column and side margins were calibrated, from one 19.5:9 phone screenshot; TikTok and YouTube Shorts use the same side margins by extrapolation), and offer phone-screenshot calibration (`references/safe-areas.md`).
- **Paid ads stop-check:** If the video will run as a **paid ad** with a CTA button (e.g., *Learn More* / *Shop Now*), stop and warn the user: normal-post profiles do not clear ad buttons (~35% / `672 px` bottom band, starting at `y = 1248`). Run an ads-specific layout pass instead of reusing normal-post exports.

---

## Mode Routing

Choose the mode that matches what the user provided:

| Input | Mode | Deliverable |
|---|---|---|
| Rendered video only (`.mp4`, `.mov`, `.webm`) | **Mode A — Audit** | `<name>-safe-review/review.png` (all 3 platforms side by side) + `review-report.md` |
| Editable source (HTML5 canvas, Remotion/React/Python code, or clean footage + `.srt`/`.ass`) | **Mode B — Fix & Export** | `<name>-safe-export/{instagram,tiktok,youtube}/`, each with its video and a post caption `.txt`, + ONE final `review.png` + `review-report.md` |

---

## Mode A — Rendered Video Audit (No Source Available)

When you only have a rendered video, audit it thoroughly across Instagram Reels, TikTok, and YouTube Shorts without pretending baked-in pixels can be moved.

### 1. Run automated scan & extract inspection frames
```bash
python3 <skill>/scripts/audit.py path/to/video.mp4 \
  --out <name>-safe-review --every 0.5 --save-stills [--camera]
```
Pass `--camera` when the video is camera footage (a talking head), or `--camera-region X0,Y0,X1,Y1` when only part of the frame is. Sharp footage has edges as crisp as text, so there a detection is a raw hit only on overlay evidence: letter strokes (edges paired with an opposite edge a stroke-width away) or a flat drawn fill (a card, a badge). The rest (skin, arms, the room) goes to `camera_hits` in `audit.json`, listed, not judged; open them if the video has plain-shaped graphics with no text.
This probes resolution, 9:16 aspect ratio, frame count, and audio loudness (`LUFS` / `dBFS`), detects crisp text/graphic intrusions into each platform's danger bands, and writes `audit.json` plus unobstructed `inspect-frames.png`. Every hit is raw (status `NEEDS REVIEW`, never FAIL) and has a `kind`: `graphic` (crisp or two-tone edges: text, cards, box strokes), `soft` (soft edges: the camera picture, such as a hand, a microphone or the room, **or soft/upscaled text**) or `face` (OpenCV found a face under the apps' UI; it misses drawn or turned faces and can be wrong). The kind only orders the list: open every hit, whatever its kind.
Two placement checks add raw hits too: `hook_placement`, the opening headline (the largest text block above the caption zone in the first `--hook-seconds`, default 3) outside an app's `zones.hook`; and `eyeline`, text or a drawn overlay over the speaker's eyes as Apple Vision's face landmarks outline them (not a padded face box: a label beside the face or on the forehead does not count). An overlay that hides the face from Vision is checked against the eyes from the nearest frame where Vision saw them. Each platform's `hook` says what was checked; `hook NOT CHECKED` and `Eyes not checked` lines are yours to check by eye.

### 2. Visually inspect every zone
Open `inspect-frames.png` (and additional timestamps if needed) with your vision tool and verify what automated scanning alone cannot judge:
- **Danger Perimeter:** Top bar (`y < top`), Bottom UI (`y > bottom`), Side bleed (`x < 75` or `x > 1005`).
- **Right + Bottom UI L-Zone:** Anything below `y = 880` crossing `x > col` (IG `905`, TT `930`, YT `960`).
- **Text Hook Zone:** Does the opening title sit cleanly inside `zones.hook` without hitting the top bar or covering the speaker's forehead/eyes? (`audit.py`'s `hook` line names the block it measured: confirm it is the headline.)
- **Eyeline Guide:** On talking-head clips, are eyes aligned near `y = 700` (`620–780`) and free of text/graphics?
- **Caption Sweet Spot & Anti-Zones:** Do captions sit inside `zones.captions` — clear of the bottom bar, below the speaker's face, and narrower than `col`?
- **Image / Graphic Zones:** Are charts, screenshots, badges, and callouts readable and inside `imageTop` / `imageMid`?

### 3. Write verified `issues.json` and `review-report.md`
Merge automated hits with your visual findings into `<name>-safe-review/issues.json` (schema below), with `"reviewer": "agent"`, dropping false positives only after opening each hit's frame (a `soft` hit can still be soft or upscaled text) and adding semantic issues (misplaced hooks, eyeline obstructions, tiny unreadable labels, wrong aspect ratio). Write `<name>-safe-review/review-report.md` listing every problem with timestamps, affected platforms, and exact pixel fixes.

### 4. Generate ONE final `review.png` and inspect it
```bash
python3 <skill>/scripts/review_png.py --mode audit \
  --video path/to/video.mp4 \
  --issues <name>-safe-review/issues.json \
  --out <name>-safe-review/review.png \
  --title "<video name>"
```
Open `review.png` with your vision tool to verify that callout boxes, timestamps, and findings text are clean and legible.

### 5. Report clearly
- State every violation per platform with timestamps and fixes, and link `review.png` + `review-report.md`.
- Explicitly note that **baked-in text, captions, and overlays cannot be repositioned without the source**; tell the user what to provide to switch to Mode B (source project, clean video + `.srt`/`.ass` subtitles, or editable canvas/Remotion/Python files).

---

## Mode B — Editable / Unrendered Source (Fix, Export & Verify)

Pick the pipeline that matches the source:
- **B1 — HTML5 Canvas / Web page:** Follow `references/page-contract.md` (`scripts/safe_area.js` + `scripts/export.py`).
- **B2 — Remotion / Motion Canvas / React / Python video code:** Read `scripts/profiles.json` directly, parameterize layout per platform (`instagram`, `tiktok`, `youtube`), and render all 3 builds.
- **B3 — Clean Footage + `.srt`/`.ass` Subtitles (+ optional `--hook-text`):** Render all 3 builds directly with `scripts/render_subtitled.py`:
  ```bash
  python3 <skill>/scripts/render_subtitled.py \
    --video clean.mp4 --subtitles subs.srt \
    --hook-text "Optional hook line" \
    --out-dir ./<name>-safe-export --name <name>
  ```

### Standard Mode B Workflow

1. **Audit before editing:** Inspect the current layout (`audit.py` on an existing render, or `export.py --check` + `--stills --safe` on a canvas page) so you know every element crossing a danger band. To show the user the current layout as one video, render the canvas page as it is and audit that file:
   ```bash
   python3 <skill>/scripts/export.py --config app-export.json --render-as-is <tmp>/before.mp4
   python3 <skill>/scripts/audit.py <tmp>/before.mp4 --out <name>-safe-review --every 0.5 --save-stills
   ```
   `export.py --config app-export.json all [variant]` renders the tightest `all` layout to one file, `<out>/all/<name>-all.mp4`, for the same Mode A audit of an editable page; it is never posted and gets no caption.
2. **Create a backup / restore point:** Back up source files and any pre-existing exports before modifying them.
3. **Adapt layout per platform using `scripts/profiles.json`:**
   - Start from `all` (tightest edges), then let each platform reclaim its available space.
   - Anchor hooks inside `zones.hook`, captions inside `zones.captions`, and eyeline near `y = 700`.
   - Re-anchor, wrap, or narrow cards instead of uniformly shrinking scenes; keep edit timing and audio untouched.
   - For B1 canvas pages, register the hook, captions and every face with a role (`mark(..., { role: "hook" | "caption" | "face" })`, `references/page-contract.md` §4) so `--check` checks where they sit, not only the bands. Verify `--boxes` diff on `all`, run `export.py --check` on every frame/app/variant, read its `NOT CHECKED` lines (for example `0 faces registered`, or the speaker's eyes when Apple Vision is not available) and its `over the speaker's eyes (Apple Vision outline)` lines (any registered box over an eye Vision finds in frames sampled every `--eyes-every` seconds, default 0.5) and its `off-centre, look at it` lines (frames whose registered content has its centre more than `balance.tolerance_px` from x 540; that can be on purpose), and visually check `--stills --safe` for what it lists there and for element-on-element overlaps before exporting.
4. **Render all 3 platforms into ONE clean output directory:**
   ```text
   <name>-safe-export/
   ├── review.png           # Single final review PNG showing Instagram, TikTok, YouTube side by side
   ├── review-report.md     # Full audit, layout changes, and measured file specs
   ├── instagram/
   │   ├── <name>-instagram.mp4
   │   └── <name>-instagram-caption.txt   # post caption, ready to paste (see "Post captions")
   ├── tiktok/
   │   ├── <name>-tiktok.mp4
   │   └── <name>-tiktok-caption.txt
   └── youtube/
       ├── <name>-youtube.mp4
       └── <name>-youtube-caption.txt     # first line: the Shorts title
   ```
   Then make sure each app folder has its caption: see **Post captions** below. `export.py` lists each one after an export (`--captions` lists them again); `render_subtitled.py` and B2 pipelines get the same files.
5. **Verify the ACTUAL rendered MP4 files (never trust page checks alone):**
   ```bash
   python3 <skill>/scripts/verify_exports.py <name>-safe-export --json
   python3 <skill>/scripts/audit.py <name>-safe-export/instagram/<name>-instagram.mp4 --apps instagram --out <tmp>
   python3 <skill>/scripts/audit.py <name>-safe-export/tiktok/<name>-tiktok.mp4 --apps tiktok --out <tmp>
   python3 <skill>/scripts/audit.py <name>-safe-export/youtube/<name>-youtube.mp4 --apps youtube --out <tmp>
   ```
   If `verify_exports.py` ends with `IDENTICAL BUILDS`, no app shifted the layout: the three files show the same frames. Say so at the top of `review-report.md` (one layout already clears every app, or the page ignores `?app=`), so nobody reads three folders as three layouts. Confirm identical frame counts (`round(DUR * fps)`) across all 3 platforms and measured loudness/true peak, and that `verify_exports.py --config app-export.json` shows a caption for every file (no `caption MISSING` or `caption CLASH`, and each `caption CHECK` handled; an app whose `post.caption` is `null` shows `none on purpose` and gets no draft). Open every hit (`graphic`, `face` and `soft` alike; open a `soft` hit at each time in its span); write the real ones into `<tmp>/verified-issues.json`. If any real issue remains, fix and re-render before finishing.
6. **Generate ONE final `review.png` and inspect it visually:**
   ```bash
   python3 <skill>/scripts/review_png.py --mode export \
     --instagram <name>-safe-export/instagram/<name>-instagram.mp4 \
     --tiktok <name>-safe-export/tiktok/<name>-tiktok.mp4 \
     --youtube <name>-safe-export/youtube/<name>-youtube.mp4 \
     --issues <tmp>/verified-issues.json \
     --out <name>-safe-export/review.png \
     --title "<name>"
   ```
   Open `<name>-safe-export/review.png` with your vision tool to confirm every platform column is clean and accurate, write `review-report.md` (with a **Captions** section listing each caption file and whether it was supplied or is a **DRAFT** to edit before posting), remove scratch files, and report measured specs + the uncertainty disclaimer. The sheet `export.py` builds by itself after an export is the raw scan (`NEEDS REVIEW`); rebuild it from the verified list (the command above, or `export.py --review --issues <tmp>/verified-issues.json`).

### Post captions (every Mode B export, B1, B2 and B3)

Every export ends with one caption file per app folder, the exact text to paste when posting: `<stem>-caption.txt` beside the video, so `<name>-instagram-caption.txt` in `instagram/` (with variant subfolders, one shared `<name>-<app>-caption.txt` in the app folder, or one per variant).
- **Supplied:** if the project gives a caption (B1: `post.caption` in `app-export.json`, a path or a map by app), `export.py` copies it there. Use it as is; never overwrite or rewrite a supplied caption. `caption: null` for an app means none on purpose: leave it out.
- **Otherwise draft one per app** and write it to that path:
  - **Source:** only the video's own spoken words (the script, voiceover text, `.srt`/`.ass`, or the page's caption data) and its on-screen text (hook, titles, labels). Claim nothing the video does not say. If there is no text source, ask the user for the key line instead of guessing.
  - **Instagram:** the hook as the first line, short enough to show before "more" (about 125 characters), one or two short lines after it, then 3 to 5 relevant hashtags.
  - **TikTok:** one or two short lines, then 3 to 5 relevant hashtags.
  - **YouTube Shorts:** line 1 is the title (at most 100 characters), a blank line, then a one to three sentence description; a few hashtags at the end are optional.
  - Plain UTF-8 text only: no labels, no quotes, no "draft" marker inside the file (it would be pasted). If the user has shared earlier captions, match their voice.
- **Where a draft goes:** with no `post.caption` in `app-export.json` (and in B2/B3), write it straight to the app folder's caption path; re-exports leave it alone. When `post.caption` is a map by app, `export.py` needs an entry for every exported app: write the draft into the project (for example beside the supplied one) and add its path to the map, so it is copied like the others.
- **Mark drafts** in `review-report.md` and in your reply as drafts for the user to edit before posting.
- **Check** with `verify_exports.py`, which warns past the working limits in `scripts/profiles.json` (`captions`): about 2,200 characters and 5 hashtags on Instagram and TikTok, a 100-character title and 5,000-character description on YouTube, and 15 hashtags there (YouTube's help says it ignores every hashtag past 60; 15 is a conservative working limit, not the rule). These are conservative working numbers set December 2026, not guarantees; the apps change them, so re-check before relying on them.

---

## `issues.json` Schema (for `review_png.py`)

```json
{
  "title": "Video Title",
  "reviewer": "agent",
  "hero_time": 4.5,
  "strip_times": [1.0, 6.0, 13.5],
  "platforms": {
    "instagram": {
      "status": "FAIL",
      "hero_time": 4.5,
      "strip_times": [1.0, 4.5, 13.5],
      "issues": [
        {
          "id": 1,
          "severity": "fail",
          "zone": "bottom_danger",
          "t_start": 3.5,
          "t_end": 7.0,
          "t_peak": 4.5,
          "bbox": [180, 1470, 900, 1590],
          "message": "Captions extend to y=1590, covered by Instagram's bottom UI (y=1500).",
          "fix": "Move captions into Instagram's caption sweet spot (y=1180-1460)."
        }
      ],
      "notes": ["Optional bullet notes shown in the platform card."]
    },
    "tiktok": { "status": "PASS", "issues": [], "notes": [] },
    "youtube": { "status": "PASS", "issues": [], "notes": [] }
  }
}
```
Valid `zone` values: `top_danger`, `bottom_danger`, `right_ui_l_zone`, `side_bleed`, `caption_placement`, `hook_placement`, `eyeline`, `image_placement`, `aspect_ratio`, `parity`. `bbox` is `[x0, y0, x1, y1]` on `1080 × 1920` (or `null` for whole-frame issues like `aspect_ratio`). Only a file with `"reviewer": "agent"` (or `"verified": true`), and no platform `status` left at `NEEDS REVIEW` or `NO RAW HITS`, is drawn as a verdict (PASS / WARN / FAIL); anything else, audit.py's `audit.json` or its platforms copied into a new file included, is drawn as raw hits (NEEDS REVIEW).

---

## Common Pitfalls to Avoid

- **Exporting one `all` layout for every platform:** Instagram has the tallest top band (`290 px`) while TikTok has the tallest bottom band (`480 px`). Exporting per platform lets TikTok and YouTube reclaim significant vertical space instead of cramming every build into the tightest overlap.
- **Trusting automated checks without visual inspection:** `--check` sees only registered boxes (a face nobody registered is checked only for boxes over its eyes, and only where Apple Vision runs), and the raw scan cannot tell a caption from a hand for certain. Box checks cannot spot two elements colliding (except over a registered face), captions over a speaker's mouth, or tiny unreadable text. Read the `NOT CHECKED` lines, and always inspect stills and `review.png`.
- **Using `-shortest` when muxing audio:** `-shortest` can silently drop final video frames. Always pass exact `-t` duration (as `export.py` does) and verify identical frame counts across platforms.
- **Quoting unmeasured loudness or peak values:** Always measure final MP4s with `verify_exports.py`.
- **Silently falling back on a misspelled platform name:** Unknown `?app=` values must throw an error so duplicate builds never slip into platform folders.
- **Overloading headless browser concurrency:** On canvas exports, run at most three parallel browser processes per machine and isolate each export in its own process so teardown stalls cannot block other builds.
