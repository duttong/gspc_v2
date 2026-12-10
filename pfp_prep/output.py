"""CSV output for leak-check runs.

Files go next to gspc's thermocouple logs: gspc writes temps_<datetime>.csv into the directory of its
current output file (QSettings NOAA_GML/GSPC "outputName"), so pfp_prep defaults to the same place.
"""
import datetime
import logging
import os
import typing

from .procedure import Reading

_LOGGER = logging.getLogger(__name__)

HEADER = "datetime,port,phase,elapsed_s,phase_elapsed_s,pressure_psia,pressure_torr\n"


def gspc_output_directory() -> typing.Optional[str]:
    """Directory gspc is currently writing to (where its temps_*.csv files land), if any."""
    from PyQt5 import QtCore
    name = QtCore.QSettings("NOAA_GML", "GSPC").value("outputName", "", str)
    if not name:
        return None
    directory = os.path.dirname(name)
    if directory and os.path.isdir(directory):
        return directory
    return None


def default_output_directory() -> str:
    return gspc_output_directory() or os.path.expanduser("~")


def leakrate_file_name(directory: str, when: typing.Optional[datetime.datetime] = None) -> str:
    when = when or datetime.datetime.now()
    # Same timestamp style as gspc's temps_YYYY-MM-DD-HHMMSS.csv
    return os.path.join(directory, f"pfp_leakrate_{when.strftime('%Y-%m-%d-%H%M%S')}.csv")


class LeakRateFile:
    """One CSV per run, every reading appended and flushed as it arrives."""

    def __init__(self, path: str):
        self.path = path
        self._file: typing.Optional[typing.TextIO] = None
        try:
            self._file = open(path, "w", newline="")
            self._file.write(HEADER)
            self._file.flush()
        except OSError:
            _LOGGER.error(f"Cannot create {path}; readings will not be saved", exc_info=True)
            self._file = None

    def write(self, r: Reading) -> None:
        if self._file is None:
            return
        try:
            self._file.write(f"{r.timestamp.strftime('%Y-%m-%d %H:%M:%S')},{r.port},{r.phase},"
                             f"{r.elapsed:.1f},{r.phase_elapsed:.1f},{r.psia:.4f},{r.torr:.3f}\n")
            self._file.flush()
        except OSError:
            _LOGGER.warning(f"Write to {self.path} failed", exc_info=True)

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
