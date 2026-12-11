"""Checks against Scott's 2026-12-01 run (bd120126).

Run: python -m pytest tests  (from the m4_runtable folder)
"""
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import rt_config  # noqa: E402
from rt_model import RunTable, SeqEntry, parse_port_scan, write_outputs, OK  # noqa: E402

FIX = HERE / "fixtures"


def run_120126():
    cfg = rt_config.load_config(str(HERE / "test_config.json"))
    rt = RunTable(cfg)
    tanks = {14: ("esx-3608", ""), 13: ("sx-3561", "Grav"),
             15: ("sx-3594", "Grav"), 16: ("alm-038422", "Grav")}
    for p, (name, label) in tanks.items():
        rt.ports[p].name, rt.ports[p].label, rt.ports[p].status = name, label, OK
    flasks = {3: "smo 27 oct 26 #4603-31227", 4: "kum 13 oct 26 #5067-31221",
              5: "mlo 13 oct 26 #5555-31220", 1: "grf 13 may 26 #C14#15",
              7: "smo 27 oct 26 #4644-31227", 8: "kum 13 oct 26 #5068-31221",
              9: "mlo 13 oct 26 #5556-31220", 12: "grf 12 may 26 #C14#11"}
    for p, name in flasks.items():
        rt.ports[p].name, rt.ports[p].status = name, OK
        rt.ports[p].flask_id = name.split("#", 1)[1]
    return rt


def test_gspc_matches_scott():
    rt = run_120126()
    rt.standard_run()
    want = (FIX / "120126_seq.txt").read_bytes()
    assert rt.gspc_text().encode() == want.rstrip(b"\r\n") + b"\r\n"


def test_masshunter_matches_scott():
    rt = run_120126()
    rt.standard_run()
    xml = rt.masshunter_xml("120126")
    want = (FIX / "120126_.sequence.xml").read_text(encoding="utf-8-sig")
    rows = lambda s: re.findall(
        r"<AcqMethodFileName>(.*?)</AcqMethodFileName>\s*<DataFileName>(.*?)</DataFileName>\s*"
        r"<SampleName>(.*?)</SampleName>\s*<SampleType>.*?</SampleType>\s*<Vial>(\d+)</Vial>", s)
    got, exp = rows(xml), rows(want)
    assert len(got) == len(exp) == 54
    for g, e in zip(got, exp):
        # Scott's scan data file is 241b_120126_1; ours comes from the config
        assert g == e, (g, e)
    head = lambda s: re.sub(r'SequenceModifiedTimeStamp="[^"]*"', "", s.split(">", 1)[0])
    assert head(xml) == head(want.lstrip("﻿"))


def test_block_letters_per_label():
    rt = run_120126()
    rt.ports[16].label = "Ref"
    rt.standard_run()
    names = set(rt.sample_names())
    assert "sx-3561     Grav A" in names and "sx-3561     Grav B" in names
    assert "sx-3594     Grav C" in names and "sx-3594     Grav D" in names
    assert "alm-038422     Ref A" in names and "alm-038422     Ref B" in names


def test_pfp_block():
    rt = run_120126()
    rt.ports[12].kind = "pfp"
    rt.ports[12].pfp_package = "3104"
    rt.ports[12].pfp_names = [f"mlo 21 nov 26 #{i}-3104" for i in range(1, 13)]
    rt.ports[12].pfp_status = [OK] * 12
    block = rt.port_block(12)
    tasks = [rt.gspc_task(e) for e in block]
    assert tasks[:4] == ["PFP12 Flask 5", "PFP12 Flask 1", "PFP12 Flask 7", "Tank 14"]
    assert len(block) == 16 and tasks[-1] == "Tank 14"


def test_port_scans():
    assert parse_port_scan("SSV1-14") == 14
    assert parse_port_scan("ssv1-1") == 1
    assert parse_port_scan("SSV1-16") == 16
    try:
        parse_port_scan("SSV2-3")
        assert False, "SSV2 is not set up"
    except ValueError as e:
        assert "SSV2" in str(e)
    assert parse_port_scan("SSV14") == 14         # legacy: no valve digit
    assert parse_port_scan("SSV1 4") == 4
    assert parse_port_scan("PORT 14") == 14
    assert parse_port_scan("p3") == 3
    assert parse_port_scan("SSV-12") == 12
    assert parse_port_scan("4603") is None
    assert parse_port_scan("sx-3608") is None


def test_problems_and_write(tmp_path):
    rt = run_120126()
    rt.cfg.update(gspc_dir=str(tmp_path / "g"), masshunter_seq_dir=str(tmp_path / "m"),
                  runs_dir=str(tmp_path / "r"))
    rt.standard_run()
    errors, warns = rt.problems()
    assert not errors, errors
    paths = write_outputs(rt, datetime(2026, 12, 1))
    assert paths[1].read_bytes()[:3] == b"\xef\xbb\xbf"
    try:
        write_outputs(rt, datetime(2026, 12, 1))
        assert False, "should refuse to overwrite"
    except FileExistsError:
        pass
    rt.ports[7].flask_id = rt.ports[3].flask_id
    errors, _ = rt.problems()
    assert any("is on ports" in e for e in errors)


def test_equipment_test_run():
    """Scott's 2026-10-08 run: test 1093 flasks and its control on flask port 11."""
    rt = run_120126()
    for p in (13, 15, 16, 7, 8, 9, 12):
        rt.ports[p].clear()
    tests = {3: "t1093_7187", 5: "t1093_7172", 11: "t1093_control"}
    for p, name in tests.items():
        ps = rt.ports[p]
        ps.name, ps.status, ps.test_num = name, OK, 1093
        ps.test_role = "control" if name.endswith("control") else "flask"
    ctl = rt.ports[11]
    ctl.test_choices, ctl.test_num, ctl.name = [1101, 1093], 1101, "t1101_control"
    rt.resolve_controls()
    assert ctl.name == "t1093_control"
    rt.standard_run()
    seq = [(n, e.port) for n, e in zip(rt.sample_names(), rt.sequence)]
    assert seq[4:8] == [("t1093_control", 11)] * 3 + [("esx-3608", 14)]
    assert seq.count(("t1093_control", 11)) == 6
    assert ("t1093_7187", 3) in seq and rt.gspc_task(rt.sequence[4]) == "Flask 11"


def test_long_name_warning():
    rt = run_120126()
    rt.ports[3].name = "t1057_bld 21 apr 26 #7047-17982"
    rt.standard_run()
    _, warns = rt.problems()
    assert any("first 30 characters" in w for w in warns)


def _two_pfps():
    rt = run_120126()
    for p in (1, 12):
        ps = rt.ports[p]
        ps.kind, ps.pfp_package = "pfp", str(3100 + p)
        ps.pfp_names = [f"mlo 21 nov 26 #{i}-{3100 + p}" for i in range(1, 13)]
        ps.pfp_status = [OK] * 12
        ps.flask_id = ""
    for p in (4, 5, 7, 8, 9):
        rt.ports[p].clear()
    rt.standard_run()
    return rt


def test_pfp_take_out_and_put_back():
    rt = _two_pfps()
    pfp12 = lambda: [e.pfp_flask for e in rt.sequence if e.port == 12 and e.pfp_flask]
    assert len(pfp12()) == 12
    n = len(rt.sequence)
    rt.set_pfp_use(12, 7, False)
    rt.set_pfp_use(12, 9, False)
    # rebuilt in place: 10 flasks in groups of 3 (4 groups, 4 stds)
    assert sorted(pfp12()) == [1, 2, 3, 4, 5, 6, 8, 10, 11, 12]
    assert pfp12() == [5, 1, 11, 3, 2, 8, 12, 6, 10, 4]
    assert len(rt.sequence) == n - 2
    lo, hi, clean = rt.pfp_region(12)
    stds = [i for i in range(lo, hi + 1) if rt.sequence[i].port == 14]
    assert clean and len(stds) == 4 and rt.sequence[hi].port == 14
    rt.set_pfp_use(12, 7, True)
    assert pfp12()[:3] == [5, 1, 7]
    # PFP on port 1 untouched
    assert len([e for e in rt.sequence if e.port == 1]) == 12


def test_pfp_edit_with_moved_rows():
    rt = _two_pfps()
    lo, hi, _ = rt.pfp_region(1)
    rt.sequence.insert(lo + 2, SeqEntry(3, 0, rt.default_method()))   # flask 3 moved in among the PFP rows
    rt.set_pfp_use(1, 5, False)
    assert not any(e.port == 1 and e.pfp_flask == 5 for e in rt.sequence)
    assert any(e.port == 3 for e in rt.sequence[lo:lo + 3])
    rt.set_pfp_use(1, 5, True)
    assert sum(e.port == 1 and e.pfp_flask == 5 for e in rt.sequence) == 1


def test_pfp_type_back_to_flask():
    rt = _two_pfps()
    n12 = sum(1 for e in rt.sequence if e.port == 12)
    n = len(rt.sequence)
    rt.remove_pfp_rows(12)
    assert not any(e.port == 12 for e in rt.sequence)
    assert len(rt.sequence) == n - n12 - 4          # its 4 stds went with it


def test_unsampled_pfp_flask():
    rt = _two_pfps()
    rt.ports[12].pfp_status[3] = "bad"           # flask 4 not filled on the latest trip
    rt.ports[12].pfp_names[3] = "#4-3112"
    _, warns = rt.problems()
    assert any("flask 4 has no sampling event" in w for w in warns)
    # an older saved file (no pfp_use) opens with flask 4 out
    d = rt.to_dict("2026-12-02")
    for p in d["ports"]:
        p.pop("pfp_use", None)
    rt2 = RunTable(rt.cfg)
    rt2.from_dict(d)
    assert 4 not in rt2.pfp_selected(12) and 4 in rt2.pfp_selected(1)


def test_run_suffix_names(tmp_path):
    rt = run_120126()
    rt.cfg.update(gspc_dir=str(tmp_path / "g"), masshunter_seq_dir=str(tmp_path / "m"),
                  runs_dir=str(tmp_path / "r"))
    rt.standard_run()
    paths = write_outputs(rt, datetime(2026, 6, 30), suffix="b")
    assert [p.name for p in paths] == ["063026b_seq.txt", "063026b.sequence.xml", "063026b_runtable.json"]
    xml = paths[1].read_text(encoding="utf-8-sig")
    assert 'SequenceSeqPathFileName="D:\\MassHunter\\GCMS\\1\\data\\bd063026b\\"' in xml
    assert "<DataFileName>241b_063026b_1</DataFileName>" in xml
    # the first run that day is untouched
    write_outputs(rt, datetime(2026, 6, 30))
    assert (tmp_path / "g" / "063026_seq.txt").exists()


def test_gspc_task_list():
    from rt_gspc import parse_tasks
    tasks = set(parse_tasks((FIX / "gspc_tasks_init.py").read_text()))
    assert len(tasks) == 40
    assert {"Flask 1", "Flask 12", "Tank 2", "Tank 16", "PFP1 Flask 1", "PFP12 Flask 12"} <= tasks
    assert not {"Tank 0", "Zero", "Flask 2"} & tasks          # commented out / never registered
    rt = run_120126()
    rt.standard_run()
    errors, _ = rt.problems(tasks)
    assert not errors
    errors, _ = rt.problems(tasks - {"Flask 7"})
    assert any("GSPC has no task 'Flask 7'" in e for e in errors)


def _new_pfp(port, pkg):
    from rt_model import PortSample
    ps = PortSample(port, "pfp")
    ps.pfp_package = pkg
    ps.pfp_names = [f"bld 23 nov 26 #{i}-{pkg}" for i in range(1, 13)]
    ps.pfp_status = [OK] * 12
    return ps


def test_pfp_hardware_confirmed():
    rt = _two_pfps()
    n = len(rt.sequence)
    msgs, conflict = rt.pfp_hardware_check({1: "3101", 12: "3112"})
    assert not conflict and all("confirmed" in m for m in msgs)
    assert rt.apply_pfp_hardware({1: "3101", 12: "3112"}, _new_pfp) == []
    assert len(rt.sequence) == n and rt.ports[12].pfp_package == "3112"


def test_pfp_hardware_swapped():
    rt = _two_pfps()
    before = [(rt.ports[e.port].pfp_package, e.pfp_flask) for e in rt.sequence if e.pfp_flask]
    det = {1: "3112", 12: "3101"}
    msgs, conflict = rt.pfp_hardware_check(det)
    assert conflict and "PFP 3112 answers on port 1 but was scanned on port 12." in msgs
    assert rt.apply_pfp_hardware(det, _new_pfp) == []
    assert rt.ports[1].pfp_package == "3112" and rt.ports[12].pfp_package == "3101"
    after = [(rt.ports[e.port].pfp_package, e.pfp_flask) for e in rt.sequence if e.pfp_flask]
    assert after == before                       # each row went with its PFP
    assert rt.gspc_task(next(e for e in rt.sequence if e.pfp_flask)) == "PFP12 Flask 5"


def test_pfp_hardware_moved_displaces_flask():
    rt = run_120126()                            # flask on port 1, flask on port 12
    rt.ports[12].kind, rt.ports[12].pfp_package = "pfp", "3104"
    rt.ports[12].pfp_names = [f"mlo 21 nov 26 #{i}-3104" for i in range(1, 13)]
    rt.ports[12].pfp_status = [OK] * 12
    rt.ports[12].flask_id = ""
    rt.standard_run()
    det = {1: "3104", 12: None}                  # it is really on COM4 = port 1
    msgs, conflict = rt.pfp_hardware_check(det)
    assert conflict and msgs[0] == ("PFP 3104 answers on port 1 but was scanned on port 12. "
                                    "grf 13 may 26 #C14#15 was scanned on port 1.")
    removed = rt.apply_pfp_hardware(det, _new_pfp)
    assert rt.ports[1].kind == "pfp" and rt.ports[1].pfp_package == "3104"
    assert rt.ports[12].kind == "flask" and rt.ports[12].empty
    assert not any(e.port == 12 for e in rt.sequence)
    assert sum(1 for e in rt.sequence if e.port == 1 and e.pfp_flask) == 12
    assert removed and "grf 13 may 26 #C14#15" in removed[0]   # the flask scanned on port 1


def test_pfp_hardware_new_and_none():
    rt = run_120126()
    rt.ports[1].clear()
    msgs, conflict = rt.pfp_hardware_check({1: "3150"})
    assert not conflict and msgs == ["Port 1: PFP 3150 found."]
    msgs = rt.apply_pfp_hardware({1: "3150"}, _new_pfp)
    assert rt.ports[1].pfp_package == "3150"
    assert msgs == ["PFP 3150 on port 1 is not in the sequence yet: Build standard run or drag port 1 in."]
    # a failed lookup changes nothing
    rt2 = run_120126()
    rt2.standard_run()
    seq, ports = list(rt2.sequence), dict(rt2.ports)
    def boom(port, pkg):
        raise RuntimeError("db gone")
    try:
        rt2.apply_pfp_hardware({1: "3150", 12: None}, boom)
        assert False
    except RuntimeError:
        pass
    assert rt2.sequence == seq and rt2.ports == ports
    # a scanned PFP whose port answers with no PFP is left as is
    msgs, conflict = rt.pfp_hardware_check({1: None})
    assert not conflict and "left as is" in msgs[0]
    rt.apply_pfp_hardware({1: None}, _new_pfp)
    assert rt.ports[1].pfp_package == "3150"


class _PfpDB:
    """Stand-in for HATS_ng: PFP 3955 at MLO, Oct-Nov 2026. Flask 5 has an
    event but didn't fill: MAGICC measured nothing from it, and the PFP log
    says so."""
    def doquery(self, sql, args=()):
        from datetime import date, timedelta
        if "FROM ccgg.flask_event" in sql:
            return [{"num": 570752 + i, "id": f"3955-{i:02d}", "site": "MLO",
                     "date": date(2026, 10, 22) + timedelta(days=2 * ((i - 1) // 2))}
                    for i in range(12, 0, -1)]
        if "FROM ccgg.flask_data" in sql:
            return [{"event_num": num, "n": 6} for num in args if num != 570757]
        if "FROM ccgg.pfp_log" in sql:
            return [{"entry": "Received after check in with note that 5F is broken and contains no sample."}]
        return []


def test_pfp_flask_that_did_not_fill():
    import rt_db
    from rt_model import PortSample, WARN
    cfg = rt_config.load_config(str(HERE / "test_config.json"))
    ps = PortSample(12, "pfp")
    rt_db.Lookup(_PfpDB(), cfg).fill(ps, "3955-FP", datetime(2026, 12, 7))
    assert ps.pfp_status[4] == WARN and ps.pfp_status.count(OK) == 11
    assert ps.pfp_use == [i != 5 for i in range(1, 13)]     # starts out of the run
    assert "11 of 12" in ps.info and "probably empty: 5" in ps.info and "PFP log" in ps.info and "5F is broken" in ps.detail
    # Scott can still put it back in; Save then warns
    rt = run_120126()
    rt.ports[12] = ps
    rt.standard_run()
    assert 5 not in [e.pfp_flask for e in rt.sequence if e.port == 12]
    rt.set_pfp_use(12, 5, True)
    assert 5 in [e.pfp_flask for e in rt.sequence if e.port == 12]
    errors, warns = rt.problems()
    assert any("flask 5" in w and "may not have filled" in w for w in warns)


def _t1110():
    """Test 1110 as in the DB on 2026-12-11 (part of it): two flasks run with
    labels (one zero-padded), one run as an ordinary flask, one not run."""
    from datetime import date
    from rt_model import TestTrack, TestMember
    t = TestTrack(1110, "HATS Flask")
    t.members = [TestMember("control", "AAL072342"),
                 TestMember("flask", "43", event_num=48668), TestMember("flask", "69", event_num=48678),
                 TestMember("flask", "73", event_num=48679), TestMember("flask", "5854", event_num=48669)]
    d3, d8 = date(2026, 12, 3), date(2026, 12, 8)
    t.add_runs([
        {"port_info": "t1110_control", "test_num": 1110, "day": d3, "n": 2},
        {"port_info": "t1110_0073", "test_num": 1110, "day": d3, "n": 2},
        {"port_info": "t1110_69", "test_num": 1110, "day": d8, "n": 2},
        {"port_info": "bld 05 nov 26 #5854-1", "test_num": 0, "hatsflask_event_num": 48669, "day": d8, "n": 1},
        {"port_info": "t1110_9999", "test_num": 1110, "day": d8, "n": 2},
    ])
    return t


def test_test_tracker_matches_runs():
    t = _t1110()
    by = {m.ident: m for m in t.members}
    assert by["73"].injections == 2                  # t1110_0073 is flask 73
    assert by["69"].injections == 2
    assert by["5854"].injections == 1                # ordinary flask run, by fill event
    assert by["43"].runs == {}
    assert by["AAL072342"].injections == 2
    assert list(t.other) == ["t1110_9999"]           # not one of the test's flasks
    assert t.summary() == "3 of 4 flasks run on M4, control AAL072342 run on 1 day(s)"


def test_test_tracker_on_ports():
    from rt_model import PortSample
    t = _t1110()
    ports = {3: PortSample(3, "flask", name="t1110_43", flask_id="43", event_num=48668,
                           test_num=1110, test_role="flask"),
             6: PortSample(6, "tank", scanned="aal-072342", name="t1110_control",
                           test_num=1110, test_role="control"),
             7: PortSample(7, "flask", name="smo x", flask_id="4603", event_num=1)}
    on = t.on_ports(ports)
    by = {m.ident: m for m in t.members}
    assert on[id(by["43"])] == [3] and on[id(by["AAL072342"])] == [6] and id(by["73"]) not in on


def test_test_label_sample():
    from rt_model import test_label_sample
    assert test_label_sample("t1110_0073", 1110) == "73"
    assert test_label_sample("T1110_control", 1110) == "control"
    assert test_label_sample("t1057_bld_21_apr_26_#7036-1798", 1057) == "7036"
    assert test_label_sample("t1062_DT0049855_w_reg", 1062) == "DT0049855"
    assert test_label_sample("t1111_73", 1110) == ""


def test_tasks_match_this_gspc():
    """Every task the run table can write is one this checkout's GSPC registers
    (gspc/tasks/__init__.py next door), and the run table finds that file first."""
    import rt_gspc
    tasks, where = rt_gspc.load_gspc_tasks()
    gspc_init = HERE.parent.parent / "gspc" / "tasks" / "__init__.py"
    assert Path(where).resolve() == gspc_init.resolve()
    cfg = rt_config.load_config(str(HERE / "test_config.json"))
    want = {f"Tank {p}" for p in cfg["tank_ports"]} | {f"Flask {p}" for p in cfg["flask_ports"]}
    want |= {f"PFP{p} Flask {f}" for p in cfg["pfp_ports"] for f in range(1, cfg["pfp_flasks"] + 1)}
    assert not want - set(tasks), f"GSPC has no task {sorted(want - set(tasks))}"
