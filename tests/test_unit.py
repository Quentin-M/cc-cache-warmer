import importlib.machinery
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

BIN_PATH = Path(__file__).resolve().parent.parent / "bin" / "harness-cache-warmer"
_loader = importlib.machinery.SourceFileLoader("harness_cache_warmer", str(BIN_PATH))
_spec = importlib.util.spec_from_loader("harness_cache_warmer", _loader)
hcw = importlib.util.module_from_spec(_spec)
_loader.exec_module(hcw)


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_env = os.environ.copy()
        for k in list(os.environ):
            if k.startswith(("HARNESS_CACHE_WARMER_", "CC_CACHE_WARMER_", "AGY_AUTO_COMPACT_")):
                os.environ.pop(k, None)
        self.cfg_file = Path(self.tmp.name) / "config.json"
        os.environ["HARNESS_CACHE_WARMER_CONFIG"] = str(self.cfg_file)
        os.environ["HARNESS_CACHE_WARMER_DATA"] = str(Path(self.tmp.name) / "data")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)
        self.tmp.cleanup()

    def test_defaults(self):
        cc = hcw.load_config("claude")
        self.assertEqual(cc["action"], "compact")
        self.assertEqual(cc["pings"], 3)
        self.assertEqual(cc["min_tokens"], 50_000)
        self.assertIsNone(cc["delay"])

        ag = hcw.load_config("agy")
        self.assertEqual(ag["action"], "compact")
        self.assertEqual(ag["pings"], 0)
        self.assertEqual(ag["min_tokens"], 200_000)
        self.assertEqual(ag["delay"], 1800)

    def test_config_file_top_level_and_per_harness(self):
        self.cfg_file.write_text(
            json.dumps(
                {
                    "action": "handoff",
                    "pings": 2,
                    "agy": {"action": "compact", "min_tokens": 150000},
                }
            ),
            encoding="utf-8",
        )
        cc = hcw.load_config("claude")
        self.assertEqual(cc["action"], "handoff")
        self.assertEqual(cc["pings"], 2)

        ag = hcw.load_config("agy")
        self.assertEqual(ag["action"], "compact")
        self.assertEqual(ag["pings"], 2)
        self.assertEqual(ag["min_tokens"], 150000)

    def test_env_overrides_config(self):
        self.cfg_file.write_text(json.dumps({"action": "compact", "pings": 1}), encoding="utf-8")
        os.environ["HARNESS_CACHE_WARMER_ACTION"] = "handoff"
        os.environ["CC_CACHE_WARMER_PINGS"] = "5"
        cc = hcw.load_config("claude")
        self.assertEqual(cc["action"], "handoff")
        self.assertEqual(cc["pings"], 5)

    def test_invalid_action_falls_back_to_compact(self):
        self.cfg_file.write_text(json.dumps({"action": "explode"}), encoding="utf-8")
        cc = hcw.load_config("claude", "S1")
        self.assertEqual(cc["action"], "compact")


class ScreenParsingTest(unittest.TestCase):
    def test_idle_agy_screen(self):
        s_idle = "\n".join(
            [
                "● Done.",
                "─" * 40,
                "> ",
                "─" * 40,
                "repo (main) │ auto │ Neon (H) │ ░░░░░░ 8%",
            ]
        )
        box, busy = hcw.parse_input_box(s_idle)
        self.assertEqual(box, [""])
        self.assertFalse(busy)
        self.assertEqual(hcw.input_text_from_box(box), "")

    def test_agy_bg_bar_and_spinner(self):
        s_bg_busy = "\n".join(
            [
                "⣟  Running command... 3s",
                "└ Tip: Use @ to mention files",
                "─" * 40,
                ">",
                "─" * 40,
                "  ● [15:47:02] bun proxy.js running",
                "─" * 40,
                "repo (main) │ auto │ Neon (H)",
            ]
        )
        box, busy = hcw.parse_input_box(s_bg_busy)
        self.assertEqual(box, [""])
        self.assertTrue(busy)

    def test_draft_and_exact_match(self):
        s_draft = "\n".join(["● Done.", "─" * 40, "> hey can you check", "─" * 40])
        box, busy = hcw.parse_input_box(s_draft)
        self.assertEqual(box, ["hey can you check"])
        self.assertFalse(busy)
        self.assertTrue(hcw.input_text_from_box(box))

        self.assertTrue(hcw.box_holds_exact(["/compact"], "/compact"))
        self.assertFalse(hcw.box_holds_exact(["/compactx"], "/compact"))
        self.assertTrue(
            hcw.box_holds_exact(
                ["[cache-warmer] Keep-alive ping", "to hold the prompt cache."],
                "[cache-warmer] Keep-alive ping to hold the prompt cache.",
            )
        )
        self.assertFalse(
            hcw.box_holds_exact(
                ["[cache-warmer] Keep-alive ping", "extra"],
                "[cache-warmer] Keep-alive ping to hold the prompt cache.",
            )
        )

    def test_modal_returns_none(self):
        s_modal = "\n".join(["─" * 40, "Allow run_command?", "[1] Yes  [2] No", "─" * 40])
        box, _ = hcw.parse_input_box(s_modal)
        self.assertIsNone(box)


class AgyTranscriptAndStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.td = Path(self.tmp.name)
        self.old_env = os.environ.copy()
        os.environ["HARNESS_CACHE_WARMER_CONFIG"] = str(self.td / "missing-config.json")
        os.environ["HARNESS_CACHE_WARMER_DATA"] = str(self.td / "data")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old_env)
        self.tmp.cleanup()

    def test_checkpoint_resets_context_tokens(self):
        tpath = self.td / "transcript.jsonl"
        records = [
            {
                "step_index": 1,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-12-06T13:00:00Z",
                "content": "<USER_REQUEST>\nhi\n</USER_REQUEST>",
            },
            {
                "step_index": 2,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-06T13:00:10Z",
                "input_tokens": 2250,
                "cache_read_tokens": 253665,
            },
            {
                "step_index": 3,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-12-06T13:30:54Z",
                "content": "<USER_REQUEST>\n/compact\n</USER_REQUEST>",
            },
            {
                "step_index": 4,
                "source": "SYSTEM",
                "type": "CHECKPOINT",
                "created_at": "2026-12-06T13:31:40Z",
                "input_tokens": 2507,
                "cache_read_tokens": 254898,
            },
        ]
        tpath.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        self.assertEqual(hcw.agy_context_tokens(str(tpath)), 0)
        self.assertEqual(hcw.agy_last_activity(str(tpath)), hcw.parse_iso_epoch("2026-12-06T13:31:40Z"))

        records.append(
            {
                "step_index": 5,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-06T14:00:05Z",
                "input_tokens": 28814,
                "cache_read_tokens": 0,
            }
        )
        tpath.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        self.assertEqual(hcw.agy_context_tokens(str(tpath)), 28814)

    def test_pre_invocation_own_pending_vs_user_prompt(self):
        sdir = self.td / "session"
        sdir.mkdir()
        tpath = self.td / "t2.jsonl"
        records = [
            {
                "step_index": 1,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-12-06T13:00:00Z",
                "content": "<USER_REQUEST>\nhi\n</USER_REQUEST>",
            },
            {
                "step_index": 3,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-12-06T13:30:54Z",
                "content": "<USER_REQUEST>\n/compact\n</USER_REQUEST>",
            },
        ]
        tpath.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        (sdir / "last_user_step").write_text("1", encoding="utf-8")
        (sdir / "pending").write_text("/compact", encoding="utf-8")
        (sdir / "sent_at").write_text("2026-12-06T13:30:53Z", encoding="utf-8")
        (sdir / "pings").write_text("0", encoding="utf-8")
        fake_timer = sdir / "timer.999999"
        fake_timer.touch()

        hcw.on_agy_pre_invocation("test", sdir, {"conversationId": "test", "lastUserInput": "/compact"}, str(tpath))
        self.assertTrue(fake_timer.exists())
        self.assertFalse((sdir / "pending").exists())
        self.assertTrue((sdir / "quiet").exists())
        self.assertEqual(hcw.read_int_file(sdir / "pings", 0), 1)

        records.append(
            {
                "step_index": 4,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-12-06T14:00:00Z",
                "content": "<USER_REQUEST>\nfix it\n</USER_REQUEST>",
            }
        )
        tpath.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        (sdir / "handoff_pending").write_text("{}", encoding="utf-8")
        hcw.on_agy_pre_invocation("test", sdir, {"conversationId": "test", "lastUserInput": "fix it"}, str(tpath))
        self.assertFalse(fake_timer.exists())
        self.assertFalse((sdir / "handoff_pending").exists())
        self.assertEqual(hcw.read_int_file(sdir / "pings", -1), 0)

    def test_fresh_handoff_sentinel_verification(self):
        os.environ["HOME"] = str(self.td)
        pending_dir = self.td / ".claude" / "tmp" / "pending-handoffs"
        pending_dir.mkdir(parents=True)
        proj = self.td / "proj"
        (proj / ".tmp").mkdir(parents=True)
        handoff = proj / ".tmp" / "my-work.md"
        handoff.write_text("# Handoff — my work\n\nNext steps\n", encoding="utf-8")

        real_proj = os.path.realpath(str(proj))
        sentinel = pending_dir / f"{hcw.encode_cwd(real_proj)}.path"
        sentinel.write_text(str(handoff), encoding="utf-8")

        now = time.time()
        # Fresh sentinel passes
        found = hcw.find_fresh_handoff_sentinel(str(proj), now - 5)
        self.assertIsNotNone(found)
        self.assertEqual(found[1], str(handoff))

        # Stale sentinel (older than armed_since) is rejected
        os.utime(sentinel, (now - 60, now - 60))
        self.assertIsNone(hcw.find_fresh_handoff_sentinel(str(proj), now - 5))

        # Empty handoff file is rejected
        os.utime(sentinel, (now, now))
        handoff.write_text("   \n", encoding="utf-8")
        self.assertIsNone(hcw.find_fresh_handoff_sentinel(str(proj), now - 5))


if __name__ == "__main__":
    unittest.main()
