"""Phase 5 regressions: non-blocking harvest jobs -- streaming, no overlap, safe cancellation.

Real child processes (tiny Python scripts in a temp folder), a real Qt event loop, offscreen.

Run:  python -m unittest test_harvest_jobs -v
"""
import os
import tempfile
import textwrap
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtCore, QtWidgets  # noqa: E402

import harvest_runner as hr  # noqa: E402

_APP = []


def qapp():
    if not _APP:
        _APP.append(QtWidgets.QApplication.instance() or QtWidgets.QApplication([]))
    return _APP[0]


def pump(msecs):
    end = time.monotonic() + msecs / 1000.0
    while time.monotonic() < end:
        QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 20)
        time.sleep(0.01)


class Jobs(unittest.TestCase):
    def setUp(self):
        qapp()
        self._td = tempfile.TemporaryDirectory()
        self.td = self._td.name
        self.flag = os.path.join(self.td, "cancel.flag")
        self.runner = hr.JobRunner(flag_path=self.flag)
        self.lines, self.done = [], []
        self.runner.line.connect(self.lines.append)

    def tearDown(self):
        if self.runner.busy():
            self.runner._killed = True
            self.runner.proc.kill()
            self.runner.wait(5000)
        self._td.cleanup()

    def script(self, name, body):
        path = os.path.join(self.td, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(body))
        return path

    def test_streams_lines_and_refuses_overlap(self):
        slow = self.script("slow.py", """
            import time
            for i in range(3):
                print("step", i)
                time.sleep(0.4)
        """)
        self.assertTrue(self.runner.start(slow, (), self.done.append))
        self.assertFalse(self.runner.start(slow), "a second job must not start while one runs")
        pump(600)
        self.assertTrue(self.runner.busy())
        self.assertIn("step 0", self.lines, "output must arrive while the job is still running")
        self.assertTrue(self.runner.wait(10000))
        self.assertEqual(self.done, [0])
        self.assertEqual(self.lines, ["step 0", "step 1", "step 2"])

    def test_kill_cancel_reports_cancelled(self):
        forever = self.script("forever.py", """
            import time
            print("scanning", flush=True)
            time.sleep(60)
        """)
        self.runner.start(forever, (), self.done.append)
        pump(500)
        self.assertIn("cancelled", self.runner.cancel())
        self.assertTrue(self.runner.wait(10000))
        self.assertEqual(self.done, [hr.CANCELLED])

    def test_install_cancel_is_a_request_the_job_honours_not_a_kill(self):
        polling = self.script("install.py", """
            import os, sys, time
            flag = os.environ["JWE3_SWEEP_CANCEL_FILE"]
            for i in range(100):
                if os.path.exists(flag):
                    print("CANCELLED at a boundary", flush=True)
                    sys.exit(6)
                time.sleep(0.1)
        """)
        with mock.patch.dict(hr.SCRIPTS, {"plan": polling}):
            with mock.patch.object(hr, "script_path", side_effect=lambda n: polling if n == "plan" else n):
                self.runner.start("plan", (), self.done.append)
                pump(300)
                message = self.runner.cancel()
                self.assertIn("requested", message)
                self.assertFalse(self.runner._killed)
                self.assertTrue(self.runner.wait(10000))
        self.assertEqual(self.done, [6])
        self.assertIn("CANCELLED at a boundary", self.lines)
        self.assertFalse(os.path.exists(self.flag), "the request must not outlive its job")

    def test_restore_is_not_cancellable(self):
        quick = self.script("restore.py", "import time; time.sleep(0.5)\n")
        with mock.patch.object(hr, "script_path", side_effect=lambda n: quick):
            self.runner.start("restore", (), self.done.append)
            self.assertIn("cannot be cancelled", self.runner.cancel())
            self.assertTrue(self.runner.wait(10000))
        self.assertEqual(self.done, [0])


class Window(unittest.TestCase):
    def test_buttons_lock_while_a_job_runs(self):
        qapp()
        import harvest_gui
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"JWE3_CONFIG_DIR": td,
                                              "JWE3_COEFFS": os.path.join(td, "c.json")}):
                w = harvest_gui.HarvestWindow(confirm=lambda *a, **k: False,
                                              pick_file=lambda *a: "")
                w.jobs.flag_path = os.path.join(td, "flag")
                w.refresh()
                path = os.path.join(td, "job.py")
                with open(path, "w") as fh:
                    fh.write("import time; print('working', flush=True); time.sleep(1)\n")
                finished = []
                self.assertTrue(w._start(path, (), finished.append))
                self.assertTrue(w.job_row.isVisibleTo(w))
                self.assertFalse(w.card_button.isEnabled())
                self.assertFalse(w.harvest_one_button.isEnabled())
                self.assertFalse(any(b.isEnabled() for b in w.action_buttons.values()))
                self.assertFalse(w._start(path), "no second job from the window either")
                self.assertTrue(w.jobs.wait(10000))
                self.assertEqual(finished, [0])
                self.assertFalse(w.job_row.isVisibleTo(w))
                self.assertTrue(w.harvest_one_button.isEnabled())
                self.assertIn("working", w.log.toPlainText())
                w.deleteLater()


if __name__ == "__main__":
    unittest.main()
