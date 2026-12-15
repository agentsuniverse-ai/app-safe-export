#!/usr/bin/env python3
"""Tests for the post caption files, on synthetic inputs only.

  python3 -m unittest discover -s tests -v

The export test also needs playwright, Google Chrome and ffmpeg; it is skipped when one is missing.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCRIPTS = os.path.join(REPO, "scripts")
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

import export  # noqa: E402
import verify_exports  # noqa: E402
from test_checks import _browser_ready  # noqa: E402

LIMITS = verify_exports.caption_limits()


def config(tmp, **extra):
    c = {"name": "clip", "_root": tmp, "out": "out", "apps": ["instagram", "tiktok", "youtube"],
         "variants": {"main": {"query": ""}}, **extra}
    return c


def touch(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class CaptionPlan(unittest.TestCase):
    def test_nothing_configured_means_a_draft_per_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = config(tmp)
            for app in ("instagram", "tiktok", "youtube"):
                self.assertEqual(export.caption_plan(c, app, ["main"]),
                                 [(os.path.join(tmp, "out", app, f"clip-{app}-caption.txt"), "draft")])

    def test_supplied_and_omitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = config(tmp, post={"caption": {"instagram": "ig.txt", "tiktok": None, "youtube": "yt.txt"}, "dm": None})
            self.assertEqual(export.caption_plan(c, "instagram", ["main"]), [(os.path.join(tmp, "out", "instagram", "clip-instagram-caption.txt"), "supplied")])
            self.assertEqual(export.caption_plan(c, "tiktok", ["main"])[0][1], "omitted")

    def test_report_lists_missing_then_on_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = config(tmp)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                missing = export.caption_report(c, ["instagram", "tiktok", "youtube"], ["main"])
            self.assertEqual(len(missing), 3)
            self.assertEqual(out.getvalue().count("MISSING"), 3)
            for p in missing:
                touch(p, "A line from the video\n#tag")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(export.caption_report(c, ["instagram", "tiktok", "youtube"], ["main"]), [])
            self.assertEqual(out.getvalue().count("on file"), 3)


class CaptionFiles(unittest.TestCase):
    def test_caption_beside_the_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = touch(os.path.join(tmp, "out", "tiktok", "clip-tiktok.mp4"))
            self.assertIsNone(verify_exports.caption_for(mp4))
            cap = touch(os.path.join(tmp, "out", "tiktok", "clip-tiktok-caption.txt"), "Short line #one #two")
            self.assertEqual(verify_exports.caption_for(mp4), cap)
            info = verify_exports.caption_info(mp4, LIMITS)
            self.assertEqual((info["app"], info["caption"]["hashtags"], info["caption"]["problems"]), ("tiktok", 2, []))

    def test_shared_caption_for_variant_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = touch(os.path.join(tmp, "out", "instagram", "b", "clip-instagram-b.mp4"))
            cap = touch(os.path.join(tmp, "out", "instagram", "clip-instagram-caption.txt"), "Hook line")
            self.assertEqual(verify_exports.caption_for(mp4), cap)

    def test_youtube_title_line_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = touch(os.path.join(tmp, "c.txt"), "T" * 120 + "\n\nA short description.")
            probs = verify_exports.check_caption(cap, "youtube", LIMITS)["problems"]
            self.assertTrue(any("title" in p for p in probs), probs)

    def test_instagram_hashtags_and_first_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = touch(os.path.join(tmp, "c.txt"), "x" * 200 + "\n" + " ".join(f"#t{i}" for i in range(9)))
            probs = verify_exports.check_caption(cap, "instagram", LIMITS)["problems"]
            self.assertEqual(len(probs), 2, probs)

    def test_outside_an_app_folder_is_not_judged(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(verify_exports.caption_info(touch(os.path.join(tmp, "final.mp4")), LIMITS))


class ScriptsAgree(unittest.TestCase):
    """export.py's caption_plan and verify_exports.py name the same caption file, and agree on null and on clashes."""

    def setup_out(self, tmp, variants, post=None):
        c = config(tmp, variants={v: {"query": ""} for v in variants}, **({"post": post} if post else {}))
        cfg = dict(c, root=".")
        cfg.pop("_root")
        json.dump(cfg, open(os.path.join(tmp, "app-export.json"), "w"))
        vids = {}
        for app in ("instagram", "tiktok", "youtube"):
            for v in variants:
                folder, stem = export.target(c, app, v)
                vids[(app, v)] = touch(os.path.join(folder, stem + ".mp4"))
        return c, vids

    def test_variant_folders_expect_the_planned_path(self):
        for variants in (["a"], ["main", "b"]):
            with tempfile.TemporaryDirectory() as tmp:
                c, vids = self.setup_out(tmp, variants)
                for (app, v), mp4 in vids.items():
                    plan = export.caption_plan(c, app, variants)[0][0]
                    self.assertEqual(verify_exports.caption_info(mp4, LIMITS)["expected"], plan)
                    self.assertEqual(verify_exports.caption_info(mp4, LIMITS, c)["expected"], plan)

    def test_a_caption_beside_each_video_satisfies_both(self):
        with tempfile.TemporaryDirectory() as tmp:
            c, vids = self.setup_out(tmp, ["a"])
            for mp4 in vids.values():
                touch(os.path.splitext(mp4)[0] + "-caption.txt", "A line\n#tag")
                self.assertEqual(verify_exports.caption_info(mp4, LIMITS)["status"], "on file")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(export.caption_report(c, ["instagram", "tiktok", "youtube"], ["a"]), [])

    def test_null_caption_is_none_on_purpose(self):
        with tempfile.TemporaryDirectory() as tmp:
            touch(os.path.join(tmp, "ig.txt"), "Supplied")
            post = {"caption": {"instagram": "ig.txt", "tiktok": None, "youtube": "ig.txt"}, "dm": None}
            c, vids = self.setup_out(tmp, ["a"], post)
            found = verify_exports.find_config(vids[("tiktok", "a")])
            self.assertIsNotNone(found)
            self.assertEqual(verify_exports.caption_info(vids[("tiktok", "a")], LIMITS, found)["status"], "omitted")
            self.assertEqual(verify_exports.caption_info(vids[("instagram", "a")], LIMITS, found)["status"], "missing")

    def test_two_captions_in_one_app_folder_are_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = touch(os.path.join(tmp, "out", "tiktok", "clip-tiktok.mp4"))
            touch(os.path.join(tmp, "out", "tiktok", "clip-tiktok-caption.txt"), "One")
            stray = touch(os.path.join(tmp, "out", "tiktok", "old-tiktok-caption.txt"), "Two")
            info = verify_exports.caption_info(mp4, LIMITS)
            self.assertEqual((info["status"], info["others"]), ("on file", [stray]))

    def test_numbers_and_url_fragments_are_not_hashtags(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = touch(os.path.join(tmp, "c.txt"), "Top tip #1 of 3, see example.com/#setup and page#2\n#one #two #three #four")
            self.assertEqual(verify_exports.check_caption(cap, "instagram", LIMITS)["hashtags"], 4)


@unittest.skipUnless(_browser_ready(), "needs playwright, Google Chrome and ffmpeg")
class ExportEndsWithCaptions(unittest.TestCase):
    def export(self, tmp, post=None):
        cfg = json.load(open(os.path.join(HERE, "fixture", "app-export.json")))
        cfg.update(root=REPO, out=os.path.join(tmp, "out"), variants={"main": {"query": ""}})
        if post:
            cfg["post"] = post
        path = os.path.join(tmp, "app-export.json")
        json.dump(cfg, open(path, "w"))
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "export.py"), "--config", path, "--no-review"],
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_no_caption_supplied(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = self.export(tmp)
            self.assertEqual(out.count("MISSING"), 3, out)

    def test_supplied_caption_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = touch(os.path.join(tmp, "caption.txt"), "The supplied caption.\n#one\n")
            out = self.export(tmp, post={"caption": src, "dm": None})
            for app in ("instagram", "tiktok", "youtube"):
                dst = os.path.join(tmp, "out", app, f"fixture-{app}-caption.txt")
                self.assertEqual(open(dst).read(), "The supplied caption.\n#one\n")
            self.assertEqual(out.count("copied from the path in app-export.json"), 3, out)


if __name__ == "__main__":
    unittest.main()
