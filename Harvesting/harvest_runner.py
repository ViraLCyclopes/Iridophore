"""Run the harvesting CLI scripts as SUBPROCESSES and stream their output.

WHY NOT IMPORT THEM. Every script in this folder raises SystemExit as an ordinary user-facing
message -- "set JWE3_DINO_ROOTS", "the game is still running", "no matching .rdc captures". Inside
a GUI process SystemExit terminates the application, with no traceback and no dialog. The identical
pattern killed Blender twice through the Python bridge on 2026-08-01: `except Exception` does not
catch it, because SystemExit inherits BaseException.

Running them out-of-process also keeps the CLI authoritative, so the GUI and the command line can
never drift apart.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

#: Short name -> filename, so callers say run("harvest") rather than repeating paths.
SCRIPTS = {
    "plan": "gen_seedsweep_v2.py",
    "spawn": "spawn_list.py",
    "harvest": "harvest_blocks.py",
    "audit": "audit_captures.py",
    "restore": "restore_seedsweep_all.py",
    "review": os.path.join("..", "coeff_review.py"),
}


def script_path(name):
    """Absolute path for a short name in SCRIPTS; any other value is passed through unchanged."""
    return os.path.join(HERE, SCRIPTS[name]) if name in SCRIPTS else name


def run(script, args=(), on_line=None):
    """Run `script` with `args`. Returns (returncode, combined stdout+stderr).

    `on_line` is called with each line as it arrives, for a live log pane. stderr is merged into
    stdout so the log reads in the order the script actually produced it -- these scripts interleave
    progress and warnings, and separating the streams reorders them confusingly.
    """
    cmd = [sys.executable, script_path(script)] + [str(a) for a in args]
    proc = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1, encoding="utf-8", errors="replace")
    chunks = []
    for line in proc.stdout:
        chunks.append(line)
        if on_line is not None:
            on_line(line.rstrip("\r\n"))
    proc.stdout.close()
    return proc.wait(), "".join(chunks)


#: exit code reported for a job the user cancelled by killing it
CANCELLED = -2
#: jobs that must not be killed: cancelling them is REQUESTED and honoured at a safe boundary
CANCEL_AT_BOUNDARY = {"plan"}
#: jobs that are never cancelled: stopping a restore halfway is worse than letting it finish
NOT_CANCELLABLE = {"restore"}


def cancel_flag_path():
    import _hpaths
    return os.path.join(_hpaths.work_dir(), "cancel_install.flag")


try:
    from PyQt5 import QtCore
except ImportError:                   # the CLI and its tests do not need Qt
    QtCore = None

if QtCore is not None:
    class JobRunner(QtCore.QObject):
        """Run ONE harvesting script at a time without blocking the UI.

        `run()` above reads the child's output on the calling thread, so a multi-gigabyte scan froze
        the window for its whole duration, with no way to stop it. This streams lines as they
        arrive (`line`), refuses a second job while one runs, and cancels:

          * harvest / audit / spawn -- killed. Harvesting commits only after a complete scan and
            its per-capture records stay pending, so a kill loses no saved data;
          * plan (an install) -- a flag file the backend polls between families and before
            deployment; once deployment has begun the request is ignored and it runs to the end;
          * restore -- not cancellable.
        """

        line = QtCore.pyqtSignal(str)
        started = QtCore.pyqtSignal(str)
        finished = QtCore.pyqtSignal(str, int)

        def __init__(self, parent=None, flag_path=None):
            super().__init__(parent)
            self.proc = None
            self.name = None
            self.args = ()
            self._buffer = ""
            self._on_done = None
            self._killed = False
            self.flag_path = flag_path or cancel_flag_path()

        def busy(self):
            return self.proc is not None

        def start(self, script, args=(), on_done=None):
            """Start `script` (a SCRIPTS name or a path). False if a job is already running."""
            if self.busy():
                return False
            if os.path.exists(self.flag_path):
                os.unlink(self.flag_path)             # a stale request must not cancel a new job
            proc = QtCore.QProcess(self)
            proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
            proc.setWorkingDirectory(HERE)
            env = QtCore.QProcessEnvironment.systemEnvironment()
            env.insert("PYTHONUNBUFFERED", "1")        # progress lines must arrive as printed
            env.insert("JWE3_SWEEP_CANCEL_FILE", self.flag_path)
            proc.setProcessEnvironment(env)
            proc.readyReadStandardOutput.connect(self._read)
            proc.finished.connect(self._done)
            proc.errorOccurred.connect(self._error)
            self.proc, self.name, self.args = proc, script, tuple(str(a) for a in args)
            self._buffer, self._on_done, self._killed = "", on_done, False
            self.started.emit(script)
            proc.start(sys.executable, [script_path(script)] + list(self.args))
            return True

        def cancel(self):
            """Cancel the running job the safe way for its kind. Returns what happened, for the log."""
            if not self.busy():
                return "nothing is running"
            if self.name in NOT_CANCELLABLE:
                return "%s cannot be cancelled safely - let it finish" % self.name
            installing = self.name in CANCEL_AT_BOUNDARY and not {"--selftest", "--plan-only",
                                                                   "--restore"} & set(self.args)
            if installing:
                with open(self.flag_path, "w", encoding="utf-8") as fh:
                    fh.write("cancel")
                return ("cancel requested: the install stops before it changes any game file; "
                        "if deployment has already begun it finishes")
            self._killed = True
            self.proc.kill()
            return "%s cancelled" % self.name

        def wait(self, msecs=30000):
            """Block until the job ends (tests and shutdown only). True if it finished."""
            if not self.busy():
                return True
            loop = QtCore.QEventLoop()
            self.finished.connect(loop.quit)
            QtCore.QTimer.singleShot(msecs, loop.quit)
            if self.busy():
                loop.exec_()
            return not self.busy()

        def _read(self):
            data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", errors="replace")
            self._buffer += data.replace("\r\n", "\n")
            *lines, self._buffer = self._buffer.split("\n")
            for text in lines:
                self.line.emit(text)

        def _error(self, err):
            if err == QtCore.QProcess.FailedToStart and self.proc is not None:
                self.line.emit("could not start %s: %s" % (self.name, self.proc.errorString()))
                self._finish(-1)

        def _done(self, code, status):
            if self.proc is None:
                return
            self._read()
            if self._buffer:
                self.line.emit(self._buffer)
                self._buffer = ""
            if self._killed:
                code = CANCELLED
            elif status != QtCore.QProcess.NormalExit:
                code = -1
            self._finish(code)

        def _finish(self, code):
            name, on_done = self.name, self._on_done
            proc, self.proc, self.name, self._on_done = self.proc, None, None, None
            if proc is not None:
                proc.deleteLater()
            if os.path.exists(self.flag_path):
                os.unlink(self.flag_path)
            self.finished.emit(name, code)
            if on_done is not None:
                on_done(code)


def selftest():
    import tempfile
    import textwrap

    # A script that prints, then exits non-zero via SystemExit -- exactly how every script in this
    # folder reports a user error ("set JWE3_DINO_ROOTS", "no matching .rdc captures"). Importing
    # one of those into a GUI process TERMINATES it, with no traceback and no dialog. Run as a
    # subprocess it must simply come back as a return code and some text.
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "boom.py")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent("""
                print("working")
                raise SystemExit("no capture folder at C:/nope")
            """))
        lines = []
        code, out = run(p, on_line=lines.append)
        assert code != 0, code
        assert "working" in out, out
        assert "no capture folder" in out, out
        assert any("working" in l for l in lines), lines

        # a clean exit comes back as 0
        ok = os.path.join(td, "fine.py")
        with open(ok, "w", encoding="utf-8") as fh:
            fh.write("print('all good')\n")
        code, out = run(ok)
        assert code == 0, (code, out)
        assert "all good" in out, out

    # every short name must point at a file that actually exists
    for name in SCRIPTS:
        assert os.path.isfile(script_path(name)), (name, script_path(name))
    print("selftest ok")


if __name__ == "__main__":
    selftest()
