"""Per-tab document state: saved snapshot, dirty flag, and undo/redo history.

WHY. The editor has three independent documents -- the variant, the pattern and a material FGM --
and nothing tracked whether any of them held unsaved work. Open, New, pattern Clear and closing the
window all threw edits away silently.

TWO SNAPSHOTS, on purpose:

    state()   everything undo must restore (for the pattern tab that includes which slots were
              edited and the raw originals, or an undo past a save would restore the wrong floats)
    key()     what a save would WRITE. Dirty means key() differs from the last saved key().

"Dirty" is therefore a property of the data, never of signals: displaying a document, switching
tabs, refreshing a preview or rounding a value into an 8-bit widget does not change key(), so it
cannot mark a document modified.

UNDO GROUPING. `record(label, merge=token)` merges into the previous step while `token` stays the
same, which is how one slider drag becomes one undo step; `seal()` ends the gesture. History is
cleared by `replaced()` (a different document was loaded), never by a save or a preview refresh.
"""
from PyQt5 import QtCore, QtWidgets

SAVE, DISCARD, CANCEL = "save", "discard", "cancel"


class _Step(QtWidgets.QUndoCommand):
    def __init__(self, doc, label, before, after, merge):
        super().__init__(label)
        self.doc, self.before, self.after, self.merge = doc, before, after, merge
        self._first = True

    def id(self):
        return 1 if self.merge is not None else -1

    def mergeWith(self, other):
        if self.merge is None or other.merge != self.merge or self.doc._sealed_after is self:
            return False
        self.after = other.after
        return True

    def redo(self):
        if self._first:               # QUndoStack.push calls redo(); the edit already happened
            self._first = False
            return
        self.doc._apply(self.after)

    def undo(self):
        self.doc._apply(self.before)


class DocumentState(QtCore.QObject):
    """Dirty tracking and undo history for one editable document.

    `state_fn()` / `restore_fn(state)` capture and restore the full editable state.
    `key_fn()` returns what a save would write (defaults to `state_fn`).
    `pending_fn()` returns True when the UI holds input not yet committed to the model.
    """

    changed = QtCore.pyqtSignal()

    def __init__(self, name, state_fn, restore_fn, key_fn=None, pending_fn=None, parent=None):
        super().__init__(parent)
        self.name = name
        self._state_fn, self._restore_fn = state_fn, restore_fn
        self._key_fn = key_fn or state_fn
        self._pending_fn = pending_fn
        self.stack = QtWidgets.QUndoStack(self)
        # A bound, guarded slot -- not a lambda. The stack emits indexChanged while it is being
        # destroyed at shutdown, after this wrapper is gone; an exception in a slot makes PyQt
        # abort the process (exit 127, no output), which is what a lambda here did.
        self.stack.indexChanged.connect(self._on_index)
        self._applying = False
        self._sealed_after = None
        self._saved_key = self._key_fn()
        self._last = self._state_fn()

    def _on_index(self, _index):
        try:
            self.changed.emit()
        except RuntimeError:
            pass                          # emitted during teardown

    # -- state --------------------------------------------------------------------------------
    def is_dirty(self):
        if self._pending_fn is not None and self._pending_fn():
            return True
        return self._key_fn() != self._saved_key

    def mark_saved(self):
        """The file now holds the current data. History is kept."""
        self._saved_key = self._key_fn()
        self._last = self._state_fn()
        self.changed.emit()

    def replaced(self):
        """A different document was loaded: new baseline, empty history."""
        self.stack.clear()
        self._sealed_after = None
        self._saved_key = self._key_fn()
        self._last = self._state_fn()
        self.changed.emit()

    # -- edits --------------------------------------------------------------------------------
    def record(self, label, merge=None):
        """Call AFTER an edit has been applied to the model. No-op if nothing actually changed."""
        if self._applying:
            return
        after = self._state_fn()
        if after == self._last:
            self.changed.emit()          # e.g. pending text changed; dirty may still move
            return
        step = _Step(self, label, self._last, after, merge)
        self._last = after
        self.stack.push(step)
        self.changed.emit()

    def seal(self):
        """End the current gesture: the next record() starts a new undo step."""
        self._sealed_after = self.stack.command(self.stack.count() - 1) if self.stack.count() else None

    def undo(self):
        self.seal()
        self.stack.undo()

    def redo(self):
        self.seal()
        self.stack.redo()

    def _apply(self, state):
        self._applying = True
        try:
            self._restore_fn(state)
        finally:
            self._applying = False
        self._last = self._state_fn()
        self.changed.emit()


def ask_save_discard_cancel(parent, doc_label):
    """Default prompt. Returns SAVE, DISCARD or CANCEL."""
    box = QtWidgets.QMessageBox(parent)
    box.setIcon(QtWidgets.QMessageBox.Warning)
    box.setWindowTitle("Unsaved changes")
    box.setText("%s has unsaved changes." % doc_label)
    box.setInformativeText("Save them first?")
    box.setStandardButtons(QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Discard |
                           QtWidgets.QMessageBox.Cancel)
    box.setDefaultButton(QtWidgets.QMessageBox.Save)
    answer = box.exec_()
    return {QtWidgets.QMessageBox.Save: SAVE,
            QtWidgets.QMessageBox.Discard: DISCARD}.get(answer, CANCEL)


def resolve_unsaved(docs, ask, parent=None):
    """Ask about each dirty document in turn. True if the pending operation may proceed.

    `docs` is [(DocumentState, label, save_callable)]. A save_callable returns True on success. A
    Cancel, or a save that fails or is itself cancelled, stops everything: nothing after it is
    asked and the caller must abandon the close/replacement.
    """
    for doc, label, save in docs:
        if doc is None or not doc.is_dirty():
            continue
        answer = ask(parent, label)
        if answer == CANCEL:
            return False
        if answer == SAVE and not save():
            return False
    return True
