import asyncio
import datetime
import logging
import os
import typing

from PyQt5 import QtCore, QtGui, QtWidgets

from gspc.util import call_on_ui, background_task, LogHandler
from .hardware import Hardware, SimulatedHardware, PORTS
from .output import LeakRateFile, default_output_directory, gspc_output_directory, leakrate_file_name
from .plot import PlotWidget
from .procedure import LeakCheck, Observer, PortResult, Reading, Settings, PHASE_LEAK

_LOGGER = logging.getLogger(__name__)

PORT_COLORS = {1: "#257de0", 12: "#f47230"}   # categorical slots 1 and 2
STATUS_COLORS = {"pass": "#0a7d28", "fail": "#c62828", "error": "#c62828", "aborted": "#9a6700"}

RESULT_COLUMNS = ["Status", "P1 (psia)", "P2 (psia)", "Evac", "Leak (torr/min)", "R²", "Notes"]


class _UIObserver(Observer):
    def __init__(self, window: "MainWindow", data_file: LeakRateFile):
        self._window = window
        self._file = data_file

    def step(self, port: int, text: str, until: typing.Optional[float] = None) -> None:
        call_on_ui(lambda: self._window.show_step(port, text, until))

    def reading(self, reading: Reading) -> None:
        self._file.write(reading)
        call_on_ui(lambda: self._window.add_reading(reading))

    def result(self, result: PortResult) -> None:
        call_on_ui(lambda: self._window.show_result(result))


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, loop: asyncio.AbstractEventLoop, hw: Hardware, simulated: bool):
        super().__init__()
        self._loop = loop
        self._hw = hw
        self._task: typing.Optional[asyncio.Task] = None
        self._results: typing.Dict[int, PortResult] = {}
        self._data_path: typing.Optional[str] = None
        self._step_until: typing.Optional[float] = None
        self._output_dir = default_output_directory()
        self.setWindowTitle("PFP Prep - Manifold Leak Check" + (" [SIMULATED]" if simulated else ""))

        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)
        outer = QtWidgets.QHBoxLayout(central)

        left = QtWidgets.QVBoxLayout()
        outer.addLayout(left, 0)

        # Ports
        ports_box = QtWidgets.QGroupBox("Ports to test", central)
        ports_layout = QtWidgets.QVBoxLayout(ports_box)
        self._port_checks: typing.Dict[int, QtWidgets.QCheckBox] = {}
        for port, cfg in PORTS.items():
            present = hw.has_pfp(port)
            cb = QtWidgets.QCheckBox(f"Port {port} ({cfg.com}) - {'PFP detected' if present else 'no PFP detected'}")
            cb.setChecked(present)
            ports_layout.addWidget(cb)
            self._port_checks[port] = cb
        left.addWidget(ports_box)

        # Output
        out_box = QtWidgets.QGroupBox("Output directory", central)
        out_layout = QtWidgets.QHBoxLayout(out_box)
        self._output_label = QtWidgets.QLabel(out_box)
        self._output_label.setWordWrap(True)
        out_layout.addWidget(self._output_label, 1)
        change = QtWidgets.QPushButton("Change…", out_box)
        change.clicked.connect(self._choose_output)
        out_layout.addWidget(change)
        left.addWidget(out_box)
        self._update_output_label()

        # Settings
        defaults = Settings()
        set_box = QtWidgets.QGroupBox("Test settings", central)
        form = QtWidgets.QFormLayout(set_box)

        def spin(value, lo, hi, step, decimals, suffix):
            s = QtWidgets.QDoubleSpinBox(set_box)
            s.setRange(lo, hi)
            s.setSingleStep(step)
            s.setDecimals(decimals)
            s.setSuffix(suffix)
            s.setValue(value)
            return s

        self._evac_check = spin(defaults.evac_check_seconds, 5, 300, 5, 0, " s")
        self._evac_limit = spin(defaults.evac_limit_psia, 0.05, 10, 0.1, 2, " psia")
        self._pumpdown = spin(defaults.pumpdown_total_seconds / 60, 1, 30, 0.5, 1, " min")
        self._leak_duration = spin(defaults.leak_duration_seconds / 60, 1, 30, 0.5, 1, " min")
        self._interval = spin(defaults.read_interval_seconds, 10, 120, 5, 0, " s")
        self._leak_limit = spin(defaults.leak_limit_torr_per_min, 0.01, 5, 0.01, 3, " torr/min")
        form.addRow("Evac check after:", self._evac_check)
        form.addRow("Evac P2 must be below:", self._evac_limit)
        form.addRow("Total pump-down (from evac open):", self._pumpdown)
        form.addRow("Leak-rate logging:", self._leak_duration)
        form.addRow("Pressure read interval:", self._interval)
        form.addRow("Leak rate limit:", self._leak_limit)
        self._settings_box = set_box
        left.addWidget(set_box)

        # Run controls
        run_row = QtWidgets.QHBoxLayout()
        self._start = QtWidgets.QPushButton("Start leak check", central)
        self._start.clicked.connect(self._start_clicked)
        self._abort = QtWidgets.QPushButton("Abort", central)
        self._abort.setEnabled(False)
        self._abort.clicked.connect(self._abort_clicked)
        run_row.addWidget(self._start)
        run_row.addWidget(self._abort)
        left.addLayout(run_row)

        self._step_label = QtWidgets.QLabel("Idle", central)
        f = self._step_label.font()
        f.setPointSize(f.pointSize() + 2)
        f.setBold(True)
        self._step_label.setFont(f)
        self._step_label.setWordWrap(True)
        left.addWidget(self._step_label)
        self._countdown = QtWidgets.QLabel("", central)
        left.addWidget(self._countdown)

        # Manual controls (for diagnosing a failed test)
        manual = QtWidgets.QGroupBox("Manual (when not running)", central)
        mlay = QtWidgets.QGridLayout(manual)
        self._manual_evac: typing.Dict[int, QtWidgets.QPushButton] = {}
        row = 0
        for port in PORTS:
            b = QtWidgets.QPushButton(f"Evac valve port {port}", manual)
            b.setCheckable(True)
            b.clicked.connect(lambda checked, p=port: self._manual_evac_clicked(p, checked))
            mlay.addWidget(b, row, 0)
            self._manual_evac[port] = b
            r = QtWidgets.QPushButton(f"Read port {port} pressure", manual)
            r.clicked.connect(lambda _=False, p=port: self._manual_read(p))
            mlay.addWidget(r, row, 1)
            row += 1
        self._manual_iso = QtWidgets.QPushButton("Vacuum valve (isolate pump)", manual)
        self._manual_iso.setCheckable(True)
        self._manual_iso.clicked.connect(self._manual_iso_clicked)
        mlay.addWidget(self._manual_iso, row, 0)
        safe = QtWidgets.QPushButton("All valves safe", manual)
        safe.clicked.connect(self._manual_safe)
        mlay.addWidget(safe, row, 1)
        self._manual_box = manual
        left.addWidget(manual)
        left.addStretch(1)

        # Right side: results, plots, log
        right = QtWidgets.QVBoxLayout()
        outer.addLayout(right, 1)

        self._table = QtWidgets.QTableWidget(len(PORTS), len(RESULT_COLUMNS), central)
        self._table.setHorizontalHeaderLabels(RESULT_COLUMNS)
        self._table.setVerticalHeaderLabels([f"Port {p}" for p in PORTS])
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self._table.setFixedHeight(self._table.verticalHeader().length() + self._table.horizontalHeader().height() + 6)
        self._row = {p: i for i, p in enumerate(PORTS)}
        right.addWidget(self._table)

        self._overview = PlotWidget("Manifold pressure", "Minutes since port test start", "psia", log_y=True)
        self._leak_plot = PlotWidget("Leak-up after isolating pump", "Minutes since isolation", "torr")
        right.addWidget(self._overview, 3)
        right.addWidget(self._leak_plot, 3)

        self._log = QtWidgets.QPlainTextEdit(central)
        self._log.setReadOnly(True)
        self._log.setMaximumBlockCount(2000)
        self._log.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        right.addWidget(self._log, 1)

        self._log_handler = LogHandler(self._append_log)
        self._log_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
        self._log_handler.setLevel(logging.INFO)
        logging.getLogger().addHandler(self._log_handler)

        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(250)

        self.resize(1400, 900)

    # --- helpers ---
    def _submit(self, coro) -> None:
        self._loop.call_soon_threadsafe(lambda: background_task(coro))

    def _append_log(self, msg: str, record: logging.LogRecord) -> None:
        self._log.appendPlainText(msg)

    def _update_output_label(self) -> None:
        src = " (gspc output dir)" if self._output_dir == gspc_output_directory() else ""
        self._output_label.setText(self._output_dir + src)

    def _choose_output(self) -> None:
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Leak-rate output directory", self._output_dir)
        if d:
            self._output_dir = d
            self._update_output_label()

    def _settings(self) -> Settings:
        return Settings(
            evac_check_seconds=self._evac_check.value(),
            evac_limit_psia=self._evac_limit.value(),
            pumpdown_total_seconds=self._pumpdown.value() * 60,
            leak_duration_seconds=self._leak_duration.value() * 60,
            read_interval_seconds=self._interval.value(),
            leak_limit_torr_per_min=self._leak_limit.value(),
        )

    def _set_running(self, running: bool) -> None:
        self._start.setEnabled(not running)
        self._abort.setEnabled(running)
        self._settings_box.setEnabled(not running)
        self._manual_box.setEnabled(not running)
        for cb in self._port_checks.values():
            cb.setEnabled(not running)
        if running:
            for b in list(self._manual_evac.values()) + [self._manual_iso]:
                b.setChecked(False)

    # --- run ---
    def _start_clicked(self) -> None:
        ports = [p for p, cb in self._port_checks.items() if cb.isChecked()]
        if not ports:
            QtWidgets.QMessageBox.warning(self, "PFP Prep", "Select at least one port to test.")
            return
        settings = self._settings()
        if settings.pumpdown_total_seconds <= settings.evac_check_seconds:
            QtWidgets.QMessageBox.warning(self, "PFP Prep", "Total pump-down must be longer than the evac check.")
            return
        port_list = ", ".join(f"{p} ({PORTS[p].com})" for p in ports)
        if QtWidgets.QMessageBox.question(
                self, "Start leak check",
                f"Testing port(s) {port_list}.\n\n"
                "Confirm the PFP(s) are connected and gspc is not running.") != QtWidgets.QMessageBox.Yes:
            return

        path = leakrate_file_name(self._output_dir)
        self._results = {}
        self._data_path = path
        self._overview.clear()
        self._leak_plot.clear()
        self._overview.hlines = [(settings.evac_limit_psia, f"evac limit {settings.evac_limit_psia:g} psia")]
        for port in PORTS:
            for c in range(len(RESULT_COLUMNS)):
                self._table.setItem(self._row[port], c, QtWidgets.QTableWidgetItem(""))
        self._set_running(True)
        _LOGGER.info(f"Starting leak check on port(s) {port_list}; data -> {path}")

        def start():
            self._task = background_task(self._run(ports, settings, path))

        self._loop.call_soon_threadsafe(start)

    async def _run(self, ports: typing.List[int], settings: Settings, path: str) -> None:
        data_file = LeakRateFile(path)
        try:
            await LeakCheck(self._hw, settings, _UIObserver(self, data_file)).run(ports)
        except asyncio.CancelledError:
            pass
        except Exception:
            _LOGGER.error("Leak check failed", exc_info=True)
        finally:
            data_file.close()
            self._task = None
            call_on_ui(self._finished)

    def _finished(self) -> None:
        self._set_running(False)
        self._step_until = None
        self._countdown.setText("")
        self._show_summary()

    def _show_summary(self) -> None:
        results = list(self._results.values())
        # The operator already knows about an abort; don't pile a second dialog on top of it.
        if not results or any(r.status == "aborted" for r in results):
            return
        failed = [r for r in results if r.status != "pass"]
        lines = []
        for r in results:
            if r.status == "pass":
                lines.append(f"Port {r.port}: PASS - leak rate {r.leak_rate:.3f} torr/min")
            else:
                lines.append(f"Port {r.port}: {r.status.upper()} - {r.message}")
        if self._data_path:
            lines += ["", f"Data: {self._data_path}"]
        text = "\n".join(lines)
        if failed:
            QtWidgets.QMessageBox.warning(self, "Leak check FAILED", text)
        else:
            QtWidgets.QMessageBox.information(self, "Leak check passed", text)

    def _abort_clicked(self) -> None:
        if QtWidgets.QMessageBox.question(self, "Abort", "Abort the leak check? Valves will be returned to "
                                                         "a safe state.") != QtWidgets.QMessageBox.Yes:
            return

        def cancel():
            if self._task is not None:
                self._task.cancel()

        self._loop.call_soon_threadsafe(cancel)

    @property
    def running(self) -> bool:
        return self._task is not None

    # --- observer targets (UI thread) ---
    def show_step(self, port: int, text: str, until: typing.Optional[float]) -> None:
        self._step_label.setText(f"Port {port}: {text}")
        self._step_until = until

    def _tick(self) -> None:
        if self._step_until is None:
            self._countdown.setText("")
            return
        remaining = max(self._step_until - self._hw.now(), 0)
        self._countdown.setText(f"{int(remaining // 60)}:{int(remaining % 60):02d} remaining")

    def add_reading(self, r: Reading) -> None:
        key = str(r.port)
        name = f"Port {r.port}"
        self._overview.ensure_series(key, name, PORT_COLORS[r.port])
        self._overview.add_point(key, r.elapsed / 60.0, r.psia)
        if r.phase == PHASE_LEAK:
            self._leak_plot.ensure_series(key, name, PORT_COLORS[r.port])
            self._leak_plot.add_point(key, r.phase_elapsed / 60.0, r.torr)

    def show_result(self, res: PortResult) -> None:
        self._results[res.port] = res
        row = self._row[res.port]

        def put(col: int, text: str, color: typing.Optional[str] = None):
            item = QtWidgets.QTableWidgetItem(text)
            if color:
                item.setForeground(QtGui.QBrush(QtGui.QColor(color)))
                f = item.font()
                f.setBold(True)
                item.setFont(f)
            self._table.setItem(row, col, item)

        put(0, res.status.upper(), STATUS_COLORS.get(res.status))
        put(1, f"{res.p1:.3f}" if res.p1 is not None else "")
        put(2, f"{res.p2:.3f}" if res.p2 is not None else "")
        if res.evac_ok is not None:
            put(3, "PASS" if res.evac_ok else "FAIL", STATUS_COLORS["pass" if res.evac_ok else "fail"])
        if res.leak_rate is not None:
            put(4, f"{res.leak_rate:.3f}", STATUS_COLORS["pass" if res.leak_ok else "fail"])
            put(5, f"{res.leak_r2:.3f}")
            key = str(res.port)
            if key in self._leak_plot.series:
                xs = [x for x, _ in self._leak_plot.series[key].points]
                self._leak_plot.set_fit(key, res.leak_rate, res.leak_intercept, min(xs), max(xs),
                                        f"{res.leak_rate:.3f} torr/min")
        put(6, res.message)
        self._table.resizeColumnsToContents()
        self._table.horizontalHeader().setStretchLastSection(True)

    # --- manual controls ---
    def _manual_evac_clicked(self, port: int, checked: bool) -> None:
        if checked:
            # Only one evac valve open at a time
            for p, b in self._manual_evac.items():
                if p != port:
                    b.setChecked(False)
        _LOGGER.info(f"Manual: evac valve port {port} {'OPEN' if checked else 'CLOSED'}")
        self._submit(self._hw.set_evacuation_valve(port, checked))

    def _manual_iso_clicked(self, checked: bool) -> None:
        _LOGGER.info(f"Manual: vacuum valve {'ENERGIZED (pump isolated)' if checked else 'released'}")
        self._submit(self._hw.set_vacuum_isolation(checked))

    def _manual_safe(self) -> None:
        for b in list(self._manual_evac.values()) + [self._manual_iso]:
            b.setChecked(False)
        _LOGGER.info("Manual: all valves to safe state")
        self._submit(self._hw.safe_state())

    def _manual_read(self, port: int) -> None:
        async def read():
            v = await self._hw.read_manifold_pressure(port)
            if v is None:
                _LOGGER.info(f"Port {port}: pressure read failed")
            else:
                _LOGGER.info(f"Port {port}: manifold pressure {v:.3f} psia ({v * 51.71493:.2f} torr)")

        self._submit(read())

    def closeEvent(self, event) -> None:
        if self.running:
            if QtWidgets.QMessageBox.question(self, "Quit", "A leak check is running. Abort it and quit?") \
                    != QtWidgets.QMessageBox.Yes:
                event.ignore()
                return
            self._loop.call_soon_threadsafe(lambda: self._task and self._task.cancel())
        event.accept()


class SimulatorPanel(QtWidgets.QWidget):
    """Controls for the simulated manifold."""

    def __init__(self, sim: SimulatedHardware):
        super().__init__()
        self._sim = sim
        self.setWindowTitle("PFP Prep Simulator")
        form = QtWidgets.QFormLayout(self)

        speed = QtWidgets.QDoubleSpinBox(self)
        speed.setRange(0.5, 200)
        speed.setValue(sim.speed)
        speed.setSuffix(" x")
        speed.valueChanged.connect(sim.set_speed)
        form.addRow("Clock speed:", speed)

        leak = QtWidgets.QDoubleSpinBox(self)
        leak.setRange(0, 10)
        leak.setDecimals(3)
        leak.setSingleStep(0.02)
        leak.setValue(sim.leak_rate_torr_per_min)
        leak.setSuffix(" torr/min")
        leak.valueChanged.connect(lambda v: setattr(sim, "leak_rate_torr_per_min", v))
        form.addRow("Leak rate:", leak)

        tau = QtWidgets.QDoubleSpinBox(self)
        tau.setRange(0.5, 600)
        tau.setValue(sim.pump_time_constant)
        tau.setSuffix(" s")
        tau.setToolTip("Pump-down time constant; ~20 s or more makes the 30 s evacuation check fail")
        tau.valueChanged.connect(lambda v: setattr(sim, "pump_time_constant", v))
        form.addRow("Pump time constant:", tau)

        for port in PORTS:
            cb = QtWidgets.QCheckBox("PFP connected", self)
            cb.setChecked(sim.pfp_present[port])
            cb.toggled.connect(lambda v, p=port: sim.pfp_present.__setitem__(p, v))
            vent = QtWidgets.QPushButton("Vent", self)
            vent.clicked.connect(lambda _=False, p=port: sim.vent(p))
            row = QtWidgets.QHBoxLayout()
            row.addWidget(cb)
            row.addWidget(vent)
            form.addRow(f"Port {port}:", row)

        self._state = QtWidgets.QLabel(self)
        self._state.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        form.addRow(self._state)

        timer = QtCore.QTimer(self)
        timer.timeout.connect(self._refresh)
        timer.start(250)

    def _refresh(self) -> None:
        s = self._sim
        lines = [f"SSV position:     {s.ssv}",
                 f"Vacuum isolated:  {'YES' if s.vacuum_isolated else 'no'}"]
        for port in PORTS:
            lines.append(f"Port {port:>2}: evac {'OPEN  ' if s.evac_open(port) else 'closed'}  "
                         f"{s.pressure(port):8.4f} psia")
        self._state.setText("\n".join(lines))
