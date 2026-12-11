# M4 Run Table

Part of the gspc_v2 repository (`m4_runtable/`), next to the GSPC it writes
task files for. It is a separate program with its own requirements; GSPC
doesn't import it. (Before 2026-12-11 it was the Mstar_RunTable repository.)

Builds the run sequence for the M4 mass spec. Scott scans what is connected
to each SSV port. The program checks each flask, tank and PFP against the HATS
database and names it. He builds the sequence and presses Save, which writes:

| File | For | Default location (Windows) |
|---|---|---|
| `MMDDYY_seq.txt` | GSPC (gspc_v2 task file: `Tank 14`, `Flask 3`, `PFP12 Flask 5`, ...) | `D:\MassHunter\GCMS\GSPC Sequences` |
| `MMDDYY.sequence.xml` | MassHunter (Agilent `SequenceTableDataSet`, as MassHunter saves it) | `D:\MassHunter\GCMS\1\sequence` |
| `MMDDYY_runtable.json` | this program (Open... reloads it) | `...\GSPC Sequences\runtables` |

The two sequence files have the same rows in the same order: GSPC row N is
MassHunter row N (Vial = SSV port). The Run date is the PC's local date, as
Scott names his files. For a second run on the same day, type a suffix next to
the date (`b`): all names follow, `063026b_seq.txt`, `063026b.sequence.xml`,
and data folder `bd063026b` (itxbin reads any `bdMMDDYY...` folder).

## Using it

1. **Scan the ports.** Scan a port label (`SSV1-14`), then the flask, tank or
   PFP on it. The row turns green (checked), yellow (check the note) or red
   (not found). You can also click a port row and scan, or type into the
   Scanned column. Tanks are reloaded from the last saved run because they
   rarely move. Port 2 is zero air.
   - Flask: the HATS flask number (`4603` gives `smo 27 oct 26 #4603-31227`) or
     a CCGG id (`C14#15` gives `grf 13 may 26 #C14#15`). Warnings: flask
     already run on M4, filled over a year ago, same flask on two ports. The
     pair partner is shown.
   - Tank: the serial (`esx-3608`), checked against `reftank.fill`. For cal tanks,
     set Label (Grav, Ref, Drift, ...). Each block gets its letter:
     `sx-3561     Grav A`, and so on.
   - Equipment tests (omi equipment test pages): a flask whose fill event is
     part of a test is named the way Scott names it, `t1093_7187`. Scanning a
     test's source cylinder (on any port) names it `t1093_control`. If that
     cylinder fed several tests, it takes the test whose flasks are connected
     (yellow until then). A `tNNNN_...` label typed in is checked against the
     tests and kept as typed. itxbin loads `tNNNN_` labels as Test runs (run type
     10, test_num NNNN). Controls run 3x at the start and end, like cal tanks.
     A test flask already run on M4 is flagged whether it ran under a test label
     (`t1110_0073` counts as flask 73) or as an ordinary flask (its fill event).
   - Test tracker (the Test box under the date): type a test number (`T1110`),
     or scan a test flask or control and it opens by itself. It lists the
     test's control and every test flask: green = run on M4 (date), yellow =
     connected now (port) or run with fewer than 2 injections, grey = not run.
     Hover a box for its runs. M4 runs are found by test label (leading zeros
     ignored, `...#7036-1798` names flask 7036, a control typed as its cylinder
     id counts) and by fill event (test flasks run as ordinary flasks). A run
     shows only after itxbin has loaded it: press Reload. Close hides it; a scan
     doesn't open a closed test again.
   - Names longer than 30 characters get a warning on Save: GCwerks cuts them
     (`t1057_bld 21 apr 26 #7047-17982` was stored as `...#7047-1798`).
   - PFP (ports 1 and 12, one or two): scan the package number. On those ports
     a 4-digit number that isn't a HATS flask (or is one last filled over a year
     ago) but is a PFP sampled in the last 120 days becomes the PFP. Otherwise
     set Type to PFP, or scan `3104-FP`. **Detect PFPs** asks the PFPs on COM4
     (port 1) and COM5 (port 12) for their serial numbers, as GSPC talks to them,
     and checks them against the scan. If they agree it says "confirmed". If they
     don't (`PFP 3104 answers on port 1 but was scanned on port 12`), it asks
     before changing anything. On Yes, each PFP goes to the port it answered on,
     its sequence rows go with it, and rows of a flask scanned where a PFP really
     is are removed (Ctrl+Z undoes). A port with no PFP answering leaves a scanned
     PFP as is. Close GSPC first, since it holds those ports. Not yet tried on the
     M4 hardware. Names come from the package's latest sampling trip
     (`bld 23 nov 26 #5-3104`). With one PFP, the other port takes a flask.
   - PFP flasks panel (under the ports): 12 buttons per PFP. Click one to take
     that flask out of the run or put it back. All / Sampled / None set them all.
     Flasks not filled on the latest trip start out. The sequence follows:
     the PFP's block is rebuilt in place so the groups of 3 between standards stay
     even. If other samples were moved in among its rows, only that flask's
     rows are added or removed. Setting Type back to flask removes the PFP's rows.
2. **Build standard run.** This makes Scott's usual pattern from what is
   connected: zero, std x3, each cal tank x3 + std, each flask x2 + std (PFPs
   in groups of 3 + std), the cal tanks again in reverse, then zero x2 (the
   last one runs the scan method). With the 12/01 ports it gives
   `GSPC Sequences/120126_seq.txt` exactly.
3. **Edit.** Drag a port from the left into the sequence to run it again: it
   adds its injections, plus the std if "with std after" is ticked. Drag rows
   to reorder them. Delete removes, Duplicate copies, + Std inserts a
   standard. Double-click Method to change it (applies to all selected rows).
   Ctrl+Z undoes. Start times assume 22.25 min per run.
4. **Save** (Ctrl+S). Save refuses empty ports, the same flask on two ports,
   and any task GSPC doesn't know. It lists the warnings first and asks before
   overwriting.
   - GSPC's task names are read from `gspc/tasks/__init__.py` of the same
     gspc_v2 checkout (parsed, not run), or from `gspc_tasks_file` if set. If it
     isn't found, the status line says so and Save warns that the names weren't
     checked.
   - Autosave: every change is written to `runtables/autosave_runtable.json`. If
     the program closes without saving, it offers to restore that work at the
     next start. A Save removes it.

Port labels: QR codes read `SSV1-<port>`, port 1 to 16 (`SSV1-14`). SSV1 is
the M4 stream select valve; a second valve (SSV2) may come for more flasks, and
until it is set up an `SSV2-...` label is refused. `PORT 14`, `P14` and
`SSV-14` also work, as valve 1. A bare number is always read as a flask number.

## Running

Windows (M4 PC): `m4_runtable\m4_runtable.ps1` in the gspc_v2 checkout (uses the `flaskq` conda env, as
m4_flaskquery does, with W: mapped; `conda env create -f environment-flaskq.yml`
at the top of the repo makes it, `conda env update -f ...` adds what's missing). `requirements.txt` lists what it needs:
PyQt5, pyserial and a MySQL driver for db_utils (PyMySQL or mysqlclient).
pyserial is only for Detect PFPs; if it's missing, the status line says so at
startup. To add it: `conda activate flaskq`, then `pip install pyserial`.
For the first tries use `m4_runtable_test.ps1` (or `m4_runtable.ps1 -Test`).
It uses `windows_test.json`, which saves to `test_output` next to the program
instead of the MassHunter folders, and the window title says TEST.

First try on the M4 PC:
1. Run `m4_runtable_test.ps1`. Check that the title says TEST, the DB is
   connected, and the status line doesn't say GSPC's task list is missing
   (else set `gspc_tasks_file` in `windows_test.json`).
2. Scan or type the current ports, Build standard run, Save.
3. Load `test_output\1\sequence\MMDDYY.sequence.xml` in MassHunter without
   running it, and compare with a sequence Scott made by hand. Load
   `test_output\GSPC Sequences\MMDDYY_seq.txt` in GSPC the same way.
4. Then use `m4_runtable.ps1` for real runs.

catsdata (testing; needs X, `ssh -Y`). This writes to `m4_runtable/test_output`:

```bash
cd ~/gspc_v2/m4_runtable && python3 m4_runtable.py --config catsdata.json
```

`--offline` skips the database. Names are then not checked and can be typed in.

## Settings

`rt_config.py` holds the defaults: ports, standard-run pattern, methods,
paths, data file names. To override any of them, add an `m4_runtable.json`
next to the script, or name a file with `--config`. Relative paths in a
settings file are taken from that file's folder. `window_label` adds a note
to the window title. Keep `tank_ports`,
`flask_ports` and `pfp_ports` in step with `gspc/tasks/__init__.py`:
`test_tasks_match_this_gspc` fails if the run table could write a task GSPC
doesn't register.

## Tests

```bash
python -m pytest tests
```

The tests rebuild Scott's 2026-12-01 run (`tests/fixtures`) and compare both
files.
