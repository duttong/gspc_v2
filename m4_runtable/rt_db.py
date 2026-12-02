"""HATS database lookups for scanned flasks, tanks and PFPs.

Connection as in m4_flaskquery/flaskquery.py: db_utils from the W: drive on
Windows (with stand-ins for the Unix-only modules ccg_config imports),
/ccg/src/db on Linux.
"""
import os
import re
import sys
import types
from datetime import datetime, timedelta

from rt_model import (OK, WARN, BAD, HATS_FLASK_RE, CCGG_FLASK_ID_RE, PFP_PACKAGE_RE,
                      TEST_LABEL_RE, PortSample)

M4_INST = 192


def default_db_src():
    if sys.platform == "win32":
        return "W:\\src\\db"
    for p in ("/ccg/src/db", "/Volumes/ccg/src/db"):
        if os.path.isdir(p):
            return p
    return "/ccg/src/db"


def _install_posix_shims():
    try:
        import pwd  # noqa: F401
    except ImportError:
        import getpass

        class _PwEntry:
            pw_name = getpass.getuser()
            pw_dir = os.path.expanduser("~")

        pwd = types.ModuleType("pwd")
        pwd.getpwuid = lambda uid: _PwEntry
        pwd.getpwnam = lambda name: _PwEntry
        sys.modules["pwd"] = pwd
    if not hasattr(os, "geteuid"):
        os.geteuid = lambda: 1000
    if not hasattr(os, "getuid"):
        os.getuid = lambda: 1000


def connect(db_src=""):
    db_src = db_src or default_db_src()
    _install_posix_shims()
    if db_src not in sys.path:
        sys.path.append(db_src)
    import db_utils.db_conn as db_conn
    ccg_config = sys.modules.get("ccg_config")
    if ccg_config is not None:
        cnf = os.path.join(db_src, "db_utils", ".db_rw.cnf")
        if cnf not in ccg_config.DB_RW_CNFS:
            ccg_config.DB_RW_CNFS = tuple(ccg_config.DB_RW_CNFS) + (cnf,)
    return db_conn.HATS_ng()


def fmt_date(d):
    """'27 oct 26', as flaskquery and Scott's sample names."""
    return d.strftime("%d %b %y").lower()


class Lookup:
    """Fills a PortSample from a scan. db=None works offline (names unverified)."""

    def __init__(self, db, cfg):
        self.db = db
        self.cfg = cfg

    def q(self, sql, args=()):
        return self.db.doquery(sql, args) or []

    # ---- dispatch -------------------------------------------------------
    def fill(self, ps: PortSample, text: str, run_date: datetime):
        text = text.strip()
        ps.clear()
        ps.scanned = text
        if ps.kind == "tank":
            return self.tank(ps, text)
        if ps.kind == "pfp" or (ps.port in self.cfg["pfp_ports"] and re.search(r"(?i)fp", text)
                                and PFP_PACKAGE_RE.match(text)):
            ps.kind = "pfp"
            return self.pfp(ps, text, run_date)
        if TEST_LABEL_RE.match(text):
            ps.name, ps.status, ps.info = text.lower(), WARN, "test label, not checked"
            return ps
        if HATS_FLASK_RE.match(text):
            return self.hats_flask(ps, text.lstrip("0") or "0", run_date)
        if CCGG_FLASK_ID_RE.match(text):
            return self.ccgg_flask(ps, text, run_date)
        ps.name, ps.status, ps.info = text, BAD, "not a flask number"
        return ps

    # ---- flasks ---------------------------------------------------------
    def hats_flask(self, ps, flask, run_date):
        ps.flask_id = flask
        if self.db is None:
            ps.status, ps.info = BAD, "offline: not checked, type the name"
            return ps
        day_after = (run_date + timedelta(days=1)).strftime("%Y-%m-%d")
        rows = self.q("""
            SELECT event_num, site, pair_id, ev_datetime FROM hats.hatsflask_event_view
            WHERE ev_datetime < %s AND flask_id = %s
            ORDER BY ev_datetime DESC LIMIT 1""", (day_after, flask))
        if not rows:
            ps.status, ps.info = BAD, f"flask {flask}: no fill event in the HATS DB"
            return ps
        r = rows[0]
        ps.pair_id, ps.event_num = int(r["pair_id"]), int(r["event_num"])
        ev = r["ev_datetime"]
        ps.name = f"{r['site'].lower()} {fmt_date(ev)} #{flask}-{ps.pair_id}"
        info = [f"{r['site']} {ev:%Y-%m-%d}, pair {ps.pair_id}"]
        warns = []
        age = (run_date - ev).days
        if age > self.cfg["flask_age_warn_days"]:
            warns.append(f"filled {age} days ago")
        ran = self.q("""
            SELECT COUNT(*) AS n, MAX(run_time) AS last FROM hats.ng_analysis
            WHERE inst_num = %s AND hatsflask_event_num = %s""", (M4_INST, ps.event_num))
        if ran and ran[0]["n"]:
            last = ran[0]["last"]
            # injections from an earlier run (not today's)
            if last and last.date() < run_date.date():
                warns.append(f"already run on M4 {last:%Y-%m-%d}")
        partner = self.q("""
            SELECT flask_id FROM hats.hatsflask_event_view
            WHERE pair_id = %s AND flask_id <> %s""", (ps.pair_id, flask))
        if partner:
            info.append("partner " + ", ".join(str(p["flask_id"]) for p in partner))
        ps.status = WARN if warns else OK
        ps.info = "; ".join(warns + info)
        ps.detail = f"event {ps.event_num}"
        return ps

    def ccgg_flask(self, ps, fid, run_date):
        ps.flask_id = fid
        if self.db is None:
            ps.status, ps.info = BAD, "offline: not checked, type the name"
            return ps
        d = run_date.strftime("%Y-%m-%d")
        rows = self.q("""
            SELECT e.num, e.id, e.date, s.code AS site
            FROM ccgg.flask_event e JOIN gmd.site s ON s.num = e.site_num
            WHERE e.id = %s AND e.date <= %s AND e.date >= DATE_SUB(%s, INTERVAL %s DAY)
            ORDER BY e.date DESC, e.num DESC LIMIT 1""",
                      (fid, d, d, self.cfg["ccgg_max_age_days"]))
        if not rows:
            ps.status, ps.info = BAD, f"{fid}: no HATS flask or CCGG event"
            return ps
        r = rows[0]
        ps.flask_id, ps.event_num = r["id"], int(r["num"])
        ps.name = f"{r['site'].lower()} {fmt_date(r['date'])} #{r['id']}"
        ps.status, ps.info = OK, f"CCGG flask, {r['site']} {r['date']:%Y-%m-%d}, event {r['num']}"
        return ps

    # ---- PFP ------------------------------------------------------------
    def pfp(self, ps, text, run_date):
        m = PFP_PACKAGE_RE.match(text)
        n = self.cfg["pfp_flasks"]
        ps.kind = "pfp"
        if not m:
            ps.status, ps.info = BAD, f"{text}: not a PFP package number"
            return ps
        pkg = m.group(1)
        ps.pfp_package = pkg
        ps.name = f"PFP {pkg}"
        ps.pfp_names = [f"#{i}-{pkg}" for i in range(1, n + 1)]
        ps.pfp_status = [BAD] * n
        if self.db is None:
            ps.status, ps.info = BAD, "offline: PFP events not checked"
            return ps
        d = run_date.strftime("%Y-%m-%d")
        rows = self.q("""
            SELECT e.num, e.id, e.date, s.code AS site
            FROM ccgg.flask_event e JOIN gmd.site s ON s.num = e.site_num
            WHERE e.id LIKE %s AND e.date <= %s AND e.date >= DATE_SUB(%s, INTERVAL %s DAY)
            ORDER BY e.date DESC, e.num DESC""",
                      (f"{pkg}-%", d, d, self.cfg["pfp_max_lag_days"]))
        # Only the package's latest trip: a flask not filled on it would otherwise
        # pick up its event from the trip before.
        trip_days = self.cfg["pfp_trip_days"]
        newest = rows[0]["date"] if rows else None
        found = {}
        for r in rows:
            if (newest - r["date"]).days > trip_days:
                continue
            try:
                i = int(str(r["id"]).split("-")[-1])
            except ValueError:
                continue
            found.setdefault(i, r)      # newest first
        sites = set()
        for i in range(1, n + 1):
            r = found.get(i)
            if r:
                ps.pfp_names[i - 1] = f"{r['site'].lower()} {fmt_date(r['date'])} #{i}-{pkg}"
                ps.pfp_status[i - 1] = OK
                sites.add(r["site"])
        nfound = sum(s == OK for s in ps.pfp_status)
        if nfound == 0:
            ps.status, ps.info = BAD, f"PFP {pkg}: no sampling events in the last {self.cfg['pfp_max_lag_days']} days"
        else:
            dates = sorted(found[i]["date"] for i in found if i <= n)
            span = f"{dates[0]:%Y-%m-%d}" + (f" to {dates[-1]:%Y-%m-%d}" if dates[-1] != dates[0] else "")
            ps.status = OK if nfound == n else WARN
            ps.info = f"PFP {pkg}, {'/'.join(sorted(sites))} {span}, {nfound} of {n} flasks sampled"
            if nfound < n:
                skipped = [str(i) for i in range(1, n + 1) if ps.pfp_status[i - 1] != OK]
                ps.info += f" (not sampled: {', '.join(skipped)})"
        ps.detail = "\n".join(ps.pfp_names)
        return ps

    # ---- tanks ----------------------------------------------------------
    SX_RE = re.compile(r"(?i)\b(?:e)?sx[\s_-]*([0-9]{3,})(?![0-9])")
    DIG_RE = re.compile(r"([0-9]{4,})")

    def tank(self, ps, text):
        low = text.lower()
        if "zero" in low:
            ps.name, ps.status, ps.info = self.cfg["zero_name"], OK, "zero air"
            return ps
        ps.name = low
        if self.db is None:
            ps.status, ps.info = WARN, "offline: tank not checked"
            return ps
        # As m4_samplogs.port_key / lookup_fill_serial
        m = self.SX_RE.search(low)
        key = f"sx-{m.group(1)}" if m else None
        if key is None:
            m = self.DIG_RE.search(low)
            key = m.group(1) if m else low
        rows = self.q("""
            SELECT serial_number, code, date FROM reftank.fill
            WHERE serial_number LIKE %s ORDER BY date DESC, idx DESC""", (f"%{key}%",))
        serials = list(dict.fromkeys(r["serial_number"] for r in rows))
        if not serials:
            ps.status, ps.info = WARN, f"{text}: no fill record in reftank.fill"
        elif len(serials) > 1:
            ps.status, ps.info = WARN, f"matches several tanks: {', '.join(serials[:5])}"
        else:
            r = rows[0]
            ps.status, ps.info = OK, f"{r['serial_number']}, fill {r['code']} {r['date']}"
        return ps
