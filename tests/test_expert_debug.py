"""The optional recorder must never run without a live viewer lease."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from gateway import expert_debug


class ExpertDebugLeaseTests(unittest.TestCase):
    def setUp(self):
        expert_debug._leases.clear()
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        replacement = patch.object(expert_debug, "_SUSPEND_DIR", Path(temporary.name))
        replacement.start()
        self.addCleanup(replacement.stop)

    def test_suspended_capture_cannot_be_renewed_by_browser(self):
        with patch.object(expert_debug, "_base", return_value="http://127.0.0.1:8412"), \
             patch.object(expert_debug, "_native", return_value={"mode": "off"}) as native:
            expert_debug.set_mode("treant", "viewer-first", "detailed")
            self.assertTrue(expert_debug.suspend("treant", True)["suspended"])
            paused = expert_debug.set_mode("treant", "viewer-first", "detailed")
            self.assertTrue(paused["suspended"])
            self.assertEqual(paused["mode"], "off")
            self.assertEqual(paused["viewers"], 0)
            self.assertEqual(native.call_args.args[2]["mode"], "off")
            self.assertFalse(expert_debug.suspend("treant", False)["suspended"])
            resumed = expert_debug.set_mode("treant", "viewer-first", "overview")
            self.assertEqual(resumed["mode"], "overview")

    def test_defaults_off_and_expires_independently(self):
        sent = []
        with patch.object(expert_debug, "_native", side_effect=lambda alias, path, body: sent.append(body) or body):
            first = expert_debug.set_mode("treant", "viewer-first", "overview")
            self.assertEqual(first["mode"], "overview")
            second = expert_debug.set_mode("treant", "viewer-second", "detailed")
            self.assertEqual(second["mode"], "detailed")
            closing = expert_debug.set_mode("treant", "viewer-second", "off")
            self.assertEqual(closing["mode"], "overview")
            finished = expert_debug.set_mode("treant", "viewer-first", "off")
            self.assertEqual(finished["mode"], "off")
        self.assertEqual([item["mode"] for item in sent],
                         ["overview", "detailed", "overview", "off"])

    def test_bad_viewer_and_mode_do_not_contact_runtime(self):
        with patch.object(expert_debug, "_native") as native:
            with self.assertRaises(ValueError):
                expert_debug.set_mode("treant", "short", "overview")
            with self.assertRaises(ValueError):
                expert_debug.set_mode("treant", "valid-viewer", "always")
            native.assert_not_called()

    def test_expired_viewers_no_longer_keep_capture_active(self):
        with patch.object(expert_debug, "_native", return_value={"mode": "off"}):
            expert_debug.set_mode("treant", "viewer-first", "overview")
        expert_debug._leases["treant"]["viewer-first"] = ("overview", 0)
        with patch.object(expert_debug, "_native", return_value={"mode": "off"}) as native:
            result = expert_debug.set_mode("treant", "viewer-second", "off")
        self.assertEqual(result["mode"], "off")
        self.assertEqual(native.call_args.args[2]["mode"], "off")

    def test_failed_renewal_preserves_previous_viewer_lease(self):
        with patch.object(expert_debug, "_native", return_value={"mode": "overview"}):
            expert_debug.set_mode("treant", "viewer-first", "overview")
        previous = expert_debug._leases["treant"]["viewer-first"]
        with patch.object(expert_debug, "_native", side_effect=RuntimeError("offline")):
            with self.assertRaises(RuntimeError):
                expert_debug.set_mode("treant", "viewer-first", "detailed")
        self.assertEqual(expert_debug._leases["treant"]["viewer-first"], previous)


if __name__ == "__main__":
    unittest.main()
