# 9:16 Safe Areas & Placement Zones

All pixel coordinates below are on a **1080 × 1920** (9:16 vertical) frame and match `scripts/profiles.json` and `scripts/safe_area.js`.

## Danger Bands (UI-Covered Regions)

Shared across all profiles: **75 px** side bleed on left (`x < 75`) and right (`x > 1005`), and the right action-button column running from **`y = 880`** down to `bottom`.

| Profile | Top Bar (`y < top`) | Bottom UI (`y > bottom`) | Right Button Column (`x > col`, `y >= 880`) | Safe Interior `[x0, y0, x1, y1]` |
|---|---|---|---|---|
| **Instagram Reels** | `290 px` (`y < 290`) | `420 px` (`y > 1500`) | `175 px` (`x > 905`) | `[75, 290, 905, 1500]` |
| **TikTok** | `180 px` (`y < 180`) | `480 px` (`y > 1440`) | `150 px` (`x > 930`) | `[75, 180, 930, 1440]` |
| **YouTube Shorts** | `210 px` (`y < 210`) | `380 px` (`y > 1540`) | `120 px` (`x > 960`) | `[75, 210, 960, 1540]` |
| **All Platforms (`all`)** | `290 px` (`y < 290`) | `480 px` (`y > 1440`) | `175 px` (`x > 905`) | `[75, 290, 905, 1440]` |

## Positive Placement Zones

Use these target boxes (`[x0, y0, x1, y1]`) to anchor text hooks, eyelines, captions, and visuals cleanly inside each platform's unobstructed space:

| Profile | Hook Zone (`hook`) | Eyeline (`eyeline` / band) | Caption Sweet Spot (`captions`) | Top Visual (`imageTop`) | Mid Visual (`imageMid`) |
|---|---|---|---|---|---|
| **Instagram Reels** | `[140, 310, 940, 560]` | `y = 700` (`620–780`) | `[175, 1180, 905, 1460]` | `[140, 310, 940, 620]` | `[175, 1020, 905, 1460]` |
| **TikTok** | `[150, 210, 930, 520]` | `y = 700` (`620–780`) | `[150, 1120, 930, 1400]` | `[150, 210, 930, 580]` | `[150, 980, 930, 1400]` |
| **YouTube Shorts** | `[120, 240, 960, 540]` | `y = 700` (`620–780`) | `[120, 1220, 960, 1500]` | `[120, 240, 960, 600]` | `[120, 1040, 960, 1500]` |
| **All Platforms (`all`)** | `[150, 310, 930, 560]` | `y = 700` (`620–780`) | `[175, 1120, 905, 1400]` | `[150, 310, 930, 600]` | `[175, 980, 905, 1400]` |

## What Each Zone Means

- **Safe Zone:** The central unobstructed canvas inside the danger perimeter and to the left of the lower-right button column. Every element a viewer must read or recognize belongs here.
- **Danger Perimeter:**
  - *Top bar:* App navigation, camera/search icons, and Instagram's 4:5 feed crop.
  - *Bottom UI:* Account handle, description caption, and audio track ticker. Longer captions push this upward (tallest on TikTok).
  - *Side margins (75 px):* Tall phones can crop the video's sides (see "Tall phones" below), so content hugging the frame border is cut or lands at the screen edge.
- **Right + Bottom UI L-Zone:** Like, comment, share, and bookmark buttons stack down the right edge from `y = 880` to `bottom`, joining the bottom caption bar in an unmistakable **L-shape**. Keep right margins symmetrical (`1080 - col` on the left too) so centered text stays centered while clearing the button column.
- **Text Hook Zone:** Directly below the top bar (`hook`). High visual priority for opening titles without colliding with top navigation or a talking speaker's eyes.
- **Eyeline Guide:** Target eye level (`y = 700`, band `620–780`) for talking-head footage. Avoid stamping text hooks, badges, or captions across the speaker's eyes or mouth.
- **Caption Sweet Spot & Anti-Zones:** Place burned-in captions inside `captions` — high enough to clear the bottom UI bar, low enough to stay off the speaker's face/eyeline, and narrow enough to stop before `col`. Never place captions inside the bottom danger band, over the eyeline band, or extending past `col`.
- **Visual / Graphic Zones (`imageTop`, `imageMid`):** Clean windows for screenshots, cards, charts, or callout graphics above or below the eyeline.

## Honest Uncertainty Note

Always state this plainly in reports:

- Only ad specifications publish official safe-zone percentages; organic normal-post overlays vary by device aspect ratio, OS font scaling, caption length, and app updates, and third-party guides disagree by 100 px or more.
- The profiles in `scripts/profiles.json` are conservative normal-post working numbers, set in December 2026 — **only Instagram's button column and side crop have been checked inside a live app** (see "Tall phones" below); everything else is an estimate. The apps change their layouts over time; recalibrate (below) if the numbers are old.

### Calibrating From Real Phone Screenshots

To replace estimates with device-exact figures:
1. Take one full-screen screenshot of a normal post playing in each app on a target phone (with a typical caption length).
2. Locate the 9:16 video rectangle inside the screenshot and map its coordinates to `1080 × 1920`.
3. Measure: lowest pixel of the top bar, highest pixel of the bottom handle/caption block, leftmost pixel of the right button column, highest pixel of that column, and how many video px the app crops off each side.
4. Add ~20 px padding to each edge, update `scripts/profiles.json` (and `scripts/safe_area.js`), and note the calibration date in your report.

**Tall phones.** On tall phones (19.5:9 and up) Instagram scales a 9:16 video up to fill the screen height and crops its sides (about 53 px per side on a 19.5:9 screen), so its buttons land further into the video than on a 16:9 screen. TikTok and YouTube Shorts likely do the same; they are not yet measured on a tall phone. Calibrate on the tallest phone you target. Below `y = 880`, where the button column is, keep content centred and inside `[1080 - col, col]`; above it, the hook zone (`zones.hook`) applies. `export.py --check` lists frames whose registered content sits off-centre. Instagram's column and side margins were calibrated on 2026-12-16 from one 19.5:9 phone screenshot: its buttons start at video x = 928, so `col` is 905 (and `all` follows it); its 53 px side crop plus about 20 px padding sets the side margins to 75 px (`left` 75, `right` 1005). TikTok and YouTube Shorts use the same side margins by extrapolation, as they likely crop tall screens the same way.

## Paid Ads Are a Separate Job

Paid Reels, TikTok in-feed ads, and YouTube Shorts ads add sponsored tags and Call-to-Action buttons that expand the bottom overlay to roughly **35% of frame height (`672 px`, starting at `y = 1248`)**. Do **not** reuse normal-post exports for paid ads; create an ads-specific profile (`bottom: 1248`) and run a dedicated layout pass.
