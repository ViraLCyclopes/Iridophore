"""Qt editor for DinosaurLayered_Layer and DinosaurLayered_Swatch_Opaque FGMs."""
import os
from PyQt5 import QtCore, QtWidgets

import document_state
from material_fgm import MaterialFgm, meaning


class MaterialFgmTab(QtWidgets.QWidget):
    changed = QtCore.pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = None
        #: () -> bool: may the open material be replaced? The window sets its unsaved-work prompt.
        self.confirm_replace = None
        layout = QtWidgets.QVBoxLayout(self)
        bar = QtWidgets.QHBoxLayout()
        self.open_button = QtWidgets.QPushButton("Open layer/swatch FGM...")
        self.save_button = QtWidgets.QPushButton("Save")
        self.save_as_button = QtWidgets.QPushButton("Save As...")
        self.save_button.setEnabled(False); self.save_as_button.setEnabled(False)
        bar.addWidget(self.open_button); bar.addWidget(self.save_button); bar.addWidget(self.save_as_button)
        bar.addStretch(1); layout.addLayout(bar)
        self.summary = QtWidgets.QLabel("Open a DinosaurLayered_Layer or DinosaurLayered_Swatch_Opaque .fgm")
        self.summary.setWordWrap(True); layout.addWidget(self.summary)
        self.attrs = QtWidgets.QTableWidget(0, 4)
        self.attrs.setHorizontalHeaderLabels(["Parameter", "Value", "Type", "Mapping"])
        self.attrs.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.attrs.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        self.attrs.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.Stretch)
        layout.addWidget(QtWidgets.QLabel("Attributes")); layout.addWidget(self.attrs, 2)
        self.textures = QtWidgets.QTableWidget(0, 4)
        self.textures.setHorizontalHeaderLabels(["Texture slot", "Dependency", "Array index", "Type"])
        self.textures.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        layout.addWidget(QtWidgets.QLabel("Texture references")); layout.addWidget(self.textures, 1)
        self.open_button.clicked.connect(self.open_dialog)
        self.save_button.clicked.connect(self.save)
        self.save_as_button.clicked.connect(self.save_as)
        self._change_timer = QtCore.QTimer(self)
        self._change_timer.setSingleShot(True)
        self._change_timer.setInterval(300)
        self._change_timer.timeout.connect(self._emit_changed)
        self.attrs.cellChanged.connect(lambda _r, c: self._queue_changed() if c == 1 else None)
        self.textures.cellChanged.connect(lambda _r, c: self._queue_changed() if c == 2 else None)
        # Dirty = committed values differ from the file, OR a cell holds text not yet committed
        # (including an invalid value waiting to be fixed): both would be lost by replacing it.
        self.doc = document_state.DocumentState(
            "material", self._doc_state, self._doc_restore, pending_fn=self._has_pending,
            parent=self)

    def _queue_changed(self):
        if self.model is not None:
            self._change_timer.start()
            self.doc.record("pending")          # only refreshes the modified marker

    def _emit_changed(self):
        try:
            self._commit()
        except Exception as e:
            self.summary.setText("Edit not applied: %s" % e)
            self.doc.changed.emit()
            return
        self.doc.record("material edit")
        self.changed.emit(self.model)

    # -- document state ---------------------------------------------------------------------
    def _doc_state(self):
        if self.model is None:
            return None
        return ([(a.name, a.value) for a in self.model.attributes()],
                [(t.name, t.array_index) for t in self.model.textures()])

    def _doc_restore(self, state):
        attributes, textures = state
        for name, value in attributes:
            self.model.set_attribute(name, value)
        for name, index in textures:
            self.model.set_texture_index(name, index)
        self._populate()
        self.changed.emit(self.model)

    def _cells(self):
        return ([(self.attrs.item(r, 0).text(), self.attrs.item(r, 1).text().strip())
                 for r in range(self.attrs.rowCount())],
                [(self.textures.item(r, 0).text(), self.textures.item(r, 2).text().strip())
                 for r in range(self.textures.rowCount())])

    def _has_pending(self):
        if self.model is None:
            return False
        attributes, textures = self._doc_state()
        return self._cells() != (attributes, [(n, str(i)) for n, i in textures])

    # -- load / show ------------------------------------------------------------------------
    def load_path(self, path):
        """Parse `path` FIRST, then show it. An unreadable file leaves the current document intact.

        A replacement: history is cleared. Callers that could discard edits ask first
        (`open_dialog` does; the window's Open routes through `confirm_replace`).
        """
        model = MaterialFgm.load(path)
        self.model = model
        self._populate()
        self.doc.replaced()
        return self.model

    def _populate(self):
        """Model -> tables, without touching history or the saved baseline."""
        aa, tt = self.model.attributes(), self.model.textures()
        self.attrs.blockSignals(True); self.textures.blockSignals(True)
        try:
            self.attrs.setRowCount(len(aa))
            for row, a in enumerate(aa):
                state, text = meaning(a.name)
                for col, value in enumerate((a.name, a.value, a.dtype, "%s — %s" % (state, text))):
                    item = QtWidgets.QTableWidgetItem(value)
                    if col != 1: item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
                    self.attrs.setItem(row, col, item)
            self.textures.setRowCount(len(tt))
            for row, t in enumerate(tt):
                for col, value in enumerate((t.name, t.dependency, str(t.array_index), t.dtype)):
                    item = QtWidgets.QTableWidgetItem(value)
                    if col != 2: item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
                    self.textures.setItem(row, col, item)
            self.summary.setText("%s — %s — %d attributes, %d texture slots" %
                                 (os.path.basename(self.model.path), self.model.shader, len(aa), len(tt)))
        finally:
            self.attrs.blockSignals(False); self.textures.blockSignals(False)
        self.save_button.setEnabled(True); self.save_as_button.setEnabled(True)

    def _commit(self):
        """Cells -> model, all or nothing (see MaterialFgm.apply_edits).

        Only cells whose text differs from the model are sent, so merely displaying a document never
        rewrites a value's spelling. An invalid cell raises and leaves both the model and the bad
        text in place, so it can be fixed.
        """
        current = {a.name: a.value for a in self.model.attributes()}
        attributes = []
        for row in range(self.attrs.rowCount()):
            name, text = self.attrs.item(row, 0).text(), self.attrs.item(row, 1).text()
            if text.strip() != current.get(name):
                attributes.append((name, text))
        indices = {t.name: str(t.array_index) for t in self.model.textures()}
        textures = []
        for row in range(self.textures.rowCount()):
            name, text = self.textures.item(row, 0).text(), self.textures.item(row, 2).text()
            if text.strip() != indices.get(name):
                textures.append((name, text))
        self.model.apply_edits(attributes, textures)

    # -- save -------------------------------------------------------------------------------
    def save(self):
        """Save over the document's own file. Returns True on success; errors are reported."""
        if not self.model:
            return False
        return self._save_to(self.model.path)

    def save_as(self, path=None):
        """Save to another file, built from the OPEN document. Returns True on success."""
        if not self.model:
            return False
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save material FGM", self.model.path,
                                                           "FGM files (*.fgm)")
            if not path:
                return False
            if not path.lower().endswith(".fgm"): path += ".fgm"
        return self._save_to(path)

    def _save_to(self, path):
        try:
            self._commit()
            self.doc.record("material edit")
            self.model.save(path)
        except Exception as e:
            self._report_error("Save failed", e)
            return False
        self._populate()
        self.doc.mark_saved()                 # history survives a save
        return True

    def _report_error(self, title, error):
        message = "%s: %s" % (type(error).__name__, error)
        self.summary.setText("%s — %s" % (title, message))
        QtWidgets.QMessageBox.critical(self, "Material FGM", "%s\n\n%s" % (title, message))

    def open_dialog(self):
        if self.confirm_replace is not None and not self.confirm_replace():
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open layer or swatch FGM", "",
                                                       "FGM files (*.fgm)")
        if path:
            try: self.load_path(path)
            except Exception as e: self._report_error("Open failed", e)
