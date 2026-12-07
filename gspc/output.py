import logging
import typing
import threading
import atexit
import os
import re
from pathlib import Path


_lock = threading.Lock()
_log_file: typing.Optional[str] = None
_data_file: typing.Optional[str] = None

# Buffered cycle data while neither the data file nor its recovery sidecar can
# be written.  The normal Windows case is the operator viewing the .xl file in
# Excel, which blocks the primary file but still permits an immediate write to
# the sidecar.
_pending_header: typing.Optional[str] = None
_pending_data: typing.List[str] = []

_data_locked_alert_active = False
_recovery_file_active = False
_lock_alert_handler: typing.Optional[typing.Callable[[str, bool], None]] = None


def set_lock_alert_handler(handler: typing.Optional[typing.Callable[[str, bool], None]]) -> None:
    """Register a non-blocking callback invoked when the data file becomes
    locked by another program or recovers. Called with (message, recovered)."""
    global _lock_alert_handler
    _lock_alert_handler = handler


def _fire_alert(message: str, recovered: bool) -> None:
    handler = _lock_alert_handler
    if handler is None:
        return
    try:
        handler(message, recovered)
    except Exception:
        pass


def _recovery_file_name() -> typing.Optional[str]:
    if _data_file is None:
        return None
    return _data_file + ".recovery"


def _on_locked(recovery_saved: bool) -> None:
    global _data_locked_alert_active
    if _data_locked_alert_active:
        return
    _data_locked_alert_active = True
    if recovery_saved:
        message = (
            "The output file is open in another program:\n\n"
            f"{_data_file}\n\n"
            "Completed rows are being saved immediately to:\n\n"
            f"{_recovery_file_name()}\n\n"
            "Close the output file to resume normal writing."
        )
    else:
        message = (
            "Neither the output file nor its recovery file could be written:\n\n"
            f"{_data_file}\n\n{_recovery_file_name()}\n\n"
            "Completed rows are being held in memory. Close the output file "
            "or correct the folder problem as soon as possible."
        )
    _fire_alert(message, False)


def _on_recovered() -> None:
    global _data_locked_alert_active
    if not _data_locked_alert_active:
        return
    _data_locked_alert_active = False
    if _recovery_file_active:
        message = (
            "The output data file is writable again. New rows will be written "
            "normally. Rows collected while it was locked remain in:\n\n"
            f"{_recovery_file_name()}"
        )
    else:
        message = "Output data file is writable again. Buffered data has been written."
    _fire_alert(message, True)


def _write_pending_to_open_file(f) -> None:
    """Write, but do not clear, pending values.

    Callers clear the pending values only after the file has closed without an
    exception. This prevents a late flush/close error from losing the buffer.
    """
    if _pending_header is not None and f.tell() == 0:
        f.write(_pending_header)
        f.write("\n")
    for buffered in _pending_data:
        f.write(buffered)
        f.write("\n")


def _clear_pending() -> None:
    global _pending_header, _pending_data
    _pending_header = None
    _pending_data = []


def _sync_file(f) -> None:
    """Push a completed row through Python and the OS disk cache."""
    f.flush()
    os.fsync(f.fileno())


def _flush_pending_to_recovery() -> bool:
    global _recovery_file_active
    if _data_file is None:
        return False
    sidecar = _recovery_file_name()
    try:
        with open(sidecar, "a+") as f:
            _write_pending_to_open_file(f)
            _sync_file(f)
    except OSError:
        # Keep the in-memory copy so a later primary or recovery write can
        # still save it.
        return False
    _clear_pending()
    _recovery_file_active = True
    return True


def log_message(line: str):
    with _lock:
        if _log_file is None:
            return
        try:
            with open(_log_file, "at+") as f:
                f.write(line)
                f.write("\n")
        except PermissionError:
            # Log file is locked by another program; drop this line.
            # Do not call into logging from here — log_message is itself a
            # logging sink and would recurse.
            pass


def install_output_log_handler():
    class _Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            log_message(self.format(record))
    log_format = logging.Formatter('%(asctime)s: %(message)s')
    log_handler = _Handler()
    log_handler.setFormatter(log_format)
    log_handler.setLevel(logging.INFO)
    root_logger = logging.getLogger()
    root_logger.addHandler(log_handler)


class CycleData:
    def __init__(self):
        self.data: typing.Dict[str, str] = dict()

    @staticmethod
    def write(line: str):
        global _pending_data
        with _lock:
            if _data_file is None:
                return
            try:
                with open(_data_file, "a+") as f:
                    _write_pending_to_open_file(f)
                    f.write(line)
                    f.write("\n")
                    _sync_file(f)
            except OSError:
                _pending_data.append(line)
                recovery_saved = _flush_pending_to_recovery()
                _on_locked(recovery_saved)
                return
            _clear_pending()
            _on_recovered()

    @staticmethod
    def header(line: str):
        global _pending_header
        with _lock:
            if _data_file is None:
                return
            try:
                with open(_data_file, "a+") as f:
                    if f.tell() == 0:
                        f.write(line)
                        f.write("\n")
                    _write_pending_to_open_file(f)
                    _sync_file(f)
            except OSError:
                if _pending_header is None:
                    _pending_header = line
                return
            _clear_pending()
            _on_recovered()

    @staticmethod
    def current_file_name() -> typing.Optional[str]:
        with _lock:
            return _data_file

    def finish(self):
        pass

    def abort(self, message: typing.Optional[str] = None):
        pass


_active_cycle: typing.Optional[CycleData] = None


def begin_cycle(data: CycleData):
    global _active_cycle
    with _lock:
        _active_cycle = data


def complete_cycle():
    global _active_cycle
    with _lock:
        data: typing.Optional[CycleData] = _active_cycle
        _active_cycle = None
    if data is None:
        return
    data.finish()


def abort_cycle(message: typing.Optional[str]):
    global _active_cycle
    with _lock:
        data: typing.Optional[CycleData] = _active_cycle
        _active_cycle = None
    if data is None:
        return
    data.abort(message)


def set_output_name(name: typing.Optional[str]):
    global _log_file
    global _data_file
    global _pending_header, _pending_data, _data_locked_alert_active, _recovery_file_active
    with _lock:
        # Flush any buffered data to the previous file (or its recovery sidecar)
        # before switching, so a rename mid-run doesn't lose buffered samples.
        if (_pending_header is not None or _pending_data) and _data_file is not None:
            try:
                with open(_data_file, "a+") as f:
                    _write_pending_to_open_file(f)
                    _sync_file(f)
                _clear_pending()
            except OSError:
                _flush_pending_to_recovery()
        _data_locked_alert_active = False
        _recovery_file_active = False
        if not name:
            _log_file = None
            _data_file = None
            return
        _log_file = name + ".txt"
        _data_file = name + ".xl"


def _flush_pending_at_exit() -> None:
    """Final attempt to flush buffered cycle data when the program exits.
    Falls back to a sidecar recovery file if the primary is still locked."""
    with _lock:
        if _pending_header is None and not _pending_data:
            return
        if _data_file is not None:
            try:
                with open(_data_file, "a+") as f:
                    _write_pending_to_open_file(f)
                    _sync_file(f)
                _clear_pending()
                return
            except OSError:
                pass
        _flush_pending_to_recovery()


atexit.register(_flush_pending_at_exit)


# M4 run tables (m4_runtable) name the task file MMDDYY_seq.txt, with a letter
# for a second run that day (120726b_seq.txt); that run's output is bdMMDDYY[b].
_RUN_TASK_FILE = re.compile(r"(\d{6}[a-z]?)_seq", re.IGNORECASE)


def run_output_name(task_file: str, current: typing.Optional[str]) -> typing.Optional[str]:
    """The output base (no extension) a run table's task file should write to,
    or None when the task file isn't a run table or the output already fits.

    The new name goes in the current output's folder; with no output set,
    just the name is returned (no folder)."""
    m = _RUN_TASK_FILE.fullmatch(Path(task_file).stem)
    if not m:
        return None
    want = "bd" + m.group(1).lower()
    if not current:
        return want
    cur = Path(current)
    if cur.name.lower() == want:
        return None
    return str(cur.parent / want)
