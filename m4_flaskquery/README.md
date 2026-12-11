# M4 Flask Query

Part of the gspc_v2 repository (`m4_flaskquery/`); before 2026-12-11 it was
the m4_flaskquery repository. m4_runtable (next door) makes these names
itself when a flask is scanned.

A small PyQt desktop tool for looking up flask fill metadata by flask number. Given a flask number and an analysis date, it finds the most recent matching flask event in the HATS database and displays the site code, fill date, and pair ID — along with a combined string formatted for quick copy/paste into other tools.

## Files

- **flaskquery.py** — main application, built with PyQt5.

## Requirements

- Python 3
- The `flaskq` conda env: `conda env create -f ../environment-flaskq.yml` (PyQt5, PyMySQL)
- Access to the `db_utils` package (`W:\src\db` on Windows, `/Volumes/ccg/src/db/` on a Mac) and read access to the `hats` database (via `db_conn.HATS_ng()`)

## Usage

```bash
python3 flaskquery.py
```

On the M4 PC: `m4_flaskquery\flaskquery.ps1` (activates `flaskq`).

Enter a flask number and an analysis date, then click **Query** (or press Enter in the flask number field). The tool queries `hats.hatsflask_event_view` for the most recent event prior to the analysis date matching that flask ID, and populates:

- **Site Code**
- **Fill Date**
- **Pair ID**
- **Combined** — a lowercased `site filldate #flasknumber-pairid` string, auto-selected for easy copying.

## Data source

Queries run against the `hats.hatsflask_event_view` view (columns include `site`, `pair_id`, `flask_id`, `ev_datetime`), which replaced the deprecated `hats.Status_MetData` table.
