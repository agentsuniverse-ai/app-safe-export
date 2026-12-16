#!/usr/bin/env python3
"""Tests for the automatic checks, on synthetic inputs only.

  python3 -m unittest discover -s tests -v

The unit tests need Pillow and numpy. The page tests also need playwright, Google Chrome and ffmpeg; they are skipped
when one is missing. Nothing here reads a real project or video.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
sys.path.insert(0, SCRIPTS)

import audit  # noqa: E402
import export  # noqa: E402
import review_png  # noqa: E402

PROFILES = json.load(open(os.path.join(SCRIPTS, "profiles.json")))
IG = PROFILES["profiles"]["instagram"]
IG_SAFE = {"top": IG["top"], "bottom": IG["bottom"], "col": IG["col"], "colTop": 880, "left": PROFILES["left"], "right": PROFILES["right"]}
IG_ZONES = IG["zones"]


def item(label, box, role=None, eyes=None):
    return {"label": label, "role": role, "box": box, "eyes": eyes, "edge": False}


class RoleChecks(unittest.TestCase):
    def kinds(self, items):
        return sorted(k.split("|")[0] for k, _, _, _ in export.role_problems(items, IG_SAFE, IG_ZONES))

    def test_hook_outside_zone(self):
        self.assertEqual(self.kinds([item("title", [200, 1200, 880, 1280], "hook")]), ["hook outside zone"])

    def test_hook_inside_zone(self):
        self.assertEqual(self.kinds([item("title", [200, 330, 880, 420], "hook")]), [])

    def test_caption_outside_zone(self):
        self.assertEqual(self.kinds([item("words", [300, 1600, 700, 1650], "caption")]), ["caption outside zone"])

    def test_caption_inside_zone(self):
        self.assertEqual(self.kinds([item("words", [300, 1300, 700, 1350], "caption")]), [])

    def test_face_under_bottom_band(self):
        self.assertEqual(self.kinds([item("host", [390, 1315, 690, 1575], "face")]), ["face under band"])

    def test_face_covered_and_eyes(self):
        items = [item("host", [380, 530, 700, 930], "face", eyes=[380, 670, 700, 730]), item("badge", [560, 670, 760, 730])]
        self.assertEqual(self.kinds(items), ["face covered", "over eyes"])

    def test_faces_do_not_cover_each_other(self):
        items = [item("a", [300, 500, 600, 900], "face"), item("b", [500, 500, 800, 900], "face")]
        self.assertEqual(self.kinds(items), [])

    def test_no_role_is_band_check_only(self):
        self.assertEqual(self.kinds([item("logo", [200, 1200, 880, 1280])]), [])


class CheckReport(unittest.TestCase):
    def report(self, roles, problems=None):
        res = {"frames": 30, "out": {}, "safe": IG_SAFE, "roles": roles, "labels": 3, "problems": problems or {}}
        return "\n".join(export.check_report("instagram", "main", res))

    def test_says_what_it_did_not_check(self):
        text = self.report({"hook": 1})
        self.assertIn("NOT CHECKED: 0 faces registered: faces not checked", text)
        self.assertIn("NOT CHECKED: 0 captions registered", text)
        self.assertIn("NOT CHECKED: anything the page does not register", text)
        self.assertNotIn("0 hooks registered", text)

    def test_older_helper_is_named(self):
        text = self.report(None)
        self.assertIn("the page sets no window.SAFE_ITEMS (an older safe_area.js, or none)", text)

    def test_band_lines_unchanged(self):
        self.assertTrue(self.report({}).splitlines()[1] == "  nothing crosses a band")


class Balance(unittest.TestCase):
    def frames(self, *boxes, n=30):
        return [[item(f"b{j}", b) for j, b in enumerate(boxes)] for _ in range(n)]

    def report(self, spans, frames=30):
        res = {"frames": 30, "out": {}, "safe": IG_SAFE, "roles": {"hook": 1}, "labels": 1, "problems": {},
               "balance": {"tol": 30.0, "spans": spans, "frames": frames}}
        return "\n".join(export.check_report("instagram", "main", res))

    def test_tolerance_from_profiles(self):
        self.assertEqual(export.balance_tolerance(), PROFILES["balance"]["tolerance_px"])

    def test_centred_content_gives_no_span(self):
        spans = export.balance_spans(self.frames([175, 400, 905, 900], [300, 1200, 780, 1300]), 30, 30)
        self.assertEqual(spans, [])
        text = self.report(spans)
        self.assertIn("balance: registered content centred within 30 px of x 540 on every frame", text)
        self.assertNotIn("off-centre", text)

    def test_off_centre_content_gives_the_line(self):
        spans = export.balance_spans(self.frames([93, 600, 835, 1400]), 30, 30)
        self.assertEqual(len(spans), 1)
        ty = spans[0]["typical"]
        self.assertEqual((spans[0]["n"], ty["x0"], ty["x1"], ty["centre"], ty["offset"]), (30, 93, 835, 464, -76))
        text = self.report(spans)
        self.assertIn("   0.00-  0.97 s    30 fr  off-centre, look at it: typical frame 0.47 s: content x 93-835, centre 464,"
                      " 76 px left of 540; left gap 93 px, gap to the column (x 905) 70 px", text)
        self.assertNotIn("worst frame", text)   # every frame the same: one line

    def test_a_few_extreme_frames_do_not_speak_for_the_span(self):
        # a step title popping in far left for 3 frames, then the scene ~76 px left for the rest of the span
        frames = [[item("title", [186, 400, 355, 500])]] * 3 + [[item("scene", [93, 600, 835, 1400])]] * 27
        spans = export.balance_spans(frames, 30, 30)
        self.assertEqual(len(spans), 1)
        self.assertEqual((spans[0]["typical"]["offset"], spans[0]["worst"]["offset"], spans[0]["worst"]["t"]), (-76, -269.5, 0.0))
        text = self.report(spans)
        self.assertIn("   0.00-  0.97 s    30 fr  off-centre, look at it: typical frame 0.57 s: content x 93-835, centre 464,"
                      " 76 px left of 540; left gap 93 px, gap to the column (x 905) 70 px\n"
                      "    worst frame 0.00 s: content x 186-355, centre 270, 270 px left of 540", text)

    def test_nothing_registered(self):
        frames = [[] for _ in range(30)]
        self.assertEqual(export.balance_spans(frames, 30, 30), [])
        text = self.report([], frames=0)
        self.assertIn("balance: nothing registered on any frame", text)
        self.assertNotIn("centred", text)

    def test_content_past_the_column(self):
        text = self.report(export.balance_spans(self.frames([300, 600, 1000, 1000]), 30, 30))
        self.assertIn("content x 300-1000, centre 650, 110 px right of 540; left gap 300 px, 95 px past the column's x 905", text)

    def test_above_the_column_is_not_past_it(self):
        # wide content above y 880 (no buttons there) and a narrow card below it: the gap is the card's
        text = self.report(export.balance_spans(self.frames([300, 400, 1000, 800], [300, 1000, 700, 1100]), 30, 30))
        self.assertIn("content x 300-1000, centre 650, 110 px right of 540; left gap 300 px, gap to the column (x 905) 205 px", text)
        self.assertNotIn("past the column", text)
        text = self.report(export.balance_spans(self.frames([300, 400, 1000, 800]), 30, 30))
        self.assertIn("110 px right of 540; left gap 300 px\n", text)   # nothing below y 880: no column gap

    def test_runs_split_by_side_not_by_empty_frames(self):
        left, right = [[item("a", [93, 600, 835, 1400])]], [[item("a", [300, 600, 1000, 1400])]]
        spans = export.balance_spans(left * 5 + [[]] * 3 + left * 2 + right * 4, 10, 30)
        self.assertEqual([(s["first"], s["last"], s["n"], s["typical"]["offset"] < 0) for s in spans], [(0.0, 0.9, 7, True), (1.0, 1.3, 4, False)])

    def test_off_frame_part_is_clipped(self):
        # a card half slid in from the right: only its visible part counts
        spans = export.balance_spans([[item("text", [175, 400, 905, 500]), item("card", [700, 900, 1500, 1000])]], 30, 30)
        self.assertEqual((spans[0]["typical"]["x0"], spans[0]["typical"]["x1"]), (175, 1080))


class Crispness(unittest.TestCase):
    """Rendered text and boxes change in one pixel step; the camera picture over several."""

    def test_text_is_crisp(self):
        im = Image.new("RGB", (1080, 1920), (20, 20, 30))
        d = ImageDraw.Draw(im)
        for i in range(8):
            d.rectangle([120 + i * 90, 1560, 160 + i * 90, 1620], fill=(250, 250, 250))
        n, crisp = audit.edge_crispness(im, [100, 1520, 900, 1660])
        self.assertGreater(n, 100)
        self.assertGreaterEqual(crisp, audit.CAMERA_CRISP)

    def test_soft_picture_is_not(self):
        rng = np.random.default_rng(3)
        noise = (rng.random((1920 // 8, 1080 // 8, 3)) * 255).astype(np.uint8)
        im = Image.fromarray(noise).resize((1080, 1920), Image.BICUBIC).filter(ImageFilter.GaussianBlur(2.5))
        n, crisp = audit.edge_crispness(im, [100, 1520, 900, 1900])
        self.assertLess(crisp, audit.CAMERA_CRISP)

    def test_soft_text_on_a_plain_background_is_graphic(self):
        im = Image.new("RGB", (540, 960), (20, 20, 30))
        d = ImageDraw.Draw(im)
        for i in range(8):
            d.rectangle([60 + i * 45, 780, 80 + i * 45, 810], fill=(250, 250, 250))
        im = im.resize((1080, 1920), Image.BICUBIC).filter(ImageFilter.GaussianBlur(1))   # text made at half size, upscaled
        kind, crisp, tone = audit.classify_region(im, [100, 1540, 900, 1640])
        self.assertLess(crisp, audit.CAMERA_CRISP)
        self.assertEqual(kind, "graphic")

    def test_soft_picture_is_soft(self):
        rng = np.random.default_rng(3)
        noise = (rng.random((1920 // 8, 1080 // 8, 3)) * 255).astype(np.uint8)
        im = Image.fromarray(noise).resize((1080, 1920), Image.BICUBIC).filter(ImageFilter.GaussianBlur(2.5))
        self.assertEqual(audit.classify_region(im, [100, 1520, 900, 1900])[0], "soft")

    def test_nothing_to_judge_is_graphic(self):
        im = Image.new("RGB", (1080, 1920), (20, 20, 30))
        self.assertEqual(audit.classify_region(im, [940, 1600, 1080, 1500])[0], "graphic")   # no area
        self.assertEqual(audit.classify_region(im, [100, 1600, 900, 1700])[0], "graphic")    # no edges

    def test_band_region(self):
        S = dict(IG_SAFE)
        self.assertEqual(audit._band_region("bottom_danger", [0, 1132, 716, 1854], S), [0, 1500, 716, 1854])
        self.assertEqual(audit._band_region("right_ui_l_zone", [22, 652, 1080, 1598], S), [905, 880, 1080, 1500])


class RawIsNotAVerdict(unittest.TestCase):
    def test_verified_only_from_a_reviewed_file(self):
        self.assertFalse(review_png.issues_verified(None))
        self.assertFalse(review_png.issues_verified({"verified": False, "platforms": {}}))
        self.assertFalse(review_png.issues_verified({"reviewer": "automated", "platforms": {}}))
        self.assertFalse(review_png.issues_verified({"video": {}, "platforms": {}}))
        self.assertTrue(review_png.issues_verified({"reviewer": "agent", "platforms": {}}))
        self.assertTrue(review_png.issues_verified({"verified": True, "platforms": {"tiktok": {"status": "PASS"}}}))
        self.assertFalse(review_png.issues_verified({"platforms": {"tiktok": {"status": "FAIL", "issues": []}}}))   # no reviewer
        raw = {"reviewer": "agent", "platforms": {"instagram": {"status": "NEEDS REVIEW", "issues": []}}}
        self.assertFalse(review_png.issues_verified(raw))                                                 # copied raw platforms


def _browser_ready():
    if not shutil.which("ffmpeg") or importlib.util.find_spec("playwright") is None:
        return False
    return any(os.path.exists(p) for p in (
        "/Applications/Google Chrome.app", "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
        "C:/Program Files/Google/Chrome/Application/chrome.exe"))


@unittest.skipUnless(_browser_ready(), "needs playwright, Google Chrome and ffmpeg")
class PageChecks(unittest.TestCase):
    CONFIG = os.path.join(HERE, "fixture", "app-export.json")

    def run_export(self, *args):
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "export.py"), "--config", self.CONFIG, *args],
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_check_with_roles(self):
        out = self.run_export("--check", "instagram", "main")
        self.assertIn("logo [x 960-1050", out)                       # the band check, as before
        self.assertIn("hook outside the hook zone", out)
        self.assertIn("face covered: badge", out)
        self.assertIn("over the eyes: badge", out)
        # the logo at the right edge (x 960-1050, below y 880) pulls it right and reaches 145 px past the column
        self.assertRegex(out, r"off-centre, look at it: typical frame \d+\.\d\d s: content x \d+-1050, centre \d+, \d+ px right of 540;"
                              r" left gap \d+ px, 145 px past the column's x 905")
        self.assertIn("NOT CHECKED: anything the page does not register", out)

    def test_check_without_roles_says_so(self):
        out = self.run_export("--check", "instagram", "noroles")
        self.assertIn("NOT CHECKED: 0 faces registered: faces not checked", out)
        self.assertIn("NOT CHECKED: 0 hooks registered", out)
        self.assertNotIn("hook outside", out)

    def test_render_as_is_feeds_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = os.path.join(tmp, "as-is.mp4")
            self.run_export("--render-as-is", mp4, "main")
            result = audit.audit_video(mp4, faces=False)
            self.assertEqual((result["video"]["width"], result["video"]["height"], result["video"]["frames"]), (1080, 1920, 30))
            self.assertFalse(result["verified"])
            for app, data in result["platforms"].items():
                self.assertIn(data["status"], ("NEEDS REVIEW", "NO RAW HITS"))
                self.assertTrue(any(it["kind"] == "graphic" and it["zone"] == "right_ui_l_zone" for it in data["issues"]), app)
                self.assertFalse(any(it["kind"] == "soft" for it in data["issues"]), app)   # everything on the page is drawn


if __name__ == "__main__":
    unittest.main()
