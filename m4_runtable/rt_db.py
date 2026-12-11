"""HATS database lookups for scanned flasks, tanks and PFPs.

Connection as in m4_flaskquery/flaskquery.py: db_utils from the W: drive on
Windows (with stand-ins for the Unix-only modules ccg_config imports),
/ccg/src/db on Linux.
"""
import os
import re
import sys
import textwrap
import types
from datetime import datetime, timedelta

from rt_model import (OK, WARN, BAD, HATS_FLASK_RE, CCGG_FLASK_ID_RE, PFP_PACKAGE_RE,
                      TEST_LABEL_RE, PortSample, TestTrack, TestMember, flask_key)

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
        if TEST_LABEL_RE.match(text):
            return self.test_label(ps, text)
        if ps.kind == "tank":
            if self.control(ps, text, run_date):
                return ps
            return self.tank(ps, text)
        if ps.kind == "pfp" or (ps.port in self.cfg["pfp_ports"] and re.search(r"(?i)fp", text)
                                and PFP_PACKAGE_RE.match(text)):
            ps.kind = "pfp"
            return self.pfp(ps, text, run_date)
        if HATS_FLASK_RE.match(text):
            flask = text.lstrip("0") or "0"
            if ps.port in self.cfg["pfp_ports"] and re.fullmatch(r"\d{4}", text) and self.db is not None:
                return self.flask_or_pfp(ps, text, flask, run_date)
            return self.hats_flask(ps, flask, run_date)
        # Letters: a test's control cylinder, a CCGG flask, or a tank on a flask port
        if self.control(ps, text, run_date):
            return ps
        if CCGG_FLASK_ID_RE.match(text) and self.db is not None:
            self.ccgg_flask(ps, text, run_date)
            if ps.status == OK:
                return ps
            self.tank(ps, text)
            if ps.status == OK:
                ps.status, ps.info = WARN, "tank on a flask port: " + ps.info
                return ps
            ps.name, ps.status = "", BAD
            ps.info = f"{text}: not a HATS flask, CCGG flask, test control or tank"
            return ps
        if CCGG_FLASK_ID_RE.match(text):
            return self.ccgg_flask(ps, text, run_date)
        ps.name, ps.status, ps.info = text, BAD, "not a flask number"
        return ps

    def pfp_last_sampled(self, pkg, run_date):
        d = run_date.strftime("%Y-%m-%d")
        rows = self.q("""
            SELECT MAX(date) AS last FROM ccgg.flask_event
            WHERE id LIKE %s AND strategy_num = 2
              AND date <= %s AND date >= DATE_SUB(%s, INTERVAL %s DAY)""",
                      (f"{pkg}-%", d, d, self.cfg["pfp_max_lag_days"]))
        return rows[0]["last"] if rows else None

    def flask_or_pfp(self, ps, text, flask, run_date):
        """A 4-digit number on a PFP-capable port: a HATS flask, or a PFP package."""
        self.hats_flask(ps, flask, run_date)
        pfp_last = self.pfp_last_sampled(text, run_date)
        no_flask = ps.status == BAD and not ps.event_num
        old_flask = "filled " in ps.info and "days ago" in ps.info   # older than flask_age_warn_days
        if pfp_last and (no_flask or old_flask):
            was = "" if no_flask else f" (HATS flask {flask} was last filled long ago)"
            ps.clear()
            ps.scanned = text
            ps.kind = "pfp"
            self.pfp(ps, text, run_date)
            ps.info += was
            return ps
        if pfp_last and ps.status != BAD:
            ps.status = WARN
            ps.info = (f"PFP {text} was also sampled {pfp_last:%Y-%m-%d}: set Type to PFP "
                       "if this is the PFP; " + ps.info)
        return ps

    # ---- equipment tests ------------------------------------------------
    # M4 labels a test sample tNNNN_<id>: m4_samplogs then stores it as a Test run
    # (run_type_num 10) with test_num NNNN and the label in port_info. Scott uses
    # t1093_7187 for test flask 7187 and t1093_control for the test's source cylinder.

    def test_of_event(self, event_num):
        rows = self.q("""
            SELECT test_num, role_description, type_description, pi
            FROM ccgg_equip.equip_tests_view WHERE hatsflask_event_num = %s
            ORDER BY test_num DESC LIMIT 1""", (event_num,))
        return rows[0] if rows else None

    def m4_runs_of_test_flask(self, test_num, flask, event_num):
        """M4 runs of a test flask: its fill event (an ordinary flask run), or a
        tNNNN_<flask> label (leading zeros ignored: t1110_0073 is flask 73)."""
        rows = self.q("""
            SELECT COUNT(*) AS n, MAX(run_time) AS last FROM hats.ng_analysis
            WHERE inst_num = %s AND (hatsflask_event_num = %s OR (test_num = %s AND port_info REGEXP %s))""",
                      (M4_INST, event_num, test_num, rf"^[Tt]0*{test_num}[_ -]+0*{flask_key(flask)}([^0-9]|$)"))
        return rows[0] if rows and rows[0]["n"] else None

    def test_track(self, test_num):
        """The test's flasks and control, with their M4 runs; None if no such test."""
        rows = self.q("""
            SELECT v.type_description, v.pi, v.test_date, v.test_comment, v.src_cylinder_id,
                   v.role_description, v.hatsflask_event_num, v.flask_event_num,
                   f.flask_id, fe.id AS ccgg_id
            FROM ccgg_equip.equip_tests_view v
            LEFT JOIN hats.hatsflask_event_view f ON f.event_num = v.hatsflask_event_num
            LEFT JOIN ccgg.flask_event fe ON fe.num = v.flask_event_num
            WHERE v.test_num = %s""", (test_num,))
        if not rows:
            return None
        r0 = rows[0]
        t = TestTrack(test_num, r0["type_description"] or "", (r0["pi"] or "").strip(),
                      r0["test_date"], (r0["test_comment"] or "").replace("\r", "").strip())
        for cyl in dict.fromkeys((r["src_cylinder_id"] or "").strip() for r in rows):
            if cyl:
                t.members.append(TestMember("control", cyl, "source cylinder"))
        flasks, seen = [], set()
        for r in rows:
            ev, cev = int(r["hatsflask_event_num"] or 0), int(r["flask_event_num"] or 0)
            if not (ev or cev) or (ev, cev) in seen:
                continue
            seen.add((ev, cev))
            ident = str(r["flask_id"] if ev else r["ccgg_id"] or f"event {cev}")
            flasks.append(TestMember("flask", ident, r["role_description"] or "", ev, cev))
        t.members += sorted(flasks, key=lambda m: (not m.ident.isdigit(),
                                                    int(m.ident) if m.ident.isdigit() else 0, m.ident))
        evs = [m.event_num for m in t.flasks if m.event_num] or [-1]
        cevs = [m.ccgg_event_num for m in t.flasks if m.ccgg_event_num] or [-1]
        t.add_runs(self.q(f"""
            SELECT port_info, test_num, hatsflask_event_num, ccgg_event_num, DATE(run_time) AS day, COUNT(*) AS n
            FROM hats.ng_analysis
            WHERE inst_num = %s AND (test_num = %s
                  OR hatsflask_event_num IN ({",".join(["%s"] * len(evs))})
                  OR ccgg_event_num IN ({",".join(["%s"] * len(cevs))}))
            GROUP BY port_info, test_num, hatsflask_event_num, ccgg_event_num, DATE(run_time)""",
                          (M4_INST, test_num, *evs, *cevs)))
        return t

    def test_label(self, ps, text):
        """A label typed or scanned with its test prefix, kept as given."""
        ps.name = text.lower()
        ps.test_num = int(text[1:5])
        rest = re.split(r"[_ -]", text, 1)[1] if re.search(r"[_ -]", text) else ""
        ps.test_role = "control" if rest.lower().startswith("control") else "flask"
        if ps.test_role == "flask" and HATS_FLASK_RE.match(rest):
            ps.flask_id = rest.lstrip("0") or "0"
        if self.db is None:
            ps.status, ps.info = WARN, "offline: test label not checked"
            return ps
        rows = self.q("""
            SELECT test_num, type_description, test_comment FROM ccgg_equip.equip_tests_view
            WHERE test_num = %s LIMIT 1""", (ps.test_num,))
        if not rows:
            ps.status, ps.info = BAD, f"test {ps.test_num} is not in the equipment tests"
        else:
            ps.status, ps.info = OK, f"test {ps.test_num} ({rows[0]['type_description']}), label as typed"
            ps.detail = rows[0]["test_comment"] or ""
        return ps

    def control(self, ps, text, run_date):
        """A test's source cylinder? Names it tNNNN_control and returns True."""
        if self.db is None or not re.search(r"[A-Za-z]", text) or not re.search(r"\d{3}", text):
            return False
        key = re.sub(r"[^A-Za-z0-9]", "", text).upper()
        d = run_date.strftime("%Y-%m-%d")
        rows = self.q("""
            SELECT test_num, MAX(test_date) AS test_date, MAX(src_cylinder_id) AS cyl
            FROM ccgg_equip.equip_tests_view
            WHERE UPPER(REPLACE(REPLACE(src_cylinder_id, '-', ''), ' ', '')) = %s
              AND test_date <= DATE_ADD(%s, INTERVAL 1 DAY)
              AND test_date >= DATE_SUB(%s, INTERVAL %s DAY)
            GROUP BY test_num ORDER BY test_date DESC""",
                      (key, d, d, self.cfg["test_control_days"]))
        if not rows:
            return False
        ps.test_role = "control"
        ps.test_choices = [int(r["test_num"]) for r in rows]
        ps.test_num = ps.test_choices[0]
        ps.name = f"t{ps.test_num:04d}_control"
        ps.status = OK
        ps.info = f"control for test {ps.test_num} (source {rows[0]['cyl']})"
        if len(rows) > 1:
            # resolve_controls() settles it from the test flasks connected
            ps.status = WARN
            ps.info = (f"source for tests {', '.join(map(str, ps.test_choices))}: "
                       f"taking {ps.test_num} until one of its test flasks is scanned")
        return True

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
        test = self.test_of_event(ps.event_num)
        if test:
            ps.test_num, ps.test_role = int(test["test_num"]), "flask"
            ps.name = f"t{ps.test_num:04d}_{flask}"
            ps.info = (f"test {ps.test_num} {test['role_description']} ({test['type_description']}, "
                       f"{test['pi']}), {r['site']} fill {ev:%Y-%m-%d}")
            ps.detail = f"event {ps.event_num}, pair {ps.pair_id}"
            ps.status = OK
            ran = self.m4_runs_of_test_flask(ps.test_num, flask, ps.event_num)
            if ran and ran["last"] and ran["last"].date() < run_date.date():
                ps.status = WARN
                ps.info = f"already run on M4 {ran['last']:%Y-%m-%d}; " + ps.info
            return ps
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
            WHERE pair_id = %s AND flask_id <> %s""", (ps.pair_id, flask)) if ps.pair_id else []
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
        test = self.q("""
            SELECT test_num, role_description, type_description, pi
            FROM ccgg_equip.equip_tests_view WHERE flask_event_num = %s
            ORDER BY test_num DESC LIMIT 1""", (ps.event_num,))
        if test:
            t = test[0]
            ps.test_num, ps.test_role = int(t["test_num"]), "flask"
            ps.name = f"t{ps.test_num:04d}_{r['id']}"
            ps.status = OK
            ps.info = (f"test {ps.test_num} {t['role_description']} ({t['type_description']}, {t['pi']}), "
                       f"CCGG flask {r['site']} {r['date']:%Y-%m-%d}")
            return ps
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
            WHERE e.id LIKE %s AND e.strategy_num = 2
              AND e.date <= %s AND e.date >= DATE_SUB(%s, INTERVAL %s DAY)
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
        ps.pfp_notes = [""] * n
        # A flask that has an event but didn't fill (3955-05, Nov 2026): MAGICC
        # measured the rest of the trip and nothing from it.
        if found:
            nums = {r["num"]: i for i, r in found.items() if i <= n}
            meas = {r["event_num"]: r["n"] for r in self.q(
                "SELECT event_num, COUNT(*) AS n FROM ccgg.flask_data WHERE event_num IN ("
                + ",".join(["%s"] * len(nums)) + ") GROUP BY event_num", tuple(nums))}
            if any(meas.values()):
                for num, i in nums.items():
                    if not meas.get(num):
                        ps.pfp_status[i - 1] = WARN
                        ps.pfp_notes[i - 1] = "MAGICC measured the other flasks but not this one"
        # repair-shop notes since the trip (e.g. "5F is broken and contains no sample")
        log = []
        if found:
            first = min(r["date"] for r in found.values())
            log = [r["entry"].strip() for r in self.q(
                "SELECT entry FROM ccgg.pfp_log WHERE unit_id = %s AND date >= %s "
                "ORDER BY date, pfp_comment_type_num", (f"{pkg}-FP", first.strftime("%Y-%m-%d")))
                if r["entry"].strip()]
        unfilled = [str(i) for i in range(1, n + 1) if ps.pfp_status[i - 1] == WARN]
        # flasks not filled on the latest trip start out of the run
        ps.pfp_use = [s == OK for s in ps.pfp_status] if nfound else [True] * n
        if nfound == 0:
            ps.status, ps.info = BAD, f"PFP {pkg}: no sampling events in the last {self.cfg['pfp_max_lag_days']} days"
        else:
            dates = sorted(found[i]["date"] for i in found if i <= n)
            span = f"{dates[0]:%Y-%m-%d}" + (f" to {dates[-1]:%Y-%m-%d}" if dates[-1] != dates[0] else "")
            ps.status = OK if nfound == n and not unfilled else WARN
            ngood = sum(s == OK for s in ps.pfp_status)
            ps.info = f"PFP {pkg}, {'/'.join(sorted(sites))} {span}, {ngood} of {n} flasks sampled"
            if nfound < n:
                skipped = [str(i) for i in range(1, n + 1) if ps.pfp_status[i - 1] == BAD]
                ps.info += f" (not sampled: {', '.join(skipped)})"
            if unfilled:
                ps.info += f"; not measured by MAGICC, probably empty: {', '.join(unfilled)}"
            if log:
                ps.info += "; see the PFP log (hover)"
                if ps.status == OK:
                    ps.status = WARN
        # the log can be paragraphs: keep it out of the table, wrapped in the tooltip
        log_lines = [ln for e in log for ln in textwrap.wrap(e, 80)]
        ps.detail = "\n".join(ps.pfp_names + (["", "PFP log since the trip:"] + log_lines if log else []))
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


# ---- reading a PFP over the GSPC manifold cable ------------------------------
def read_pfp_serial(com, baud=9600, timeout=1.0):
    """Ask the PFP on a COM port for its serial number (v4 firmware *UH, as
    jack/sampler_download does). Returns (serial or None, message, state):
    state 'pfp', 'none' (the port answered but no PFP did) or 'unknown'
    (could not ask: port busy, no pyserial, ...).

    GSPC holds these ports while it runs, so this only works with GSPC closed.
    Not yet tried on the M4 hardware."""
    try:
        import serial
    except ImportError:
        return None, "pyserial is not installed", "unknown"
    try:
        port = serial.Serial(port=com, baudrate=baud, timeout=timeout,
                             inter_byte_timeout=0, write_timeout=0)
    except Exception as e:
        return None, f"{com} busy or missing (is GSPC running?): {e}", "unknown"
    at_prompt = False
    try:
        def ask(cmd):
            port.reset_input_buffer()
            port.write(cmd)
            return "".join(b.decode("ascii", "replace") for b in port.readlines())
        resp = ask(b"\r")
        for _ in range(5):
            if "AS>" in resp:
                break
            resp = ask(b"Q\r")      # back out of UNLOAD> or other menus, as GSPC does
        else:
            return None, f"no PFP on {com} (no AS> prompt)", "none"
        at_prompt = True
        resp = ask(b"*UH\r")
        m = re.search(r"PFP_serial_number:\s*(\S+)", resp)
        if not m:
            return None, f"PFP on {com} sent no serial number", "unknown"
        return m.group(1), f"PFP {m.group(1)} on {com}", "pfp"
    except Exception as e:          # cable pulled, adapter gone, ...
        return None, f"{com}: {e}", "unknown"
    finally:
        try:
            if at_prompt:
                port.write(b"U\r")    # leave it at the UNLOAD> prompt, where GSPC expects it
            port.close()
        except Exception:
            pass
