"""A guided UI for harvesting JWE3 palette seeds.

Renders `harvest_state` and calls `harvest_runner`. Holds NO workflow logic of its own: every
decision about what comes next lives in harvest_state, where it is tested without a window.

    python harvest_gui.py              -> the window
    python harvest_gui.py --selftest   -> headless construction check
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from PyQt5 import QtWidgets  # noqa: E402

import harvest_runner  # noqa: E402
import harvest_state  # noqa: E402


def _default_confirm(parent, title, text):
    return QtWidgets.QMessageBox.question(
        parent, title, text,
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No) == QtWidgets.QMessageBox.Yes


class HarvestWindow(QtWidgets.QWidget):
    """The whole UI.

    `confirm` is injected so selftests never reach a modal dialog: a QMessageBox opened from a
    headless test path kills the process silently (exit 5, no output).
    """

    def __init__(self, confirm=None, pick_file=None, parent=None):
        super(HarvestWindow, self).__init__(parent)
        self._confirm = confirm or (lambda title, text: _default_confirm(self, title, text))
        self._pick_file = pick_file or (lambda title, folder: QtWidgets.QFileDialog.getOpenFileName(
            self, title, folder, "RenderDoc captures (*.rdc)")[0])
        self.state = None
        self.setWindowTitle("JWE3 Seed Harvesting")
        self.resize(780, 600)

        outer = QtWidgets.QVBoxLayout(self)

        # --- coverage
        self.coverage_label = QtWidgets.QLabel()
        self.coverage_bar = QtWidgets.QProgressBar()
        self.coverage_bar.setMaximum(harvest_state.coeff_store.TOTAL_SEEDS)
        outer.addWidget(self.coverage_label)
        outer.addWidget(self.coverage_bar)

        # --- the modified-game banner. THE safety feature: visible in every state where the
        #     player's game files are modified, with restore always one click away.
        self.banner = QtWidgets.QFrame()
        self.banner.setStyleSheet(
            "QFrame { background: #7a1b1b; border-radius: 4px; }"
            "QLabel { color: white; font-weight: bold; }")
        blay = QtWidgets.QHBoxLayout(self.banner)
        self.banner_label = QtWidgets.QLabel()
        self.restore_button = QtWidgets.QPushButton("Restore game files")
        blay.addWidget(self.banner_label, 1)
        blay.addWidget(self.restore_button)
        outer.addWidget(self.banner)

        # --- the one card that changes with next_action
        self.card_title = QtWidgets.QLabel()
        self.card_title.setStyleSheet("font-size: 15px; font-weight: bold;")
        self.card_body = QtWidgets.QLabel()
        self.card_body.setWordWrap(True)
        self.card_button = QtWidgets.QPushButton()
        outer.addWidget(self.card_title)
        outer.addWidget(self.card_body)
        outer.addWidget(self.card_button)

        # --- always-available action bar.
        # The card says what to do NEXT; this lets someone who already knows go straight to any
        # step. A guided-only UI is patronising to the person who just wants to harvest, and it is
        # also what makes the first-run baseline safe: if we guessed wrong about existing captures
        # being harvested, Harvest is still right here.
        bar = QtWidgets.QGroupBox("Go to")
        blay2 = QtWidgets.QHBoxLayout(bar)
        self.action_buttons = {}
        A = harvest_state.Action
        for action, label in ((A.CONFIGURE, "Settings"), (A.PLAN_SWEEP, "Prepare sweep"),
                              (A.SPAWN_AND_CAPTURE, "Spawn list"), (A.HARVEST, "Harvest"),
                              (A.RESTORE, "Restore")):
            b = QtWidgets.QPushButton(label)
            b.clicked.connect(lambda _checked=False, a=action: self.run_action(a))
            blay2.addWidget(b)
            self.action_buttons[action] = b
        # Not keyed by Action: this is a variation on Harvest, not a workflow state of its own.
        self.harvest_one_button = QtWidgets.QPushButton("Harvest one...")
        self.harvest_one_button.setToolTip(
            "Scan a single .rdc instead of the whole folder. Much faster when you have gigabytes "
            "of old captures and only want the one you just took.")
        self.harvest_one_button.clicked.connect(self.do_harvest_one)
        blay2.addWidget(self.harvest_one_button)
        self.bind_sweep_button = QtWidgets.QPushButton("Associate sweep...")
        self.bind_sweep_button.setToolTip(
            "Associate a capture with the seedsweep_seeds.json used when it was captured. "
            "Do not use a newer sweep's table for an older capture.")
        self.bind_sweep_button.clicked.connect(self.do_bind_sweep)
        blay2.addWidget(self.bind_sweep_button)
        # Read-only: lists quarantined seeds and audits the tables for contradictions nobody has
        # flagged. Deciding one stays a deliberate command with a written reason (coeff_review.py).
        self.review_button = QtWidgets.QPushButton("Review conflicts")
        self.review_button.setToolTip(
            "List quarantined seeds with the evidence for each, and check the tables for "
            "contradictions that were never quarantined. Changes nothing.")
        self.review_button.clicked.connect(self.do_review)
        blay2.addWidget(self.review_button)
        outer.addWidget(bar)
        outer.addStretch(1)

        # --- running job: output streams into the log; the window stays responsive
        jobrow = QtWidgets.QHBoxLayout()
        self.job_label = QtWidgets.QLabel("")
        self.job_bar = QtWidgets.QProgressBar()
        self.job_bar.setRange(0, 0)                 # busy indicator: the scripts print progress
        self.cancel_button = QtWidgets.QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.on_cancel)
        jobrow.addWidget(self.job_label)
        jobrow.addWidget(self.job_bar, 1)
        jobrow.addWidget(self.cancel_button)
        self.job_row = QtWidgets.QWidget()
        self.job_row.setLayout(jobrow)
        self.job_row.setVisible(False)
        outer.addWidget(self.job_row)

        # --- log
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        outer.addWidget(self.log, 1)

        self.jobs = harvest_runner.JobRunner(self)
        self.jobs.line.connect(self.append_log)
        self.jobs.started.connect(lambda _name: self._set_busy(True))
        self.jobs.finished.connect(lambda _name, _code: self._set_busy(False))

        self.restore_button.clicked.connect(self.on_restore)
        self.card_button.clicked.connect(self.on_card_action)

    # ---------------------------------------------------------------- rendering
    def refresh(self):
        """Re-derive everything from disk. Cheap, and the only way state ever changes."""
        self.state = harvest_state.detect()
        have, total = self.state.coverage
        self.coverage_bar.setMaximum(total)
        self.coverage_bar.setValue(have)
        self.coverage_label.setText(
            "Coverage: %d / %d seeds - %d to go" % (have, total, len(self.state.missing_seeds)))

        self.banner.setVisible(self.state.game_modified)
        self.restore_button.setEnabled(self.state.game_modified)
        self.banner_label.setText(
            "YOUR GAME FILES ARE MODIFIED - %d backup%s held"
            % (self.state.backup_count, "" if self.state.backup_count == 1 else "s"))

        title, body, button = self.card_for(self.state.next_action)
        self.card_title.setText(title)
        self.card_body.setText(body)
        self.card_button.setText(button or "")
        self.card_button.setVisible(button is not None)

        for action, (enabled, why) in self.action_availability().items():
            b = self.action_buttons.get(action)
            if b is not None:
                b.setEnabled(enabled)
                b.setToolTip("" if enabled else why)
        self._set_busy(self.jobs.busy())

        # Say plainly what was assumed about captures that were already on disk, rather than
        # silently ignoring them.
        if self.state.first_run and self.state.captures:
            self.append_log(
                "%d capture(s) in %s have no harvest record, so they are treated as NOT scanned. "
                "Harvest scans them; already-held results are simply matched again."
                % (len(self.state.captures), harvest_state.captures_dir()))
        if self.state.outdated_captures:
            self.append_log(
                "%d capture(s) were scanned by an older scanner, fingerprint table or sweep "
                "association. Their results are kept; rescan them with `harvest_blocks.py --rescan`."
                % len(self.state.outdated_captures))

    def card_for(self, action):
        """(title, body, button label) for a state. Pure -- touches no widgets, so it is testable.

        `button` is None only for DONE, where there is nothing left to do.
        """
        A = harvest_state.Action
        st = self.state
        if action == A.CONFIGURE:
            return ("Set up first",
                    "\n".join(st.blockers) if st and st.blockers
                    else "Point the tool at your game folder and your RenderDoc capture folder.",
                    "Open settings")
        if action == A.PLAN_SWEEP:
            n = len(st.missing_seeds) if st else 0
            return ("Ready to prepare a sweep",
                    "%d seeds still need harvesting.\n\nPreparing a sweep MODIFIES game OVL files. "
                    "The originals are backed up first and you can restore at any time." % n,
                    "Validate plan")
        if action == A.SPAWN_AND_CAPTURE:
            return ("Spawn these animals, then capture",
                    "Load the game and get one of each listed animal on screen together, then take "
                    "a RenderDoc capture. New .rdc files are picked up automatically.",
                    "Open spawn list")
        if action == A.HARVEST:
            n = len(st.new_captures) if st else 0
            return ("%d new capture%s ready" % (n, "" if n == 1 else "s"),
                    "Scan the captures and merge any new coefficients into your table.",
                    "Harvest coefficients")
        if action == A.RESTORE:
            return ("Restore your game",
                    "Harvesting is done for this pass. Your game files are still modified - restore "
                    "them before playing normally.\n\nYou can run another capture session against "
                    "this same sweep first if you want more blocks.",
                    "Restore game files")
        return ("Nothing to do",
                "Every seed has been harvested. Coverage is complete.",
                None)

    def append_log(self, line):
        self.log.appendPlainText(line)

    # ---------------------------------------------------------------- actions
    # ---------------------------------------------------------------- jobs
    def _set_busy(self, busy):
        """While a job runs every action that starts another one is locked, and Cancel is shown."""
        self.job_row.setVisible(busy)
        if busy:
            self.job_label.setText("running: %s" % (self.jobs.name or ""))
            self.cancel_button.setEnabled(self.jobs.name not in harvest_runner.NOT_CANCELLABLE)
        for b in list(self.action_buttons.values()) + [self.card_button, self.harvest_one_button,
                                                      self.bind_sweep_button, self.restore_button,
                                                      self.review_button]:
            if busy:
                b.setEnabled(False)
        if not busy and self.state is not None:
            for action, (enabled, _why) in self.action_availability().items():
                if action in self.action_buttons:
                    self.action_buttons[action].setEnabled(enabled)
            self.card_button.setEnabled(True)
            self.harvest_one_button.setEnabled(True)
            self.bind_sweep_button.setEnabled(True)
            self.review_button.setEnabled(True)
            self.restore_button.setEnabled(self.state.game_modified)

    def _start(self, script, args=(), on_done=None):
        if not self.jobs.start(script, args, on_done):
            self.append_log("another job is still running - wait for it or press Cancel")
            return False
        return True

    def on_cancel(self):
        self.append_log(self.jobs.cancel())

    def on_restore(self):
        if not self._confirm("Restore game files",
                             "Restore the sweep's changes to your game files?\n\n"
                             "Files changed since the sweep (a game update, another mod) are "
                             "reported and left alone."):
            return

        def done(code):
            self.append_log("restore finished with code %d%s" % (
                code, " - some files are UNRESOLVED, see above" if code == 5 else ""))
            self.refresh()
        self._start("restore", ["--apply"], done)

    def on_card_action(self):
        """Run whatever the current card offers."""
        self.run_action(self.state.next_action)

    def run_action(self, action):
        """Run one step by name, from the card or the action bar. Dispatch lives in HANDLERS so a
        missing state is a visible failure in the selftest, not a button that does nothing."""
        handler = self.HANDLERS.get(action)
        if handler is not None:
            handler(self)

    def action_availability(self):
        """{action: (enabled, why_not)} for the action bar. Pure, so it is testable.

        Disabled buttons keep their reason in a tooltip: a greyed-out control with no explanation
        is worse than no control at all -- the user cannot tell whether it is broken or blocked.
        """
        st = self.state
        out = {}
        A = harvest_state.Action
        out[A.CONFIGURE] = (True, "")
        reasons = harvest_state.install_blockers()
        out[A.PLAN_SWEEP] = (not reasons, "\n".join(reasons))
        out[A.SPAWN_AND_CAPTURE] = (
            bool(st.swept_seeds),
            "No sweep is staged, so there is no spawn list yet.")
        out[A.HARVEST] = (
            bool(st.captures),
            "No .rdc captures in %s" % (harvest_state.captures_dir() or "(capture folder not set)"))
        out[A.RESTORE] = (
            st.game_modified,
            "Your game files are not modified, so there is nothing to restore.")
        return out

    def do_configure(self):
        setup = os.path.join(os.path.dirname(HERE), "setup_gui.py")
        self._start(setup, (), lambda _code: self.refresh())

    def do_plan(self):
        # Validate BEFORE offering to touch a single game file.
        reasons = harvest_state.install_blockers()
        if reasons:
            for r in reasons:
                self.append_log("BLOCKED: %s" % r)
            self._confirm("Cannot install a sweep", "\n\n".join(reasons))
            return
        self._start("plan", ["--selftest"], self._plan_validated)

    def _plan_validated(self, code):
        if code != 0:
            self.append_log("plan validation failed (%d) - nothing was installed" % code)
            return
        if not self._confirm(
                "Install sweep",
                "The plan validated. Installing MODIFIES your game's OVL files.\n\n"
                "Every file of every target is backed up and the edits are verified on staged "
                "copies first; you can restore at any time.\n\nInstall now?"):
            return
        self._start("plan", [], self._plan_installed)

    def _plan_installed(self, code):
        messages = {0: "install finished", 3: "install REFUSED - nothing was changed",
                    4: "install FAILED - see above for what was rolled back",
                    6: "install cancelled before any game file was changed"}
        self.append_log("%s (code %d)" % (messages.get(code, "install ended"), code))
        # Re-check from disk: the banner must reflect what the journal says, whatever happened.
        self.refresh()

    def do_review(self):
        def done(_code):
            self.append_log("To settle a seed: python coeff_review.py --show SEED, then "
                            "--resolve SEED --accept N[,N] --reason \"why\"")
        self._start("review", ["--audit"], done)

    def do_spawn(self):
        self._start("spawn", (), lambda _code: self.refresh())

    def do_harvest(self):
        self._start("harvest", (), self._harvest_done)

    def _harvest_done(self, code, name=None):
        # No timestamp: each capture's own ledger record says whether it was scanned and committed.
        label = name or "harvest"
        if code == 0:
            self.append_log("%s finished; per-capture results are listed above" % label)
        elif code == 3:
            self.append_log("Nothing to harvest: every capture is already scanned.")
        elif code == 2:
            self.append_log("Non-conflicting results saved. Conflicting seeds remain quarantined; "
                            "see gradient_coefficients.json.harvest-report.json.")
        elif code == harvest_runner.CANCELLED:
            self.append_log("%s cancelled - nothing was committed; the captures stay pending" % label)
        else:
            self.append_log("%s failed (%d) - nothing was committed; the captures stay pending"
                            % (label, code))
            if name is None:
                self.append_log("running audit to show what the captures actually contained...")
                self._start("audit", (), lambda _c: self.refresh())
                return
        self.refresh()

    def do_harvest_one(self):
        """Harvest a SINGLE capture. `harvest_blocks.py <substring>` already supports this.

        Records a result for THAT capture only (see capture_ledger); every other pending capture
        stays pending, so the card keeps offering Harvest for them.
        """
        folder = harvest_state.captures_dir() or ""
        path = self._pick_file("Choose a capture to harvest", folder)
        if not path:
            return
        name = os.path.basename(path)
        self.append_log("harvesting only %s ..." % name)
        self._start("harvest", [name, "--captures-dir", os.path.dirname(path)],
                    lambda code: self._harvest_done(code, name))

    def do_bind_sweep(self):
        path = self._pick_file("Choose the swept capture", harvest_state.captures_dir() or "")
        if not path:
            return
        table, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Choose the seed table used for THIS capture", "", "Seed tables (*.json)")
        if not table:
            return
        try:
            import harvest_integrity
            import _hpaths
            harvest_integrity.capture_mapping(path, _hpaths.work_dir(), table)
            self.append_log("Associated %s with %s; it can now be harvested." % (path, table))
        except Exception as exc:
            self.append_log("Association failed: %s" % exc)

    def export_harvest(self, path):
        """Write THIS user's own harvested rows to `path`. Returns how many were written.

        mine_only=True so a shared file carries what this person actually captured, rather than the
        shipped table echoed back -- otherwise merging two people's exports says nothing about who
        found what. `coeff_store.export` returns an int.
        """
        n = harvest_state.coeff_store.export(path, mine_only=True)
        self.append_log("exported %d row(s) to %s" % (n, path))
        return n

    def import_harvest(self, path):
        """Merge someone else's harvest file into this user's table. Returns rows ADDED.

        `coeff_store.merge` validates with the same rules as harvesting. Malformed rows are refused
        with a reason, and rows contradicting held measurements are quarantined, not overwritten --
        both are shown, because a file that merges 0 of 40 rows is a broken file, not an empty one.
        """
        try:
            res = harvest_state.coeff_store.merge(path)
        except Exception as exc:
            self.append_log("import of %s failed: %s" % (os.path.basename(path), exc))
            return 0
        self.append_log("merged %s: +%d new, %d total, %d rejected"
                        % (os.path.basename(path), res.added, res.total, res.rejected))
        for key, why in sorted(res.rejected_rows.items())[:20]:
            self.append_log("  rejected %s: %s" % (key, why))
        if res.conflicts:
            self.append_log("  QUARANTINED seeds %s: they contradict rows already held; nothing "
                            "was overwritten. Review them in the harvest report." % res.conflicts)
        self.refresh()
        return res.added

    #: next_action -> handler. Every action that offers a button must appear here.
    HANDLERS = {
        harvest_state.Action.CONFIGURE: do_configure,
        harvest_state.Action.PLAN_SWEEP: do_plan,
        harvest_state.Action.SPAWN_AND_CAPTURE: do_spawn,
        harvest_state.Action.HARVEST: do_harvest,
        harvest_state.Action.RESTORE: lambda self: self.on_restore(),
    }

    def closeEvent(self, event):
        """Never let this close with the game still modified, or a job running, without saying so."""
        if self.jobs.busy():
            if self.jobs.name in harvest_runner.CANCEL_AT_BOUNDARY | harvest_runner.NOT_CANCELLABLE:
                self._confirm("A job is still running",
                              "%s is still running and must not be interrupted. Wait for it "
                              "(or press Cancel for an install) and close afterwards." % self.jobs.name)
                event.ignore()
                return
            if not self._confirm("A job is still running",
                                 "%s is still running. Cancel it and quit?" % self.jobs.name):
                event.ignore()
                return
            self.jobs.cancel()
            self.jobs.wait(10000)
        st = self.state or harvest_state.detect()
        if st.game_modified and not self._confirm(
                "Game files still modified",
                "Your game files are STILL MODIFIED (%d backups held).\n\n"
                "Restore them before playing normally.\n\nQuit anyway?" % st.backup_count):
            event.ignore()
            return
        event.accept()


def main(argv=None):
    app = QtWidgets.QApplication(argv if argv is not None else sys.argv)
    w = HarvestWindow()
    w.refresh()
    w.show()
    return app.exec_()


def selftest():
    """Construct the window offscreen and check it reflects state. No dialogs, no event loop.

    QT_QPA_PLATFORM=offscreen has ZERO FONTS, so never assert on rendered text -- assert on widget
    properties instead. And a modal QMessageBox reached from here kills the process SILENTLY
    (exit 5, no output), which is why `confirm` is injectable and stubbed out below.
    """
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    picked = []
    w = HarvestWindow(confirm=lambda *a, **k: False,
                      pick_file=lambda title, folder: (picked.append((title, folder)), "")[1])
    w.refresh()

    # cancelling the single-capture picker must be a no-op, not a scan of everything
    w.do_harvest_one()
    assert picked, "harvest-one must ask which capture"
    assert w.harvest_one_button.isEnabled()

    assert w.coverage_bar.maximum() == 256, w.coverage_bar.maximum()
    # the banner and the restore button must track game_modified, whatever this machine's state is
    assert w.banner.isVisibleTo(w) == w.state.game_modified, (
        w.banner.isVisibleTo(w), w.state.game_modified)
    assert w.restore_button.isEnabled() == w.state.game_modified

    # every state must produce a usable card
    A = harvest_state.Action
    for action in (A.CONFIGURE, A.PLAN_SWEEP, A.SPAWN_AND_CAPTURE, A.HARVEST, A.RESTORE, A.DONE):
        title, body, button = w.card_for(action)
        assert title and body, (action, title, body)
        assert button is None or isinstance(button, str), (action, button)
    # DONE is the only state with nothing left to do
    assert w.card_for(A.DONE)[2] is None, w.card_for(A.DONE)
    assert w.card_for(A.RESTORE)[2] is not None

    # EVERY state that offers a button must have a handler, or the button silently does nothing.
    for action in (A.CONFIGURE, A.PLAN_SWEEP, A.SPAWN_AND_CAPTURE, A.HARVEST, A.RESTORE, A.DONE):
        has_button = w.card_for(action)[2] is not None
        assert has_button == (action in HarvestWindow.HANDLERS), (
            action, has_button, action in HarvestWindow.HANDLERS)

    # the action bar: every button must dispatch somewhere, and a disabled one must say why
    avail = w.action_availability()
    assert set(w.action_buttons) == set(avail), (set(w.action_buttons), set(avail))
    for action, (enabled, why) in avail.items():
        assert action in HarvestWindow.HANDLERS, action
        assert enabled or why, (action, enabled, why)
        assert w.action_buttons[action].isEnabled() == enabled, action
        if not enabled:
            assert w.action_buttons[action].toolTip(), action

    # export -> import round trip. Uses a temp table so the real one is never touched.
    #
    # JWE3_CONFIG_DIR alone did NOT do that: the coefficient table is located by JWE3_COEFFS (or
    # LOCALAPPDATA), so this used to export the user's real table and merge it back into itself.
    import tempfile
    old_cfg = os.environ.get("JWE3_CONFIG_DIR")
    old_coeffs = os.environ.get(harvest_state.coeff_store.ENV_COEFFS)
    scratch = tempfile.mkdtemp()
    os.environ["JWE3_CONFIG_DIR"] = scratch
    os.environ[harvest_state.coeff_store.ENV_COEFFS] = os.path.join(scratch, "coeffs.json")
    real_table = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                              "JWE3VariantTools", "gradient_coefficients.json")
    assert os.path.abspath(harvest_state.coeff_store.user_table()) != os.path.abspath(real_table)
    try:
        harvest_state._reset_caches()
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "my_harvest.json")
            n = w.export_harvest(out)
            assert isinstance(n, int) and n >= 0, n
            assert os.path.isfile(out), out
            added = w.import_harvest(out)
            assert isinstance(added, int) and added >= 0, added
    finally:
        for name, value in (("JWE3_CONFIG_DIR", old_cfg),
                            (harvest_state.coeff_store.ENV_COEFFS, old_coeffs)):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        harvest_state._reset_caches()
        harvest_state.coeff_store.rows(force=True)

    del w
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
