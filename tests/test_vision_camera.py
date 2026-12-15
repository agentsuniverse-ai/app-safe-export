#!/usr/bin/env python3
"""Tests for the hook-zone check, the speaker eye check (Apple Vision landmarks), the camera-aware scan, the "all" render
and the identical-build notice, on synthetic pictures drawn in code (tests/synth.py). Nothing reads real footage.

  python3 -m unittest discover -s tests -v

The Vision tests need macOS with swiftc and are skipped elsewhere; the video tests need ffmpeg; the page tests also need
playwright and Google Chrome.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCRIPTS = os.path.join(REPO, "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

import audit  # noqa: E402
import export  # noqa: E402
import synth  # noqa: E402
import verify_exports  # noqa: E402
import vision  # noqa: E402
from test_checks import _browser_ready  # noqa: E402

FFMPEG = bool(shutil.which("ffmpeg"))
VISION = vision.helper()[0] is not None
IG_HOOK = json.load(open(os.path.join(SCRIPTS, "profiles.json")))["profiles"]["instagram"]["zones"]["hook"]


def eye(cx, cy):
    return [[cx - 40, cy], [cx - 20, cy - 12], [cx + 20, cy - 12], [cx + 40, cy], [cx + 20, cy + 12], [cx - 20, cy + 12]]


FACE = {"box": [360, 590, 740, 980], "leftEye": eye(460, 715), "rightEye": eye(620, 715)}


class EyeOutline(unittest.TestCase):
    """The eye area is Vision's outline round each eye, not the face rectangle."""

    def test_box_on_the_eyes(self):
        hit = vision.eyes_covered(FACE, [400, 690, 680, 750])
        self.assertEqual([e for e, _ in hit], ["leftEye", "rightEye"])
        self.assertTrue(all(s > 0.99 for _, s in hit))

    def test_box_beside_the_face(self):
        self.assertEqual(vision.eyes_covered(FACE, [780, 690, 1000, 750]), [])

    def test_box_on_the_forehead_inside_the_face_rectangle(self):
        self.assertEqual(vision.eyes_covered(FACE, [420, 600, 660, 690]), [])   # a padded face box would call this covered

    def test_grazing_edge_does_not_count(self):
        self.assertEqual(vision.eyes_covered(FACE, [495, 600, 700, 704]), [])   # under EYE_COVER_MIN of either eye

    def test_hidden_face_uses_the_nearest_one(self):
        got = vision.carry_faces([0.0, 0.5, 1.0, 9.0], [[], [], [FACE], []])
        self.assertEqual([at for _, at in got], [1.0, 1.0, 1.0, None])


class HookZone(unittest.TestCase):
    def test_headline_inside(self):
        self.assertEqual(audit.hook_gap(audit.headline_block([[366, 362, 716, 438]]), IG_HOOK), {})

    def test_headline_too_low(self):
        self.assertEqual(audit.hook_gap(audit.headline_block([[352, 652, 728, 754]]), IG_HOOK), {"below": 194})

    def test_two_lines_make_one_headline(self):
        self.assertEqual(audit.headline_block([[300, 330, 780, 400], [340, 420, 740, 490], [100, 1000, 300, 1050]]), [300, 330, 780, 490])


class CameraPicture(unittest.TestCase):
    """Sharp camera footage is as crisp as text; inside the camera region only text or a drawn fill is a hit."""

    @classmethod
    def setUpClass(cls):
        cls.cam = synth.camera_frame()
        cls.band = [0, 1500, 1080, 1920]

    def test_crisp_camera_was_a_graphic_hit(self):
        self.assertEqual(audit.classify_region(self.cam, self.band)[0], "graphic")   # the bogus hit, without --camera

    def test_camera_only_is_camera(self):
        self.assertEqual(audit.classify_hit(self.cam, self.band, [0, 0, 1080, 1920])[0], "camera")
        self.assertEqual(audit.classify_hit(self.cam, [930, 880, 1080, 1500], [0, 0, 1080, 1920])[0], "camera")

    def test_caption_on_camera_is_graphic(self):
        for outline in (True, False):
            im = synth.words(self.cam, "this caption sits too low", (540, 1520), outline=outline)
            self.assertEqual(audit.classify_hit(im, [100, 1500, 980, 1560], [0, 0, 1080, 1920])[0], "graphic", outline)

    def test_drawn_card_on_camera_is_graphic(self):
        im = self.cam.copy()
        from PIL import ImageDraw
        ImageDraw.Draw(im).rounded_rectangle([150, 1450, 700, 1600], 20, fill=(240, 240, 240))
        self.assertEqual(audit.classify_hit(im, [150, 1500, 700, 1600], [0, 0, 1080, 1920])[0], "graphic")

    def test_outside_the_camera_region_rules_are_unchanged(self):
        self.assertEqual(audit.classify_hit(self.cam, self.band, [0, 0, 1080, 900])[0], "graphic")


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class AuditVideos(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_audit(self, *shots, **kw):
        path = synth.video(os.path.join(self.tmp, "v.mp4"), *shots)
        return audit.audit_video(path, apps=("instagram",), faces=False, **kw)["platforms"]["instagram"], path

    def test_camera_only_video(self):
        plain, path = self.run_audit((synth.camera_frame(), 2))
        self.assertEqual(plain["status"], "NEEDS REVIEW")                      # without --camera: raw hits on the arms
        cam = audit.audit_video(path, apps=("instagram",), faces=False, camera=[0, 0, 1080, 1920])["platforms"]["instagram"]
        self.assertEqual((cam["status"], cam["raw_hits"]), ("NO RAW HITS", 0))
        self.assertTrue(cam["camera_hits"])                                   # set aside, still listed

    def test_caption_crossing_a_band_on_camera(self):
        im = synth.words(synth.camera_frame(), "this caption sits too low", (540, 1520))
        res, _ = self.run_audit((im, 2), camera=[0, 0, 1080, 1920])
        self.assertTrue(any(it["zone"] == "bottom_danger" and it["kind"] == "graphic" for it in res["issues"]), res["issues"])

    def test_hook_inside_the_zone(self):
        res, _ = self.run_audit((synth.words(synth.face(), "EDIT LESS", (540, 400)), 1.5), (synth.face(), 1.5),
                                camera=[0, 0, 1080, 1920], hook_seconds=1.4)
        self.assertTrue(res["hook"]["checked"] and res["hook"]["inside"], res["hook"])
        self.assertFalse(any(it["zone"] in ("hook_placement", "eyeline") for it in res["issues"]))

    def test_hook_misplaced(self):
        res, _ = self.run_audit((synth.words(synth.face(), "EDIT LESS", (540, 716)), 1.5), (synth.face(), 1.5),
                                camera=[0, 0, 1080, 1920], hook_seconds=1.4, vision_on=False)
        self.assertFalse(res["hook"]["inside"])
        self.assertTrue(any(it["zone"] == "hook_placement" for it in res["issues"]))

    @unittest.skipUnless(VISION, "needs macOS Vision and swiftc")
    def test_headline_on_the_eyes(self):
        res, _ = self.run_audit((synth.words(synth.face(), "EDIT LESS", (540, 716)), 1.5), (synth.face(), 1.5),
                                camera=[0, 0, 1080, 1920], hook_seconds=1.4)
        eyes = [it for it in res["issues"] if it["zone"] == "eyeline"]
        self.assertEqual(len(eyes), 1, res["issues"])
        self.assertIn("left eye", eyes[0]["message"])

    @unittest.skipUnless(VISION, "needs macOS Vision and swiftc")
    def test_label_beside_the_face(self):
        res, _ = self.run_audit((synth.face(), 1.5), (synth.words(synth.face(), "NEW", (900, 720)), 1.5),
                                camera=[0, 0, 1080, 1920], hook_seconds=1.4)
        self.assertFalse(any(it["zone"] == "eyeline" for it in res["issues"]), res["issues"])

    @unittest.skipUnless(VISION, "needs macOS Vision and swiftc")
    def test_small_word_on_one_eye_of_a_seen_face(self):
        im = synth.words(synth.face(), "NEW", (462, 716), size=40)          # over the left eye only; the face stays visible
        path = synth.video(os.path.join(self.tmp, "v.mp4"), (im, 2))
        result = audit.audit_video(path, apps=("instagram",), faces=False, camera=[0, 0, 1080, 1920], hook_seconds=0)
        self.assertGreater(result["eyes"]["frames_with_faces"], 0)        # Vision found the face: no carry path
        eyes = [it for it in result["platforms"]["instagram"]["issues"] if it["zone"] == "eyeline"]
        self.assertEqual(len(eyes), 1, eyes)
        self.assertIn("left eye", eyes[0]["message"])
        self.assertNotIn("right eye", eyes[0]["message"])

    @unittest.skipUnless(VISION, "needs macOS Vision and swiftc")
    def test_plain_face_has_no_eye_hits(self):
        res, _ = self.run_audit((synth.face(), 2), camera=[0, 0, 1080, 1920])
        self.assertEqual(res["issues"], [])
        res, _ = self.run_audit((synth.face(), 2))                          # without --camera too
        self.assertFalse(any(it["zone"] == "eyeline" for it in res["issues"]), res["issues"])

    def test_no_vision_says_not_checked(self):
        path = synth.video(os.path.join(self.tmp, "v.mp4"), (synth.face(), 1))
        eyes = audit.audit_video(path, apps=("instagram",), faces=False, vision_on=False)["eyes"]
        self.assertFalse(eyes["checked"])
        self.assertIn("Eyes not checked", eyes["note"])


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class IdenticalBuilds(unittest.TestCase):
    def test_notice_only_when_every_app_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = synth.video(os.path.join(tmp, "a.mp4"), (synth.face(), 1))
            b = synth.video(os.path.join(tmp, "b.mp4"), (synth.camera_frame(), 1))
            for app in ("instagram", "tiktok", "youtube"):
                os.makedirs(os.path.join(tmp, "same", app))
                shutil.copy(a, os.path.join(tmp, "same", app, f"clip-{app}.mp4"))
                os.makedirs(os.path.join(tmp, "moved", app))
                shutil.copy(b if app == "tiktok" else a, os.path.join(tmp, "moved", app, f"clip-{app}.mp4"))
            same = [os.path.join(tmp, "same", x, f"clip-{x}.mp4") for x in ("instagram", "tiktok", "youtube")]
            moved = [os.path.join(tmp, "moved", x, f"clip-{x}.mp4") for x in ("instagram", "tiktok", "youtube")]
            self.assertEqual(verify_exports.identical_builds(same), [("clip", ["instagram", "tiktok", "youtube"])])
            self.assertEqual(verify_exports.identical_builds(moved), [])
            out = subprocess.run([sys.executable, "-B", os.path.join(SCRIPTS, "verify_exports.py"), os.path.join(tmp, "same")],
                                 capture_output=True, text=True).stdout
            self.assertIn("IDENTICAL BUILDS: clip: instagram, tiktok, youtube", out)


class Degrades(unittest.TestCase):
    def test_missing_swift_source_is_not_checked(self):
        saved, cached = vision.SOURCE, vision._HELPER.pop("r", None)
        try:
            vision.SOURCE = os.path.join(tempfile.gettempdir(), "no-such-face_landmarks.swift")
            res, why = vision.landmarks(["x.png"])
            self.assertIsNone(res)
            self.assertTrue(why)
        finally:
            vision.SOURCE = saved
            vision._HELPER.pop("r", None)
            if cached:
                vision._HELPER["r"] = cached

    def test_build_name_keeps_an_app_word_in_the_name(self):
        self.assertEqual(verify_exports.build_of("/x/tiktok/tiktok-tips-tiktok-b.mp4", "tiktok"), "tiktok-tips-b")
        self.assertEqual(verify_exports.build_of("/x/youtube/clip-youtube.mp4", "youtube"), "clip")


class EyeReport(unittest.TestCase):
    def report(self, eyes):
        res = {"frames": 30, "out": {}, "safe": {}, "roles": {}, "labels": 1, "problems": {}, "eyes": eyes}
        return "\n".join(export.check_report("instagram", "main", res))

    def test_not_checked_says_why(self):
        self.assertIn("NOT CHECKED: the speaker's eyes by Apple Vision: Apple Vision needs macOS",
                      self.report({"checked": False, "note": "Apple Vision needs macOS"}))

    def test_no_face_seen(self):
        self.assertIn("no face it could see", self.report({"checked": True, "faces": 0, "samples": 4, "every": 0.5}))


@unittest.skipUnless(_browser_ready(), "needs playwright, Google Chrome and ffmpeg")
class PageEyesAndAll(unittest.TestCase):
    CONFIG = os.path.join(HERE, "fixture", "app-export.json")

    @classmethod
    def setUpClass(cls):
        os.makedirs(os.path.join(HERE, "fixture", "out"), exist_ok=True)
        synth.face().save(os.path.join(HERE, "fixture", "out", "face.png"))   # gitignored; the photo variants draw it

    def run_export(self, *args, config=None):
        r = subprocess.run([sys.executable, "-B", os.path.join(SCRIPTS, "export.py"), "--config", config or self.CONFIG, *args],
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    @unittest.skipUnless(VISION, "needs macOS Vision and swiftc")
    def test_check_badge_on_the_eyes(self):
        out = self.run_export("--check", "instagram", "photo-eyes", "--eyes-every", "0.25")
        self.assertIn("over the speaker's eyes (Apple Vision outline): badge", out)

    @unittest.skipUnless(VISION, "needs macOS Vision and swiftc")
    def test_check_badge_beside_the_face(self):
        out = self.run_export("--check", "instagram", "photo-side", "--eyes-every", "0.25")
        self.assertNotIn("over the speaker's eyes", out)
        self.assertIn("eyes: Apple Vision found a face in 4 of 4 frames", out)

    def test_all_renders_one_file_for_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(self.CONFIG) as f:
                cfg = json.load(f)
            cfg.update(root=REPO, out=os.path.join(tmp, "out"), variants={"main": {"query": ""}})
            path = os.path.join(tmp, "app-export.json")
            with open(path, "w") as f:
                json.dump(cfg, f)
            out = self.run_export("all", "main", config=path)
            mp4 = os.path.join(tmp, "out", "all", "fixture-all.mp4")
            self.assertTrue(os.path.isfile(mp4), out)
            self.assertIn("not a build to post", out)
            self.assertEqual(sorted(os.listdir(os.path.join(tmp, "out"))), ["all"])   # no app folders, no captions
            self.assertEqual(audit.audit_video(mp4, faces=False, vision_on=False)["video"]["frames"], 30)


if __name__ == "__main__":
    unittest.main()
