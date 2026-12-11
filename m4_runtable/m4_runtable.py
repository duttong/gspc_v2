#!/usr/bin/env python3
"""M4 run table: scan what is connected to each SSV port, build the run
sequence, and save the GSPC task file and the MassHunter sequence.

  python m4_runtable.py [--config FILE] [--offline]
"""
import argparse
import copy
import json
import re
import sys
import traceback
from datetime import datetime, timedelta
from pathlib import Path

try:
    from PyQt5 import QtCore, QtGui, QtWidgets
    from PyQt5.QtCore import Qt
except ImportError:
    _msg = ("M4 Run Table needs PyQt5, which is not installed in this Python:\n"
            f"{sys.executable}\n\nInstall it with: conda install pyqt   (or: pip install PyQt5)")
    print(_msg, file=sys.stderr)
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, _msg, "M4 Run Table", 0x10)
    sys.exit(1)

import rt_config
import rt_gspc
from rt_model import (RunTable, SeqEntry, PortSample, parse_port_scan, write_outputs, run_id,
                      OK, WARN, BAD)

TEST_COLS = 9                   # test tracker: chips per row
TEST_NOT_RUN = "#e4e4e4"

PORTS_MIME = "application/x-m4rt-ports"
ROWS_MIME = "application/x-m4rt-rows"

STATUS_BG = {OK: "#d9f2d9", WARN: "#fff0c2", BAD: "#f8d0d0", "": None}
STATUS_MAX = 220                # characters in the status line; the rest on hover
KIND_BG = {"zero": "#eeeeee", "std": "#e3e8f4", "tank": "#d8ecf7", "flask": None, "pfp": "#f6ecd9"}
LABELS = ["", "Grav", "Ref", "Drift", "Arch", "Cal"]


# ---------------------------------------------------------------------------
class PortsModel(QtCore.QAbstractTableModel):
    COLS = ["Port", "Type", "Scanned", "Sample name", "Label", "Check"]
    C_PORT, C_TYPE, C_SCAN, C_NAME, C_LABEL, C_CHECK = range(6)

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.armed = None

    @property
    def rt(self):
        return self.win.rt

    def port_at(self, row):
        return sorted(self.rt.ports)[row]

    def row_of(self, port):
        return sorted(self.rt.ports).index(port)

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.rt.ports)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return len(self.COLS)

    def headerData(self, s, o, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and o == Qt.Horizontal:
            return self.COLS[s]
        return None

    def data(self, idx, role=Qt.DisplayRole):
        ps = self.rt.ports[self.port_at(idx.row())]
        c = idx.column()
        cfg = self.rt.cfg
        if role in (Qt.DisplayRole, Qt.EditRole):
            if c == self.C_PORT:
                return ps.port
            if c == self.C_TYPE:
                if ps.port == cfg["zero_port"]:
                    return "zero"
                if ps.port == cfg["std_port"]:
                    return "std"
                return {"tank": "tank", "flask": "flask", "pfp": "PFP"}[ps.kind]
            if c == self.C_SCAN:
                return ps.scanned
            if c == self.C_NAME:
                return ps.name
            if c == self.C_LABEL:
                return ps.label if ps.kind == "tank" else ""
            if c == self.C_CHECK:
                return ps.info
        if role == Qt.BackgroundRole:
            if ps.port == self.armed:
                return QtGui.QColor("#ffe066")
            if c == self.C_CHECK and not ps.empty:
                col = STATUS_BG.get(ps.status)
                return QtGui.QColor(col) if col else None
        if role == Qt.ToolTipRole:
            if c == self.C_CHECK:
                return ps.detail or ps.info or None
            if c == self.C_NAME and ps.kind == "pfp":
                return "\n".join(ps.pfp_names)
        if role == Qt.FontRole and c == self.C_PORT:
            f = QtGui.QFont()
            f.setBold(True)
            return f
        if role == Qt.TextAlignmentRole and c == self.C_PORT:
            return Qt.AlignCenter
        return None

    def flags(self, idx):
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled
        ps = self.rt.ports[self.port_at(idx.row())]
        c = idx.column()
        if c in (self.C_SCAN, self.C_NAME):
            f |= Qt.ItemIsEditable
        if c == self.C_LABEL and ps.kind == "tank" and ps.port not in (
                self.rt.cfg["zero_port"], self.rt.cfg["std_port"]):
            f |= Qt.ItemIsEditable
        if c == self.C_TYPE and ps.port in self.rt.cfg["pfp_ports"]:
            f |= Qt.ItemIsEditable
        return f

    def setData(self, idx, value, role=Qt.EditRole):
        if role != Qt.EditRole:
            return False
        port = self.port_at(idx.row())
        ps = self.rt.ports[port]
        c = idx.column()
        value = str(value).strip()
        if c == self.C_SCAN:
            if value != ps.scanned:
                self.win.assign(port, value)
            return True
        self.win.push_undo()
        if c == self.C_NAME:
            ps.name = value
            if value and ps.status != OK:
                ps.status, ps.info = WARN, "name typed by hand"
            if not value and not ps.scanned:
                ps.status, ps.info = "", ""
        elif c == self.C_LABEL:
            ps.label = value
        elif c == self.C_TYPE:
            kind = "pfp" if value.lower() == "pfp" else "flask"
            if kind != ps.kind:
                if ps.kind == "pfp":
                    self.rt.remove_pfp_rows(port)
                ps.kind = kind
                scanned = ps.scanned
                ps.clear()
                if scanned:
                    self.win.assign(port, scanned, undo=False)
        self.win.changed()
        return True

    def supportedDragActions(self):
        return Qt.CopyAction

    def mimeTypes(self):
        return [PORTS_MIME]

    def mimeData(self, idxs):
        ports = sorted({self.port_at(i.row()) for i in idxs})
        md = QtCore.QMimeData()
        md.setData(PORTS_MIME, json.dumps(ports).encode())
        return md


class ComboDelegate(QtWidgets.QStyledItemDelegate):
    def __init__(self, items_fn, editable=False, parent=None):
        super().__init__(parent)
        self.items_fn, self.editable = items_fn, editable

    def createEditor(self, parent, option, idx):
        cb = QtWidgets.QComboBox(parent)
        cb.setEditable(self.editable)
        cb.addItems(self.items_fn(idx))
        return cb

    def setEditorData(self, ed, idx):
        v = str(idx.data(Qt.EditRole) or "")
        i = ed.findText(v, Qt.MatchFixedString)
        if i >= 0:
            ed.setCurrentIndex(i)
        elif self.editable:
            ed.setEditText(v)

    def setModelData(self, ed, model, idx):
        model.setData(idx, ed.currentText())


# ---------------------------------------------------------------------------
class SeqModel(QtCore.QAbstractTableModel):
    COLS = ["#", "Port", "GSPC task", "Sample name", "Method", "Data file", "Start"]
    C_N, C_PORT, C_TASK, C_NAME, C_METHOD, C_FILE, C_START = range(7)

    def __init__(self, win):
        super().__init__()
        self.win = win
        self._cache = None

    @property
    def rt(self):
        return self.win.rt

    def refresh(self):
        self.beginResetModel()
        rt = self.rt
        self._cache = (rt.sample_names(), rt.data_files(self.win.run_id()),
                       rt.schedule(self.win.start_time()))
        self.endResetModel()

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.rt.sequence)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return len(self.COLS)

    def headerData(self, s, o, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and o == Qt.Horizontal:
            return self.COLS[s]
        return None

    def kind_of(self, e):
        cfg = self.rt.cfg
        if e.port == cfg["zero_port"]:
            return "zero"
        if e.port == cfg["std_port"]:
            return "std"
        if e.pfp_flask:
            return "pfp"
        return "tank" if self.rt.is_bracket(e.port) else self.rt.ports[e.port].kind

    def data(self, idx, role=Qt.DisplayRole):
        if self._cache is None or idx.row() >= len(self.rt.sequence):
            return None
        r, c = idx.row(), idx.column()
        e = self.rt.sequence[r]
        names, files, starts = self._cache
        if role in (Qt.DisplayRole, Qt.EditRole):
            return [r + 1, e.port, self.rt.gspc_task(e), names[r], e.method,
                    files[r], starts[r].strftime("%a %H:%M")][c]
        if role == Qt.BackgroundRole:
            col = KIND_BG.get(self.kind_of(e))
            return QtGui.QColor(col) if col else None
        if role == Qt.ForegroundRole:
            st = self.rt.entry_status(e)
            if c == self.C_NAME and st == BAD:
                return QtGui.QColor("#c00000")
            if c == self.C_METHOD and self.rt.is_scan(e):
                return QtGui.QColor("#7030a0")
        if role == Qt.TextAlignmentRole and c in (self.C_N, self.C_PORT):
            return Qt.AlignCenter
        return None

    def flags(self, idx):
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled
        if not idx.isValid():
            return f | Qt.ItemIsDropEnabled
        if idx.column() == self.C_METHOD:
            f |= Qt.ItemIsEditable
        return f

    def setData(self, idx, value, role=Qt.EditRole):
        if role != Qt.EditRole or idx.column() != self.C_METHOD:
            return False
        rows = self.win.selected_seq_rows()
        if idx.row() not in rows:
            rows = [idx.row()]
        self.win.push_undo()
        for r in rows:
            self.rt.sequence[r].method = str(value)
        self.win.changed()
        return True

    def supportedDropActions(self):
        return Qt.MoveAction | Qt.CopyAction

    def supportedDragActions(self):
        return Qt.MoveAction

    def mimeTypes(self):
        return [ROWS_MIME, PORTS_MIME]

    def mimeData(self, idxs):
        rows = sorted({i.row() for i in idxs})
        md = QtCore.QMimeData()
        md.setData(ROWS_MIME, json.dumps(rows).encode())
        return md

    def canDropMimeData(self, md, action, row, col, parent):
        return md.hasFormat(ROWS_MIME) or md.hasFormat(PORTS_MIME)

    def dropMimeData(self, md, action, row, col, parent):
        if row < 0:
            row = parent.row() if parent.isValid() else len(self.rt.sequence)
        if md.hasFormat(ROWS_MIME):
            rows = json.loads(bytes(md.data(ROWS_MIME)).decode())
            self.win.move_rows(rows, row)
        elif md.hasFormat(PORTS_MIME):
            ports = json.loads(bytes(md.data(PORTS_MIME)).decode())
            self.win.insert_ports(ports, row)
        # The move/insert is done here, so tell the view not to delete rows itself.
        return False


class SeqView(QtWidgets.QTableView):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QtWidgets.QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDragDropOverwriteMode(False)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.setContextMenuPolicy(Qt.CustomContextMenu)

    def dragMoveEvent(self, ev):
        super().dragMoveEvent(ev)
        if ev.mimeData().hasFormat(PORTS_MIME):
            ev.setDropAction(Qt.CopyAction)
            ev.accept()

    def dropEvent(self, ev):
        # Work out the target row ourselves: Qt drops "on" an item when the
        # cursor is mid-row, and we always want "insert before this row".
        idx = self.indexAt(ev.pos())
        if idx.isValid():
            rect = self.visualRect(idx)
            row = idx.row() + (1 if ev.pos().y() > rect.center().y() else 0)
        else:
            row = self.model().rowCount()
        self.model().dropMimeData(ev.mimeData(), ev.dropAction(), row, 0, QtCore.QModelIndex())
        ev.setDropAction(Qt.IgnoreAction)
        ev.accept()

    def keyPressEvent(self, ev):
        if ev.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.win.delete_rows()
            return
        super().keyPressEvent(ev)


class ScanRedirect(QtCore.QObject):
    """Scanner keystrokes that land on a table go to the scan box instead."""

    def __init__(self, win):
        super().__init__()
        self.win = win

    def eventFilter(self, obj, ev):
        if ev.type() == QtCore.QEvent.KeyPress and isinstance(obj, QtWidgets.QAbstractItemView):
            if obj.state() != QtWidgets.QAbstractItemView.EditingState:
                t = ev.text()
                if t and t.isprintable() and not (ev.modifiers() & (Qt.ControlModifier | Qt.AltModifier)):
                    box = self.win.scan
                    box.setFocus()
                    box.insert(t)
                    return True
        return False


# ---------------------------------------------------------------------------
class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, cfg, db, lookup):
        super().__init__()
        self.cfg = cfg
        self.db = db
        self.lookup = lookup
        self.rt = RunTable(cfg)
        self.undo_stack = []
        self.dirty = False
        self.gspc_tasks, self.gspc_where = rt_gspc.load_gspc_tasks(cfg.get("gspc_tasks_file", ""))
        self.setWindowTitle("M4 Run Table")
        self.build_ui()
        self.load_last_tanks()
        self.offer_restore()
        self.changed(dirty=False)
        self.scan.setFocus()

    # ---- layout ---------------------------------------------------------
    def build_ui(self):
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        v = QtWidgets.QVBoxLayout(central)

        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Run date"))
        self.date = QtWidgets.QDateEdit(QtCore.QDate.currentDate())
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.date.dateChanged.connect(lambda _: self.changed(dirty=False))
        top.addWidget(self.date)
        self.suffix = QtWidgets.QLineEdit()
        self.suffix.setPlaceholderText("suffix")
        self.suffix.setMaxLength(4)
        self.suffix.setFixedWidth(60)
        self.suffix.setValidator(QtGui.QRegularExpressionValidator(QtCore.QRegularExpression("[a-z0-9]*")))
        self.suffix.setToolTip("For a second run on the same day: b makes 063026b_seq.txt, "
                               "063026b.sequence.xml and data folder bd063026b")
        self.suffix.textChanged.connect(lambda _: self.changed(dirty=False))
        top.addWidget(self.suffix)
        top.addSpacing(16)
        top.addWidget(QtWidgets.QLabel("Scan"))
        self.scan = QtWidgets.QLineEdit()
        self.scan.setPlaceholderText("scan a port label, then the flask, tank or PFP on it")
        f = self.scan.font()
        f.setPointSize(f.pointSize() + 4)
        self.scan.setFont(f)
        self.scan.setMinimumWidth(380)
        self.scan.returnPressed.connect(self.on_scan)
        top.addWidget(self.scan, 1)
        self.db_label = QtWidgets.QLabel()
        top.addWidget(self.db_label)
        v.addLayout(top)
        self.build_test_tracker(v)

        self.status = QtWidgets.QLabel(" ")
        self.status.setStyleSheet("QLabel { padding: 4px; font-size: 11pt; }")
        # long messages wrap; they must never widen the window
        self.status.setWordWrap(True)
        self.status.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        v.addWidget(self.status)

        split = QtWidgets.QSplitter(Qt.Horizontal)
        v.addWidget(split, 1)

        # ports
        left = QtWidgets.QWidget()
        lv = QtWidgets.QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(QtWidgets.QLabel("<b>Connected samples</b>  (drag a port into the sequence)"))
        self.ports_model = PortsModel(self)
        self.ports_view = QtWidgets.QTableView()
        self.ports_view.setModel(self.ports_model)
        self.ports_view.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.ports_view.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.ports_view.setDragEnabled(True)
        self.ports_view.setDragDropMode(QtWidgets.QAbstractItemView.DragOnly)
        self.ports_view.setDefaultDropAction(Qt.CopyAction)
        self.ports_view.verticalHeader().hide()
        self.ports_view.setEditTriggers(QtWidgets.QAbstractItemView.DoubleClicked
                                        | QtWidgets.QAbstractItemView.EditKeyPressed)
        self.ports_view.setItemDelegateForColumn(
            PortsModel.C_TYPE, ComboDelegate(lambda i: ["flask", "PFP"], parent=self))
        self.ports_view.setItemDelegateForColumn(
            PortsModel.C_LABEL, ComboDelegate(lambda i: LABELS, editable=True, parent=self))
        hh = self.ports_view.horizontalHeader()
        hh.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(PortsModel.C_CHECK, QtWidgets.QHeaderView.Stretch)
        self.ports_view.doubleClicked.connect(self.on_port_double_click)
        self.ports_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.ports_view.customContextMenuRequested.connect(self.ports_menu)
        lv.addWidget(self.ports_view, 1)
        self.pfp_box = QtWidgets.QGroupBox("PFP flasks in the run (click to take a flask out or put it back)")
        self.pfp_layout = QtWidgets.QVBoxLayout(self.pfp_box)
        self.pfp_rows = {}          # port -> (package, label, {flask: button})
        self.pfp_box.hide()
        lv.addWidget(self.pfp_box)
        pb = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Clear port")
        b.clicked.connect(self.clear_ports)
        pb.addWidget(b)
        b = QtWidgets.QPushButton("Clear all flasks")
        b.clicked.connect(self.clear_flasks)
        pb.addWidget(b)
        b = QtWidgets.QPushButton("Recheck all")
        b.setToolTip("Look every scan up again (after changing the run date)")
        b.clicked.connect(self.recheck)
        pb.addWidget(b)
        b = QtWidgets.QPushButton("Detect PFPs")
        b.setToolTip("Ask the PFPs on " + ", ".join(f"port {p} ({c})" for p, c in self.cfg["pfp_com"].items())
                     + " for their serial numbers. Close GSPC first: it holds those COM ports.")
        b.clicked.connect(self.detect_pfps)
        pb.addWidget(b)
        pb.addStretch(1)
        lv.addLayout(pb)
        split.addWidget(left)

        # sequence
        right = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.addWidget(QtWidgets.QLabel("<b>Sequence</b>  (drag rows to reorder; Delete removes; Ctrl+Z undoes)"))
        tb = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Build standard run")
        b.setToolTip("Zero, std x3, cal tanks, each flask/PFP with the std between, "
                     "cal tanks again in reverse, zero x2 (last one a scan)")
        b.clicked.connect(self.build_standard)
        tb.addWidget(b)
        b = QtWidgets.QPushButton("Add selected port")
        b.setToolTip("Add the port selected on the left after the selected sequence row")
        b.clicked.connect(self.add_selected_port)
        tb.addWidget(b)
        self.with_std = QtWidgets.QCheckBox("with std after")
        self.with_std.setChecked(True)
        tb.addWidget(self.with_std)
        b = QtWidgets.QPushButton("+ Std")
        b.setToolTip("Insert one standard after the selected row")
        b.clicked.connect(self.insert_std)
        tb.addWidget(b)
        b = QtWidgets.QPushButton("Duplicate")
        b.clicked.connect(self.duplicate_rows)
        tb.addWidget(b)
        b = QtWidgets.QPushButton("Delete")
        b.clicked.connect(self.delete_rows)
        tb.addWidget(b)
        b = QtWidgets.QPushButton("Clear")
        b.clicked.connect(self.clear_sequence)
        tb.addWidget(b)
        tb.addStretch(1)
        rv.addLayout(tb)
        self.seq_model = SeqModel(self)
        self.seq_view = SeqView(self)
        self.seq_view.setModel(self.seq_model)
        self.seq_view.verticalHeader().hide()
        self.seq_view.setEditTriggers(QtWidgets.QAbstractItemView.DoubleClicked
                                      | QtWidgets.QAbstractItemView.EditKeyPressed)
        self.seq_view.setItemDelegateForColumn(
            SeqModel.C_METHOD, ComboDelegate(lambda i: self.cfg["methods"], editable=True, parent=self))
        sh = self.seq_view.horizontalHeader()
        sh.setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        sh.setSectionResizeMode(SeqModel.C_NAME, QtWidgets.QHeaderView.Stretch)
        sh.setSectionResizeMode(SeqModel.C_METHOD, QtWidgets.QHeaderView.Interactive)
        sh.resizeSection(SeqModel.C_METHOD, 150)
        self.seq_view.setTextElideMode(Qt.ElideMiddle)
        self.seq_view.customContextMenuRequested.connect(self.seq_menu)
        rv.addWidget(self.seq_view, 1)
        split.addWidget(right)
        split.setSizes([700, 900])

        bottom = QtWidgets.QHBoxLayout()
        self.summary = QtWidgets.QLabel()
        bottom.addWidget(self.summary, 1)
        b = QtWidgets.QPushButton("Open...")
        b.setToolTip("Open a saved run table (to run the same samples again)")
        b.clicked.connect(self.open_runtable)
        bottom.addWidget(b)
        self.save_btn = QtWidgets.QPushButton("Save")
        self.save_btn.setStyleSheet("QPushButton { font-weight: bold; padding: 6px 24px; }")
        self.save_btn.clicked.connect(self.save)
        bottom.addWidget(self.save_btn)
        v.addLayout(bottom)

        QtWidgets.QShortcut(QtGui.QKeySequence.Undo, self, activated=self.undo)
        QtWidgets.QShortcut(QtGui.QKeySequence.Save, self, activated=self.save)
        QtWidgets.QShortcut(QtGui.QKeySequence("F2"), self, activated=self.scan.setFocus)

        self.redirect = ScanRedirect(self)
        self.ports_view.installEventFilter(self.redirect)
        self.seq_view.installEventFilter(self.redirect)

        if self.db is None:
            self.db_label.setText("<span style='color:#c00000'><b>OFFLINE</b> - names not checked</span>")
        else:
            self.db_label.setText("<span style='color:#2a7a2a'>HATS DB connected</span>")
        self.db_label.setToolTip(f"GSPC tasks: {self.gspc_where}\nSettings: "
                                 f"{self.cfg.get('_config_file', 'built-in defaults')}")
        self.resize(1600, 900)

    # ---- equipment test tracker -------------------------------------------
    def build_test_tracker(self, v):
        self.test_track = None
        self.test_closed = set()        # tests Scott closed: not opened again by a scan
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Test"))
        self.test_edit = QtWidgets.QLineEdit()
        self.test_edit.setPlaceholderText("T1110")
        self.test_edit.setFixedWidth(80)
        self.test_edit.setToolTip("Equipment test number: lists its flasks and control, and which M4 has run.\n"
                                  "Filled in when a test flask or control is scanned.")
        self.test_edit.returnPressed.connect(lambda: self.show_test(self.test_edit.text()))
        row.addWidget(self.test_edit)
        self.test_summary = QtWidgets.QLabel()
        self.test_summary.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
        row.addWidget(self.test_summary, 1)
        self.test_reload = QtWidgets.QPushButton("Reload")
        self.test_reload.setToolTip("Read the test's M4 runs again (after itxbin loads a run)")
        self.test_reload.clicked.connect(lambda: self.show_test(self.test_edit.text()))
        row.addWidget(self.test_reload)
        self.test_close = QtWidgets.QPushButton("Close")
        self.test_close.clicked.connect(self.close_test)
        row.addWidget(self.test_close)
        v.addLayout(row)
        self.test_area = QtWidgets.QScrollArea()
        self.test_area.setWidgetResizable(True)
        self.test_area.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.test_area.hide()
        v.addWidget(self.test_area)
        self.test_chips = []            # (member, label)
        self.test_reload.hide()
        self.test_close.hide()

    def show_test(self, text):
        m = re.match(r"^\s*T?0*(\d{1,5})\s*$", text or "", re.IGNORECASE)
        if not m:
            self.say(f"'{text}' is not a test number (T1110)", BAD)
            return
        n = int(m.group(1))
        self.test_edit.setText(f"T{n:04d}")
        if self.db is None:
            self.say("Offline: the test tracker needs the HATS DB", WARN)
            return
        try:
            t = self.lookup.test_track(n)
        except Exception as e:
            traceback.print_exc()
            self.say(f"Test {n}: lookup failed: {e}", BAD)
            return
        if t is None:
            self.say(f"Test {n} is not in the equipment tests", BAD)
            return
        self.test_closed.discard(n)
        self.test_track = t
        grid_w = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(grid_w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(3)
        self.test_chips = []
        for i, mem in enumerate(t.members):
            lab = QtWidgets.QLabel()
            lab.setAlignment(Qt.AlignCenter)
            lab.setMinimumWidth(90)
            grid.addWidget(lab, i // TEST_COLS, i % TEST_COLS)
            self.test_chips.append((mem, lab))
        grid.setRowStretch(len(t.members) // TEST_COLS + 1, 1)
        self.test_area.setWidget(grid_w)
        self.refresh_test_panel()
        # up to 3 rows of chips show; more scroll
        rows = min(3, (len(t.members) + TEST_COLS - 1) // TEST_COLS)
        chip_h = self.test_chips[0][1].sizeHint().height() if self.test_chips else 0
        self.test_area.setFixedHeight(rows * (chip_h + grid.spacing()) + 2)
        self.test_area.show()
        self.test_reload.show()
        self.test_close.show()
        extra = f"; other labels: {', '.join(t.other)}" if t.other else ""
        self.say(f"Test {n}: {t.summary()}{extra}", WARN if t.other else OK)

    def close_test(self):
        if self.test_track:
            self.test_closed.add(self.test_track.test_num)
        self.test_track = None
        self.test_edit.clear()
        self.test_summary.clear()
        self.test_area.hide()
        self.test_reload.hide()
        self.test_close.hide()

    def refresh_test_panel(self):
        if self.test_track is None:
            # a scanned test flask or control opens its test (once)
            nums = [ps.test_num for _, ps in sorted(self.rt.ports.items())
                    if ps.test_num and ps.test_num not in self.test_closed]
            if nums and self.db is not None and not self.test_edit.hasFocus():
                self.show_test(str(nums[0]))
            return
        t = self.test_track
        on = t.on_ports(self.rt.ports)
        want = self.cfg["flask_injections"]
        for mem, lab in self.test_chips:
            ports = on.get(id(mem), [])
            last = f"{mem.last:%m-%d}" if mem.last else ""
            if ports:
                line = "port " + ", ".join(map(str, ports)) + (f" (ran {last})" if mem.runs else "")
                col = STATUS_BG[WARN]
            elif mem.runs:
                short = mem.role == "flask" and mem.injections < want
                line = f"{last} x{mem.injections}" if short else last
                col = STATUS_BG[WARN] if short else STATUS_BG[OK]
            else:
                line, col = "not run", TEST_NOT_RUN
            name = ("control " if mem.role == "control" else "") + mem.ident
            lab.setText(f"<b>{name}</b><br><small>{line}</small>")
            lab.setStyleSheet(f"QLabel {{ background: {col}; border-radius: 3px; padding: 2px 4px; "
                              f"{'border: 2px solid #3a6fb0;' if ports else ''} }}")
            runs = "\n".join(f"  {d:%Y-%m-%d}: {n} injection{'s' * (n != 1)}" for d, n in sorted(mem.runs.items()))
            tip = f"{name} ({mem.role_description})" + (f", fill event {mem.event_num}" if mem.event_num else "")
            tip += f"\nM4 runs:\n{runs}" if runs else "\nnot run on M4"
            if ports:
                tip += f"\nconnected in this run: port {', '.join(map(str, ports))}"
            lab.setToolTip(tip)
        n_on = sum(1 for m in t.members if id(m) in on)
        head = f"<b>T{t.test_num:04d}</b> {t.type_description}, {t.pi}"
        head += f", {t.test_date:%Y-%m-%d}" if t.test_date else ""
        self.test_summary.setText(f"{head}: {t.summary()}" + (f"; {n_on} connected now" if n_on else ""))
        self.test_summary.setToolTip(t.comment + (("\n\nM4 labels of this test that match none of its flasks: "
                                                   + ", ".join(t.other)) if t.other else ""))

    # ---- helpers --------------------------------------------------------
    def run_date(self):
        d = self.date.date()
        return datetime(d.year(), d.month(), d.day())

    def run_suffix(self):
        return self.suffix.text().strip().lower() if hasattr(self, "suffix") else ""

    def run_id(self):
        return run_id(self.run_date(), self.run_suffix())

    def start_time(self):
        now = datetime.now()
        rd = self.run_date()
        return now if rd.date() == now.date() else rd.replace(hour=11)

    def say(self, text, level=OK):
        col = {OK: "#2a7a2a", WARN: "#8a6100", BAD: "#c00000"}.get(level, "#000")
        full = str(text)
        # some messages carry HTML: those only wrap, cutting them could split a tag
        short = full if len(full) <= STATUS_MAX or "<" in full else full[:STATUS_MAX - 3].rstrip() + "..."
        self.status.setText(f"<span style='color:{col}'>{short}</span>")
        self.status.setToolTip(full if short != full else "")
        if level == BAD:
            QtWidgets.QApplication.beep()

    def push_undo(self):
        self.undo_stack.append(copy.deepcopy((self.rt.ports, self.rt.sequence)))
        del self.undo_stack[:-100]

    def undo(self):
        if not self.undo_stack:
            self.say("Nothing to undo", WARN)
            return
        self.rt.ports, self.rt.sequence = self.undo_stack.pop()
        self.changed()
        self.say("Undone")

    def changed(self, dirty=True):
        self.dirty = self.dirty or dirty
        self.ports_model.beginResetModel()
        self.ports_model.endResetModel()
        self.refresh_pfp_panel()
        self.refresh_test_panel()
        sel = self.selected_seq_rows()
        self.seq_model.refresh()
        self.select_seq_rows(sel)
        n = len(self.rt.sequence)
        mins = n * self.cfg["cycle_minutes"]
        if n:
            end = self.start_time() + timedelta(minutes=mins)
            self.summary.setText(f"{n} runs, {int(mins // 60)} h {int(mins % 60)} min; "
                                 f"done about {end:%a %H:%M} if started {self.start_time():%a %H:%M}")
        else:
            self.summary.setText("No sequence yet: scan the ports, then Build standard run")
        label = self.cfg.get("window_label", "")
        self.setWindowTitle(f"M4 Run Table - {self.run_id()}" + (f"  [{label}]" if label else "")
                            + (" *" if self.dirty else ""))
        if dirty:
            self.autosave()

    def selected_seq_rows(self):
        sm = self.seq_view.selectionModel() if hasattr(self, "seq_view") else None
        return sorted({i.row() for i in sm.selectedRows()}) if sm else []

    def select_seq_rows(self, rows):
        sm = self.seq_view.selectionModel()
        sm.clearSelection()
        for r in rows:
            if 0 <= r < len(self.rt.sequence):
                sm.select(self.seq_model.index(r, 0),
                          QtCore.QItemSelectionModel.Select | QtCore.QItemSelectionModel.Rows)

    def selected_ports(self):
        return sorted({self.ports_model.port_at(i.row())
                       for i in self.ports_view.selectionModel().selectedRows()})

    # ---- scanning -------------------------------------------------------
    def on_scan(self):
        text = self.scan.text().strip()
        self.scan.clear()
        if not text:
            return
        try:
            port = parse_port_scan(text)
        except ValueError as e:
            self.say(str(e), BAD)
            return
        if port is not None:
            if port not in self.rt.ports:
                self.say(f"There is no port {port} in the GSPC setup", BAD)
                return
            self.arm(port)
            return
        target = self.ports_model.armed
        if target is None:
            sel = self.selected_ports()
            target = sel[0] if len(sel) == 1 else None
        if target is None:
            self.say(f"Scanned '{text}': scan a port label first (or click a port row)", BAD)
            return
        self.assign(target, text)
        self.arm(None)

    def arm(self, port):
        self.ports_model.armed = port
        if port is not None:
            ps = self.rt.ports[port]
            row = self.ports_model.row_of(port)
            self.ports_view.selectRow(row)
            self.ports_view.scrollTo(self.ports_model.index(row, 0))
            what = {"tank": "tank", "flask": "flask (or PFP)" if port in self.cfg["pfp_ports"] else "flask",
                    "pfp": "PFP"}[ps.kind]
            cur = f" (now: {ps.name})" if ps.name else ""
            self.say(f"Port {port}: scan the {what}{cur}", WARN)
        self.changed(dirty=False)
        self.scan.setFocus()

    def assign(self, port, text, undo=True):
        if undo:
            self.push_undo()
        ps = self.rt.ports[port]
        if not text:
            ps.clear()
            if port == self.cfg["zero_port"]:
                ps.name, ps.status, ps.info = self.cfg["zero_name"], OK, "zero air"
            self.changed()
            self.say(f"Port {port} cleared")
            return
        try:
            self.lookup.fill(ps, text, self.run_date())
        except Exception as e:
            ps.status, ps.info = BAD, f"lookup failed: {e}"
            traceback.print_exc()
        self.rt.resolve_controls()
        # same flask already on another port?
        if ps.flask_id:
            for p, other in self.rt.ports.items():
                if p != port and other.flask_id and other.flask_id.lower() == ps.flask_id.lower():
                    ps.status, ps.info = BAD, f"also on port {p}! " + ps.info
        self.changed()
        label = ps.name or ps.scanned
        self.say(f"Port {port}: {label} - {ps.info}", ps.status or WARN)

    def on_port_double_click(self, idx):
        if idx.column() == PortsModel.C_PORT:
            self.arm(self.ports_model.port_at(idx.row()))

    def ports_menu(self, pos):
        idx = self.ports_view.indexAt(pos)
        if not idx.isValid():
            return
        port = self.ports_model.port_at(idx.row())
        m = QtWidgets.QMenu(self)
        m.addAction(f"Scan into port {port}", lambda: self.arm(port))
        m.addAction("Add to sequence", lambda: self.insert_ports([port], self.insert_row()))
        m.addAction("Clear port", lambda: self.assign(port, ""))
        m.exec_(self.ports_view.viewport().mapToGlobal(pos))

    def clear_ports(self):
        ports = self.selected_ports()
        if not ports:
            self.say("Select a port row first", WARN)
            return
        self.push_undo()
        for p in ports:
            self.assign(p, "", undo=False)

    def clear_flasks(self):
        self.push_undo()
        for p, ps in self.rt.ports.items():
            if ps.kind != "tank":
                ps.clear()
        self.changed()
        self.say("Flask and PFP ports cleared (tanks kept)")

    def recheck(self):
        self.push_undo()
        n = 0
        for p, ps in self.rt.ports.items():
            if ps.scanned:
                name, label = ps.name, ps.label
                hand = ps.info == "name typed by hand"
                self.lookup.fill(ps, ps.scanned, self.run_date())
                ps.label = label
                if hand:
                    ps.name, ps.status, ps.info = name, WARN, "name typed by hand"
                n += 1
        self.rt.resolve_controls()
        self.changed()
        self.say(f"Rechecked {n} ports for run date {self.run_date():%Y-%m-%d}")

    # ---- PFPs -----------------------------------------------------------
    def refresh_pfp_panel(self):
        pfps = {p: ps for p, ps in self.rt.ports.items() if ps.kind == "pfp" and ps.pfp_package}
        for p in list(self.pfp_rows):
            if p not in pfps or self.pfp_rows[p][0] != pfps[p].pfp_package:
                w = self.pfp_rows.pop(p)[3]
                self.pfp_layout.removeWidget(w)
                w.deleteLater()
        for p, ps in sorted(pfps.items()):
            if p not in self.pfp_rows:
                row = QtWidgets.QWidget()
                h = QtWidgets.QHBoxLayout(row)
                h.setContentsMargins(0, 0, 0, 0)
                lab = QtWidgets.QLabel()
                lab.setMinimumWidth(215)
                h.addWidget(lab)
                buttons = {}
                for f in range(1, self.cfg["pfp_flasks"] + 1):
                    b = QtWidgets.QToolButton()
                    b.setText(str(f))
                    b.setCheckable(True)
                    b.setMinimumWidth(30)
                    b.clicked.connect(lambda on, p=p, f=f: self.toggle_pfp_flask(p, f, on))
                    h.addWidget(b)
                    buttons[f] = b
                h.addSpacing(8)
                for text, how in (("All", "all"), ("Sampled", "sampled"), ("None", "none")):
                    b = QtWidgets.QToolButton()
                    b.setText(text)
                    b.clicked.connect(lambda _=False, p=p, how=how: self.set_pfp_all(p, how))
                    h.addWidget(b)
                h.addStretch(1)
                self.pfp_layout.addWidget(row)
                self.pfp_rows[p] = (ps.pfp_package, lab, buttons, row)
            _, lab, buttons, _ = self.pfp_rows[p]
            use = self.rt.pfp_selected(p)
            in_seq = {e.pfp_flask for e in self.rt.sequence if e.port == p and e.pfp_flask}
            lab.setText(f"<b>Port {p}</b>  PFP {ps.pfp_package}  ({len(use)} in run)")
            for f, b in buttons.items():
                st = ps.pfp_status[f - 1] if f - 1 < len(ps.pfp_status) else BAD
                on = f in use
                b.setChecked(on)
                col = (STATUS_BG[OK] if st == OK else STATUS_BG[WARN]) if on else "#d0d0d0"
                b.setStyleSheet(f"QToolButton {{ background: {col}; "
                                f"{'font-weight: bold;' if f in in_seq else 'color: #777;'} }}")
                name = ps.pfp_names[f - 1] if f - 1 < len(ps.pfp_names) else ""
                note = ps.pfp_notes[f - 1] if f - 1 < len(ps.pfp_notes) else ""
                tip = name + ("" if st == OK else f"  ({note or 'not sampled on the latest trip'})")
                tip += "\nin the sequence" if f in in_seq else ("\nnot in the sequence yet" if on else "\nleft out")
                b.setToolTip(tip)
        self.pfp_box.setVisible(bool(pfps))

    def toggle_pfp_flask(self, port, flask, on):
        self.push_undo()
        self.rt.set_pfp_use(port, flask, on)
        self.changed()
        ps = self.rt.ports[port]
        self.say(f"PFP {ps.pfp_package} flask {flask} {'put back in' if on else 'taken out of'} the run")

    def set_pfp_all(self, port, how):
        ps = self.rt.ports[port]
        n = self.cfg["pfp_flasks"]
        want = {"all": [True] * n, "none": [False] * n,
                "sampled": [(ps.pfp_status[i] == OK if i < len(ps.pfp_status) else False)
                            for i in range(n)]}[how]
        self.push_undo()
        for f in range(1, n + 1):
            if (f in self.rt.pfp_selected(port)) != want[f - 1]:
                self.rt.set_pfp_use(port, f, want[f - 1])
        self.changed()

    def detect_pfps(self):
        """Ask the PFPs on their serial ports which package they are, and check
        that against the ports Scott scanned them on (COM4 = port 1, COM5 = 12)."""
        import rt_db
        QtWidgets.QApplication.setOverrideCursor(Qt.WaitCursor)
        detected, notes = {}, []
        try:
            for port_s, com in self.cfg["pfp_com"].items():
                port = int(port_s)
                serial_no, msg, state = rt_db.read_pfp_serial(com, self.cfg.get("pfp_baud", 9600))
                if state == "none":
                    detected[port] = None
                    notes.append(f"Port {port} ({com}): no PFP answers.")
                elif state != "pfp":
                    notes.append(f"Port {port} ({com}): {msg}")
                else:
                    m = re.search(r"\d{4}", serial_no or "")
                    if m:
                        detected[port] = m.group(0)
                    else:
                        notes.append(f"Port {port} ({com}): serial {serial_no} has no 4-digit package number.")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        msgs, conflict = self.rt.pfp_hardware_check(detected)
        if not any(detected.values()):
            self.say(" ".join(notes + msgs) or "No PFPs answered.", WARN)
            return
        if conflict:
            ans = QtWidgets.QMessageBox.question(
                self, "Detect PFPs",
                "The PFPs don't match what was scanned:\n\n" + "\n".join(msgs)
                + "\n\nUse what the PFPs report? Sequence rows follow each PFP to its port.")
            if ans != QtWidgets.QMessageBox.Yes:
                self.say("Detect PFPs: left as scanned. " + " ".join(msgs), WARN)
                return

        def new_pfp(port, pkg):
            ps = PortSample(port, "pfp")
            self.lookup.fill(ps, pkg, self.run_date())
            return ps

        self.push_undo()
        removed = self.rt.apply_pfp_hardware(detected, new_pfp)
        self.changed()
        self.say(" ".join(notes + msgs + removed), WARN if (conflict or notes or removed) else OK)

    # ---- sequence edits -------------------------------------------------
    def insert_row(self):
        rows = self.selected_seq_rows()
        return rows[-1] + 1 if rows else len(self.rt.sequence)

    def insert_ports(self, ports, row):
        new = []
        for p in ports:
            ps = self.rt.ports[p]
            if ps.empty:
                self.say(f"Port {p} has nothing connected", BAD)
                continue
            new += self.rt.port_block(p, with_std=self.with_std.isChecked())
        if not new:
            return
        self.push_undo()
        self.rt.sequence[row:row] = new
        self.changed()
        self.select_seq_rows(range(row, row + len(new)))
        self.seq_view.scrollTo(self.seq_model.index(row, 0))

    def add_selected_port(self):
        ports = self.selected_ports()
        if not ports:
            self.say("Select a port on the left first", WARN)
            return
        self.insert_ports(ports, self.insert_row())

    def move_rows(self, rows, dest):
        if not rows:
            return
        self.push_undo()
        moving = [self.rt.sequence[r] for r in rows]
        dest -= sum(1 for r in rows if r < dest)
        rest = [e for i, e in enumerate(self.rt.sequence) if i not in set(rows)]
        rest[dest:dest] = moving
        self.rt.sequence = rest
        self.changed()
        self.select_seq_rows(range(dest, dest + len(moving)))

    def insert_std(self):
        std = self.cfg["std_port"]
        if self.rt.ports[std].empty:
            self.say(f"Nothing on the standard port {std}", BAD)
            return
        row = self.insert_row()
        self.push_undo()
        self.rt.sequence.insert(row, SeqEntry(std, 0, self.rt.default_method()))
        self.changed()
        self.select_seq_rows([row])

    def duplicate_rows(self):
        rows = self.selected_seq_rows()
        if not rows:
            return
        self.push_undo()
        copies = [copy.copy(self.rt.sequence[r]) for r in rows]
        at = rows[-1] + 1
        self.rt.sequence[at:at] = copies
        self.changed()
        self.select_seq_rows(range(at, at + len(copies)))

    def delete_rows(self):
        rows = self.selected_seq_rows()
        if not rows:
            return
        self.push_undo()
        self.rt.sequence = [e for i, e in enumerate(self.rt.sequence) if i not in set(rows)]
        self.changed()
        self.select_seq_rows([min(rows[0], len(self.rt.sequence) - 1)])

    def clear_sequence(self):
        self.push_undo()
        self.rt.sequence = []
        self.changed()

    def build_standard(self):
        if self.rt.sequence and QtWidgets.QMessageBox.question(
                self, "Build standard run", "Replace the current sequence?") != QtWidgets.QMessageBox.Yes:
            return
        self.push_undo()
        self.rt.standard_run()
        self.changed()
        self.say(f"Standard run built: {len(self.rt.sequence)} runs. Edit it, then Save.")

    def seq_menu(self, pos):
        rows = self.selected_seq_rows()
        m = QtWidgets.QMenu(self)
        m.addAction("Insert std after", self.insert_std)
        m.addAction("Duplicate", self.duplicate_rows)
        m.addAction("Delete", self.delete_rows)
        if rows:
            mm = m.addMenu("Method")
            for meth in self.cfg["methods"]:
                mm.addAction(meth, lambda meth=meth: self.set_method(rows, meth))
        m.exec_(self.seq_view.viewport().mapToGlobal(pos))

    def set_method(self, rows, meth):
        self.push_undo()
        for r in rows:
            self.rt.sequence[r].method = meth
        self.changed()

    # ---- files ----------------------------------------------------------
    def last_file(self):
        return Path(self.cfg["runs_dir"]) / "last_runtable.json"

    def autosave_file(self):
        return Path(self.cfg["runs_dir"]) / "autosave_runtable.json"

    def autosave(self):
        """Everything as it is now, after each change, so a crash loses nothing."""
        try:
            d = self.rt.to_dict(self.run_date().strftime("%Y-%m-%d"), self.run_suffix())
            d["autosaved"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            f = self.autosave_file()
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
            tmp.replace(f)
        except OSError:
            pass

    def drop_autosave(self):
        try:
            self.autosave_file().unlink()
        except OSError:
            pass

    def offer_restore(self):
        f = self.autosave_file()
        if not f.is_file():
            return
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return
        n = len(d.get("sequence", []))
        scanned = sum(1 for p in d.get("ports", []) if p.get("scanned"))
        r = QtWidgets.QMessageBox.question(
            self, "Unsaved work",
            f"Work from {d.get('autosaved', '?')} was not saved (run {d.get('run_date')}"
            f"{d.get('run_suffix') or ''}: {scanned} ports scanned, {n} sequence rows).\n\n"
            "Restore it?")
        if r != QtWidgets.QMessageBox.Yes:
            self.drop_autosave()
            return
        self.rt.from_dict(d, flasks=True)
        try:
            y, m, dd = map(int, d["run_date"].split("-"))
            self.date.setDate(QtCore.QDate(y, m, dd))
        except (KeyError, ValueError):
            pass
        self.suffix.setText(d.get("run_suffix", ""))
        self.dirty = True
        self.say(f"Restored the unsaved work from {d.get('autosaved')}.", WARN)

    def load_last_tanks(self):
        """Tanks usually stay on their ports from run to run."""
        f = self.last_file()
        try:
            if f.is_file():
                self.rt.from_dict(json.loads(f.read_text(encoding="utf-8")), flasks=False)
                self.say(f"Tanks loaded from the last saved run ({f.name}). Scan the flasks.", OK)
            else:
                self.say("Scan a port label, then what is connected to it.", OK)
        except Exception as e:
            self.say(f"Could not read {f}: {e}", WARN)

    def save(self):
        errors, warns = self.rt.problems(self.gspc_tasks)
        if self.gspc_tasks is None:
            warns.insert(0, self.gspc_where + "; GSPC task names were not checked.")
        if errors:
            QtWidgets.QMessageBox.critical(self, "Cannot save", "\n".join(errors))
            return
        if warns:
            r = QtWidgets.QMessageBox.warning(
                self, "Check before saving", "\n".join(warns) + "\n\nSave anyway?",
                QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Cancel)
            if r != QtWidgets.QMessageBox.Save:
                return
        rd = self.run_date()
        try:
            paths = write_outputs(self.rt, rd, suffix=self.run_suffix())
        except FileExistsError as e:
            r = QtWidgets.QMessageBox.question(
                self, "Overwrite?", f"These files already exist:\n{e}\n\nOverwrite them? "
                "(For a second run today, answer No and type a suffix such as b.)")
            if r != QtWidgets.QMessageBox.Yes:
                return
            paths = write_outputs(self.rt, rd, overwrite=True, suffix=self.run_suffix())
        except OSError as e:
            QtWidgets.QMessageBox.critical(self, "Save failed", str(e))
            return
        try:
            self.last_file().write_text(json.dumps(self.rt.to_dict(rd.strftime("%Y-%m-%d"),
                                                                   self.run_suffix()), indent=1),
                                        encoding="utf-8")
        except OSError:
            pass
        self.drop_autosave()
        self.dirty = False
        self.changed(dirty=False)
        QtWidgets.QMessageBox.information(
            self, "Saved",
            f"GSPC task file:\n{paths[0]}\n\nMassHunter sequence:\n{paths[1]}\n\nRun table:\n{paths[2]}")
        self.say(f"Saved {paths[0].name} and {paths[1].name}")

    def open_runtable(self):
        fn, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Open run table", self.cfg["runs_dir"], "Run tables (*_runtable.json)")
        if not fn:
            return
        try:
            d = json.loads(Path(fn).read_text(encoding="utf-8"))
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Open failed", str(e))
            return
        self.push_undo()
        self.rt.from_dict(d, flasks=True)
        self.changed()
        self.say(f"Opened {Path(fn).name} (run date {d.get('run_date')}). "
                 "Change the run date and Recheck if you are running it again.", WARN)

    def closeEvent(self, ev):
        if self.dirty and self.rt.sequence:
            B = QtWidgets.QMessageBox
            r = B.question(self, "Quit", "The sequence has not been saved. Save it before quitting?",
                           B.Save | B.Discard | B.Cancel, B.Save)
            if r == B.Save:
                self.save()
                if self.dirty:          # save stopped (problems, cancelled, failed)
                    ev.ignore()
                    return
            elif r != B.Discard:
                ev.ignore()
                return
        # Saved, or Scott chose Don't Save: nothing to offer back next time.
        # Scans with no sequence yet quit without asking, so keep those (and
        # anything left when the program dies without getting here).
        if not self.dirty or self.rt.sequence:
            self.drop_autosave()
        ev.accept()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="settings JSON (default m4_runtable.json next to this script)")
    ap.add_argument("--offline", action="store_true", help="do not connect to the HATS database")
    args = ap.parse_args(argv)
    cfg = rt_config.load_config(args.config)

    # sharp text on high-DPI (scaled) Windows screens
    QtWidgets.QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QtWidgets.QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QtWidgets.QApplication(sys.argv[:1])
    import rt_db
    db, err = None, ""
    if not args.offline:
        try:
            db = rt_db.connect(cfg.get("db_src", ""))
        except Exception:
            err = traceback.format_exc()
            print(err, file=sys.stderr)
    if err:
        QtWidgets.QMessageBox.warning(
            None, "M4 Run Table - no database",
            "Could not connect to the HATS database, so scans will not be checked.\n"
            "Check that the W: drive is mapped.\n\n" + err.strip().splitlines()[-1])
    win = MainWindow(cfg, db, rt_db.Lookup(db, cfg))
    win.show()
    notes = missing_optional_packages()
    if win.gspc_tasks is None:
        notes.append(win.gspc_where)
    if notes:
        win.say(win.status.text() + "<br>" + " | ".join(notes), WARN)
    return app.exec_()


def missing_optional_packages():
    import importlib.util
    out = []
    if importlib.util.find_spec("serial") is None:
        out.append("pyserial not installed: Detect PFPs will not work")
    return out


if __name__ == "__main__":
    sys.exit(main())
