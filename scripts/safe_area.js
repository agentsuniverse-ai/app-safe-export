// Drop-in for a 1080 x 1920 canvas page. Paste near the top of the page's script (or load before it).
// Gives the page one safe-area profile and placement zone map per platform, a way to register readable
// elements, and visual inspection overlays via query parameters:
//
//   ?app=instagram | tiktok | youtube   lay the video out for that platform alone; omitted = "all"
//   ?safe                               draw red danger bands, green safe border, and yellow hit boxes
//   ?zones                              draw hook, eyeline, caption, and image placement guides
//
// The page reads SAFE, ZONES, CAP_Y, dT, and dC instead of hardcoded pixel positions. Each readable
// element calls mark(ctx, x0, y0, x1, y1, label) in the same transform/alpha state it is drawn in.
// Give it a role and export.py --check also checks where it sits, not only the bands:
//   mark(ctx, x0, y0, x1, y1, "Opening title", { role: "hook" })      inside ZONES.hook ("title" works too)
//   mark(ctx, x0, y0, x1, y1, "caption", { role: "caption" })         inside ZONES.captions
//   mark(ctx, x0, y0, x1, y1, "host face", { role: "face", eyes: [y0, y1] })
//        under no band, under no other registered box, and nothing over its eye area (eyes: [y0, y1] or [x0, y0, x1, y1])
//   no role, or role "graphic": the band check only, as before roles existed
// A plain true in that place still means { edge: true }.
// At the end of frame(t), call safeView(ctx). export.py reads window.SAFE_HITS, window.SAFE_BOXES and window.SAFE_ITEMS.

const PROFILES = {
  all:       { top: 290, bottom: 1440, col: 905 },   // keep in sync with scripts/profiles.json
  instagram: { top: 290, bottom: 1500, col: 905 },
  tiktok:    { top: 180, bottom: 1440, col: 930 },
  youtube:   { top: 210, bottom: 1540, col: 960 },
};

const PROFILE_ZONES = {
  all: {
    safe: [75, 290, 905, 1440],
    hook: [150, 310, 930, 560],
    eyeline: 700,
    eyelineBand: [620, 780],
    captions: [175, 1120, 905, 1400],
    imageTop: [150, 310, 930, 600],
    imageMid: [175, 980, 905, 1400],
  },
  instagram: {
    safe: [75, 290, 905, 1500],
    hook: [140, 310, 940, 560],
    eyeline: 700,
    eyelineBand: [620, 780],
    captions: [175, 1180, 905, 1460],
    imageTop: [140, 310, 940, 620],
    imageMid: [175, 1020, 905, 1460],
  },
  tiktok: {
    safe: [75, 180, 930, 1440],
    hook: [150, 210, 930, 520],
    eyeline: 700,
    eyelineBand: [620, 780],
    captions: [150, 1120, 930, 1400],
    imageTop: [150, 210, 930, 580],
    imageMid: [150, 980, 930, 1400],
  },
  youtube: {
    safe: [75, 210, 960, 1540],
    hook: [120, 240, 960, 540],
    eyeline: 700,
    eyelineBand: [620, 780],
    captions: [120, 1220, 960, 1500],
    imageTop: [120, 240, 960, 600],
    imageMid: [120, 1040, 960, 1500],
  },
};

const APP = (new URLSearchParams(location.search).get("app") || "all").toLowerCase();
// A misspelled app must fail loudly rather than silently exporting duplicate "all" layouts.
if (!PROFILES[APP]) {
  document.body.textContent = `Unknown app "${APP}". Use app=instagram, app=tiktok, or app=youtube, or omit it for "all".`;
  throw new Error("unknown app " + APP);
}

const SAFE = { ...PROFILES[APP], left: 75, right: 1005, colTop: 880, colEdge: PROFILES[APP].col + 30 };
const ZONES = PROFILE_ZONES[APP];
const SAFE_VIEW = new URLSearchParams(location.search).has("safe");
const ZONES_VIEW = new URLSearchParams(location.search).has("zones");

// Reclaimed space relative to the "all" layout: dT <= 0 (extra top room), dC >= 0 (extra bottom room).
const CAP_Y = SAFE.bottom - 60;
const dT = SAFE.top - PROFILES.all.top, dC = CAP_Y - (PROFILES.all.bottom - 60);

let BOXES = [];
const SAFE_ROLES = { hook: "hook", title: "hook", caption: "caption", captions: "caption", face: "face", graphic: "graphic" };

function _onFrame(m, x0, y0, x1, y1) {
  const P = [[x0, y0], [x1, y0], [x0, y1], [x1, y1]].map(([x, y]) => [m.a * x + m.c * y + m.e, m.b * x + m.d * y + m.f]);
  return [Math.min(...P.map(q => q[0])), Math.min(...P.map(q => q[1])), Math.max(...P.map(q => q[0])), Math.max(...P.map(q => q[1]))];
}

// opts: { role, eyes, edge } (see the top of this file), or a plain true/false for edge as before.
// edge = true allows a card's own blank outer padding up to colEdge while keeping its content inside col.
function mark(ctx, x0, y0, x1, y1, label, opts = false) {
  if (!SAFE_VIEW || ctx.globalAlpha < 0.3) return;
  const o = opts && typeof opts === "object" ? opts : { edge: !!opts };
  const role = o.role == null ? null : SAFE_ROLES[String(o.role).toLowerCase()];
  // A misspelled role must fail loudly rather than silently skipping its check.
  if (o.role != null && !role) throw new Error(`mark(): unknown role "${o.role}" on "${label}"; use hook, caption, face or graphic`);
  const m = ctx.getTransform();
  const [bx0, by0, bx1, by1] = _onFrame(m, x0, y0, x1, y1);
  let eyes = null;
  if (o.eyes != null && !(Array.isArray(o.eyes) && (o.eyes.length === 2 || o.eyes.length === 4) && o.eyes.every(Number.isFinite)))
    throw new Error(`mark(): eyes on "${label}" must be [y0, y1] or [x0, y0, x1, y1] numbers`);
  if (o.eyes) eyes = o.eyes.length === 2 ? _onFrame(m, x0, o.eyes[0], x1, o.eyes[1]) : _onFrame(m, ...o.eyes);
  BOXES.push({ x0: bx0, y0: by0, x1: bx1, y1: by1, label, edge: !!o.edge, role, eyes });
}

// For text drawn with textBaseline "middle": call inside the same save() that sets font and alpha.
// opts as in mark(), for example { role: "caption" }.
function markText(ctx, s, x, y, size, align = "center", opts = false) {
  if (!SAFE_VIEW) return;
  const w = ctx.measureText(s).width;
  const l = align === "center" ? x - w / 2 : align === "right" ? x - w : x;
  mark(ctx, l, y - size * 0.38, l + w, y + size * 0.38, String(s), opts);
}

function _drawZoneBox(ctx, box, stroke, fill, tag, dash = [12, 8]) {
  const [x0, y0, x1, y1] = box;
  ctx.save();
  ctx.fillStyle = fill;
  ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
  ctx.setLineDash(dash);
  ctx.strokeStyle = stroke;
  ctx.lineWidth = 3;
  ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
  ctx.setLineDash([]);
  ctx.font = "bold 20px sans-serif";
  const tw = ctx.measureText(tag).width + 16;
  ctx.fillStyle = "rgba(13,17,23,0.78)";
  ctx.fillRect(x0 + 8, y0 + 8, tw, 28);
  ctx.fillStyle = stroke;
  ctx.textBaseline = "middle";
  ctx.textAlign = "left";
  ctx.fillText(tag, x0 + 16, y0 + 22);
  ctx.restore();
}

function safeView(ctx, W = 1080, H = 1920) {
  if (!SAFE_VIEW && !ZONES_VIEW) return;
  ctx.save();
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.globalAlpha = 1;

  if (SAFE_VIEW) {
    const onScreen = BOXES.filter(b => b.x1 > 0 && b.x0 < W && b.y1 > 0 && b.y0 < H);
    const hits = onScreen.filter(b => {
      const col = b.edge ? SAFE.colEdge : SAFE.col;
      return b.y0 < SAFE.top - 0.5 || b.y1 > SAFE.bottom + 0.5 || b.x0 < SAFE.left - 0.5 || b.x1 > SAFE.right + 0.5 || (b.x1 > col + 0.5 && b.y1 > SAFE.colTop);
    });
    window.SAFE_HITS = hits.map(b => `${b.label} [x ${Math.round(b.x0)}-${Math.round(b.x1)}, y ${Math.round(b.y0)}-${Math.round(b.y1)}]`);
    window.SAFE_BOXES = BOXES.map(b => [b.label, Math.round(b.x0), Math.round(b.y0), Math.round(b.x1), Math.round(b.y1)]);
    // Every registered box with its role (null when none) and its eye area, for export.py --check's zone and face checks.
    window.SAFE_ITEMS = BOXES.map(b => ({
      label: String(b.label), role: b.role, edge: b.edge,
      box: [b.x0, b.y0, b.x1, b.y1].map(Math.round), eyes: b.eyes ? b.eyes.map(Math.round) : null,
    }));
    BOXES = [];

    // Red danger bands + right button column
    ctx.fillStyle = "rgba(255,40,40,.32)";
    ctx.fillRect(0, 0, W, SAFE.top);
    ctx.fillRect(0, SAFE.bottom, W, H - SAFE.bottom);
    ctx.fillRect(SAFE.col, SAFE.colTop, W - SAFE.col, SAFE.bottom - SAFE.colTop);
    ctx.fillRect(0, SAFE.top, SAFE.left, SAFE.bottom - SAFE.top);
    ctx.fillRect(SAFE.right, SAFE.top, W - SAFE.right, SAFE.colTop - SAFE.top);

    // Subtle green dashed safe interior border tracing the exact L-cutout
    ctx.save();
    ctx.setLineDash([14, 10]);
    ctx.strokeStyle = "rgba(34,197,94,0.85)";
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(SAFE.left, SAFE.top);
    ctx.lineTo(SAFE.right, SAFE.top);
    ctx.lineTo(SAFE.right, SAFE.colTop);
    ctx.lineTo(SAFE.col, SAFE.colTop);
    ctx.lineTo(SAFE.col, SAFE.bottom);
    ctx.lineTo(SAFE.left, SAFE.bottom);
    ctx.closePath();
    ctx.stroke();
    ctx.restore();

    // Yellow outlines on any element crossing a danger band
    ctx.strokeStyle = "#ffe600";
    ctx.lineWidth = 5;
    hits.forEach(b => ctx.strokeRect(b.x0, b.y0, b.x1 - b.x0, b.y1 - b.y0));
  }

  if (ZONES_VIEW) {
    _drawZoneBox(ctx, ZONES.imageTop, "rgba(148,163,184,0.7)", "rgba(148,163,184,0.06)", "IMG TOP", [6, 8]);
    _drawZoneBox(ctx, ZONES.imageMid, "rgba(148,163,184,0.7)", "rgba(148,163,184,0.06)", "IMG MID", [6, 8]);
    _drawZoneBox(ctx, ZONES.hook, "rgba(234,179,8,0.92)", "rgba(234,179,8,0.10)", "HOOK", [12, 8]);
    _drawZoneBox(ctx, ZONES.captions, "rgba(34,197,94,0.92)", "rgba(34,197,94,0.10)", "CAPTIONS", [12, 8]);

    // Yellow dashed eyeline guide
    ctx.save();
    ctx.setLineDash([16, 10]);
    ctx.strokeStyle = "rgba(250,204,21,0.9)";
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(SAFE.left, ZONES.eyeline);
    ctx.lineTo(SAFE.right, ZONES.eyeline);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.font = "bold 20px sans-serif";
    ctx.fillStyle = "rgba(13,17,23,0.78)";
    ctx.fillRect(SAFE.left + 8, ZONES.eyeline - 34, 108, 26);
    ctx.fillStyle = "rgba(250,204,21,0.95)";
    ctx.textBaseline = "middle";
    ctx.textAlign = "left";
    ctx.fillText("EYELINE", SAFE.left + 16, ZONES.eyeline - 21);
    ctx.restore();
  }

  ctx.restore();
}
