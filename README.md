# app-safe-export

A Claude Code skill that keeps your vertical videos clear of app buttons.

Instagram Reels, TikTok and YouTube Shorts each draw their own buttons and text over a 9:16 video: a top bar, a caption and handle block along the bottom, and a column of buttons down the right. The skill checks where your captions, hook and graphics land under each app's buttons. If you give it the source, it lays the video out once per app and exports three versions.

## What it does

| You give it | It gives you |
|---|---|
| A finished video (`.mp4`, `.mov`, `.webm`) | **An audit.** `review.png` (all three apps side by side) and `review-report.md`, with every covered element, its timestamps, the apps it affects and the pixel fix. Text burned into a finished video can't be moved, so this mode only reports. |
| Clean footage plus a `.srt` or `.ass` subtitle file | **Three exports.** Captions (and an optional hook line) burned in at each app's safe spot, written to `instagram/`, `tiktok/` and `youtube/`, each with a post caption file. |
| An HTML canvas page, or Remotion / React / Python video code | **Three exports.** The layout adapts to each app's profile, is rendered per app and is checked on the actual MP4s. Each app folder also gets its post caption. A canvas page can also be rendered as it is to one `.mp4`, to audit before changing anything. |

Every export ends with one caption file per app (`<name>-<app>-caption.txt` beside the video), the text to paste when posting. If your project supplies a caption it is used as is; otherwise Claude drafts one per app from the video's own words and on-screen text (Instagram: the hook first; TikTok: short; YouTube Shorts: a title line, then a short description) and marks it as a draft for you to edit.

The audit also measures two placements: the opening headline against each app's hook zone, and any text or overlay over the speaker's eyes (Apple Vision's face landmark outline, on macOS). For a talking-head video, pass `--camera`: the camera picture itself (skin, arms, the room) is set aside, and only text or drawn graphics count as hits.

The scripts flag; they don't judge. A scan on its own says **NEEDS REVIEW** with each raw hit labelled text/graphic, soft edges (the camera picture, or soft text), or face, and the page check lists what it could **not** check. PASS or FAIL comes only after every hit has been looked at.

## Install

Clone directly into Claude Code's skills folder so `/app-safe-export` is available in every project:

```bash
git clone https://github.com/agentsuniverse-ai/app-safe-export.git ~/.claude/skills/app-safe-export
pip install -r ~/.claude/skills/app-safe-export/requirements.txt
```

Or copy the folder to `.claude/skills/app-safe-export/` inside a single project. Then ask Claude Code something like:

> Check `./final.mp4`. Will anything get covered on Reels, TikTok or Shorts?

## Visual Review Examples

**Mode A — Rendered video audit** (flags every platform danger-zone overlap and pixel fix):

![Mode A Audit Review](docs/mode-a-audit-review.webp)

**Mode B — Per-platform fix & export** (Instagram Reels, TikTok, and YouTube Shorts side by side, verified clean):

![Mode B Export Review](docs/mode-b-export-review.webp)

![Per-platform layout comparison](docs/mode-b-stills-0-25.webp)

## Requirements

- Python 3.9 or newer
- `ffmpeg` and `ffprobe` on your PATH (any build; no libass needed)
- `pip install -r requirements.txt`
- Optional: `pip install opencv-python-headless` adds a face pass to the audit (faces under the apps' buttons and bars). Without it the audit says faces were not checked.
- Optional, macOS: `swiftc` (`xcode-select --install`) adds the speaker eye check with Apple Vision. A small helper is compiled once into `~/Library/Caches/app-safe-export` (or `$APP_SAFE_EXPORT_CACHE`). Elsewhere the eyes are reported as not checked.

Exporting an HTML canvas page also needs Playwright and Google Chrome itself. Playwright's bundled Chromium won't do.

```bash
pip install playwright
# and install Google Chrome from google.com/chrome
```

## Using the scripts without Claude

Every script runs on its own. Run any of them with `--help` for its options.

```bash
# Audit a finished video (add --camera for talking-head footage)
python3 scripts/audit.py final.mp4 --out final-safe-review --every 0.5 --save-stills

# Clean footage + subtitles -> three app-safe exports
python3 scripts/render_subtitled.py --video clean.mp4 --subtitles subs.srt \
  --hook-text "Optional hook line" --out-dir ./clip-safe-export --name clip

# Measure finished exports (frame counts, loudness, true peak) and check each app's caption file
python3 scripts/verify_exports.py ./clip-safe-export --json

# A canvas page as it is now, as one video to audit (see page-contract.md for app-export.json)
python3 scripts/export.py --config app-export.json --render-as-is before.mp4
# ...or its tightest "all" layout, as one file in <out>/all/
python3 scripts/export.py --config app-export.json all
```

Run the tests with `python3 -m unittest discover -s tests` (the page tests need Playwright and Chrome, and are skipped without them).

How to set up a canvas page and its `app-export.json` is in [`references/page-contract.md`](references/page-contract.md).

## The numbers are estimates

The safe areas in `scripts/profiles.json` are conservative working numbers for normal posts, set in December 2026. Apart from Instagram's button column and side margins, measured on one 19.5:9 phone, they were not measured inside the live apps; TikTok and YouTube Shorts use the same side margins by extrapolation. Real overlays vary with the phone, font size, caption length and app updates, and published guides disagree by 100 px or more.

To make them exact for your phone, follow "Calibrating From Real Phone Screenshots" in [`references/safe-areas.md`](references/safe-areas.md).

**Paid ads are different.** An ad's call-to-action button covers far more of the bottom, roughly the lowest 35% of the frame. Don't reuse normal-post exports for ads.

## What's in the folder

```text
SKILL.md                    instructions Claude Code follows
references/safe-areas.md    every band and zone, in pixels, and how to calibrate
references/page-contract.md the canvas-page contract and the app-export.json format
scripts/profiles.json       the safe-area numbers every script reads
scripts/audit.py            scans a finished video
scripts/review_png.py       draws the side-by-side review image
scripts/render_subtitled.py burns captions into clean footage, once per app
scripts/export.py           exports a canvas page once per app
scripts/safe_area.js        drop-in helper for canvas pages
scripts/verify_exports.py   measures finished exports
scripts/band_sheet.py       contact sheet of the danger bands
scripts/vision.py           speaker eyes from Apple Vision face landmarks (macOS), with face_landmarks.swift
docs/                       example audit & export review screenshots, made from docs/demo/ (a synthetic page)
evals/evals.json            test prompts for the skill
tests/                      unit and page tests on a synthetic canvas page
```

## License

MIT. See [LICENSE](LICENSE).

Not affiliated with or endorsed by Instagram, TikTok or YouTube.
