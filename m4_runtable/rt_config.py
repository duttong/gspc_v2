"""Settings for m4_runtable.

Defaults are for the M4 Windows PC. A JSON file can override any key:
  m4_runtable.json next to this script, or the file named by --config.
On catsdata, use --config catsdata.json so nothing is written into the live
MassHunter folders.
"""
import copy
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

DEFAULTS = {
    # Where Save writes. Relative paths are taken from the folder of the config file.
    # In file names {run} is the run date as MMDDYY plus the run suffix (063026, 063026b);
    # {mmddyy} is the date alone.
    "gspc_dir": r"D:\MassHunter\GCMS\GSPC Sequences",
    "masshunter_seq_dir": r"D:\MassHunter\GCMS\1\sequence",
    "runs_dir": r"D:\MassHunter\GCMS\GSPC Sequences\runtables",
    "gspc_file": "{run}_seq.txt",
    "masshunter_file": "{run}.sequence.xml",
    "masshunter_data_dir": "D:\\MassHunter\\GCMS\\1\\data\\bd{run}\\",
    "datafile_prefix": "bd",
    # Data file name for rows run with a scan method (e.g. 241b_120126_1).
    "scan_datafile": "241b_{run}_{n}",

    # GSPC's task registry (gspc_v2 gspc/tasks/__init__.py). Save refuses a task GSPC
    # does not know. Empty = look in the usual places (see rt_gspc.py).
    "gspc_tasks_file": "",

    # db_utils location (the folder holding db_utils/). Empty = the platform default.
    "db_src": "",

    # Acquisition methods offered for a sequence row. The first is the default.
    "methods": [
        "VSLSX_05Dec2023_MADLYM4",
        "SCAN_05Dec2023.M",
        "VSLSX_05Dec2023_MADLYM4_113a_mz153.M",
        "VSLSX_05Dec2023_MADLYM4_245_114a.M",
    ],
    "scan_method": "SCAN_05Dec2023.M",

    # SSV ports, as gspc_v2 registers its tasks (gspc/tasks/__init__.py).
    "tank_ports": [2, 13, 14, 15, 16],
    "flask_ports": [1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
    "pfp_ports": [1, 12],            # flask ports that can take a PFP instead
    "pfp_flasks": 12,
    # COM port of the PFP on each SSV port (gspc/hw/instrument.py), for "Detect PFPs"
    "pfp_com": {"1": "COM4", "12": "COM5"},
    "pfp_baud": 9600,
    "zero_port": 2,
    "zero_name": "zero air",
    "std_port": 14,

    # Standard run pattern ("Build standard run").
    "cal_order": [13, 15, 16],       # cal tanks, run in this order then reversed at the end
    "sample_order": [3, 4, 5, 6, 1, 7, 8, 9, 10, 11, 12],
    "pfp_order": [5, 1, 7, 11, 3, 9, 2, 8, 12, 6, 10, 4],
    "pfp_group": 3,                  # PFP flasks between standards
    "zero_start": 1,
    "std_start": 3,
    "tank_injections": 3,
    "flask_injections": 2,
    "pfp_injections": 1,
    "zero_end": 2,
    "scan_at_end": True,             # last zero-air row uses scan_method

    "cycle_minutes": 22.25,          # gspc CYCLE_SECONDS
    # A flask event this many days before the run is flagged as old.
    "flask_age_warn_days": 365,
    "pfp_max_lag_days": 120,
    "pfp_trip_days": 14,             # PFP events this close to the newest one are one trip
    "ccgg_max_age_days": 730,
    # A scanned cylinder is a test's control if it was the source of a test this recent.
    "test_control_days": 180,
    # GCwerks keeps this many characters of a sample name (longer ones are cut).
    "max_name_length": 30,
}


def load_config(path=None):
    cfg = copy.deepcopy(DEFAULTS)
    candidates = [Path(path)] if path else [HERE / "m4_runtable.json"]
    for p in candidates:
        if p.is_file():
            with open(p, encoding="utf-8") as f:
                user = json.load(f)
            cfg.update({k: v for k, v in user.items() if not k.startswith("_")})
            cfg["_config_file"] = str(p)
            break
        elif path:
            sys.exit(f"Config file not found: {p}")
    base = Path(cfg.get("_config_file", HERE / "x")).resolve().parent
    for key in ("gspc_dir", "masshunter_seq_dir", "runs_dir", "gspc_tasks_file"):
        if cfg.get(key):
            cfg[key] = resolve_path(cfg[key], base)
    return cfg


def resolve_path(p, base):
    """~ expanded; a relative path is taken from base. A Windows path with a
    drive letter (D:\\...) counts as absolute on any system."""
    from pathlib import PureWindowsPath
    if PureWindowsPath(p).drive:
        return p
    q = Path(p).expanduser()
    return str(q if q.is_absolute() else base / q)
