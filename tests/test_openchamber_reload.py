"""A route edit must wait for active OpenChamber work before restarting it."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway import openchamber_reload as reload


class OpenChamberReloadTests(unittest.TestCase):
    def test_pending_refresh_waits_for_active_sessions_then_restarts(self):
        with tempfile.TemporaryDirectory() as directory:
            pending = Path(directory) / "pending.txt"
            pending.write_text("revision-1", encoding="ascii")
            error = Path(directory) / "error.txt"
            lab = Path(directory) / "lab"
            with patch.object(reload, "PENDING", pending), patch.object(reload, "ERROR", error), \
                 patch.object(reload, "_installed_lab", return_value=lab), \
                 patch.object(reload, "_running", return_value=True), \
                 patch.object(reload, "_active_sessions", side_effect=[True, False, False]), \
                 patch.object(reload, "_restart") as restart:
                self.assertEqual(reload.apply_pending(), "waiting-for-idle")
                restart.assert_not_called()
                self.assertTrue(pending.is_file())
                self.assertEqual(reload.apply_pending(), "restarted")
                restart.assert_called_once_with(lab)
                self.assertFalse(pending.exists())


if __name__ == "__main__":
    unittest.main()
