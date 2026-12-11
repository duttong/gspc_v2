"""Run table model: connected ports, the sequence, and the two output files.

No Qt and no database here, so it can be tested on its own.
"""
import copy
import dataclasses
import json
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from typing import List, Optional

# A port label scanned from the port's QR code: "SSV1-14" (valve 1, port 14).
# SSV1 is the M4 stream select valve; a second valve (SSV2) may come later for
# more flasks. "PORT 14", "P14", "SSV-14" and "SSV14" are also read as valve 1
# (the valve digit needs a separator after it: SSV14 is port 14, not SSV1-4).
# A bare number is never a port: it is a flask number.
PORT_SCAN_RE = re.compile(r'^(?:M4[\s_-]*)?(?:SSV(?:(\d)[\s_:#-]+|[\s_:#-]*)|PORT[\s_:#-]*|P[\s_:#-]*)(\d{1,2})$',
                          re.IGNORECASE)
# HATS flask number
HATS_FLASK_RE = re.compile(r'^\d{1,5}$')
# CCGG flask id run as a flask (GRF 'C14#11', 'SIO-22'): needs a letter or '#'.
# Same set as m4_samplogs.CCGG_FLASK_ID_RE.
CCGG_FLASK_ID_RE = re.compile(r'^(?=.*[A-Za-z#])[A-Za-z0-9][A-Za-z0-9#_-]{0,19}$')
# PFP package: 3104, 3104-FP, PFP3104, PFP-3104
PFP_PACKAGE_RE = re.compile(r'^(?:PFP[\s_-]*)?(\d{4})(?:[\s_-]*FP)?$', re.IGNORECASE)
# Equipment test label, kept as typed (m4_samplogs.TEST_LABEL_RE)
TEST_LABEL_RE = re.compile(r'^T[0-9]{4}(?:[_ -]|$)', re.IGNORECASE)

TANK_LABEL_GAP = "     "     # Scott's names: 'sx-3561     Grav A'

OK, WARN, BAD, NONE = "ok", "warn", "bad", ""


def parse_port_scan(text, ssv=1):
    """Port number of a port label, None if the text isn't one. A label of
    another valve (SSV2-3) raises ValueError: only valve `ssv` is set up."""
    m = PORT_SCAN_RE.match(text.strip())
    if not m:
        return None
    if m.group(1) and int(m.group(1)) != ssv:
        raise ValueError(f"'{text.strip()}' is a port on SSV{m.group(1)}: only SSV{ssv} is set up")
    return int(m.group(2))


@dataclass
class PortSample:
    """What is connected to one SSV port."""
    port: int
    kind: str                       # 'tank', 'flask' or 'pfp'
    scanned: str = ""               # the raw scan / typed id
    name: str = ""                  # MassHunter sample name (tanks: without label/letter)
    label: str = ""                 # tanks: Grav / Ref / Drift / Cal / ... (letter added per block)
    status: str = NONE              # ok / warn / bad / '' (empty port)
    info: str = ""                  # one line for the table
    detail: str = ""                # tooltip
    # flask lookups
    flask_id: str = ""
    pair_id: int = 0
    event_num: int = 0
    # equipment tests (omi equipment test pages): test flask or the test's control cylinder
    test_num: int = 0
    test_role: str = ""             # 'flask' or 'control'
    test_choices: List[int] = field(default_factory=list)   # control: tests it was the source for, newest first
    # PFP: names of flask 1..N, index 0 = flask 1
    pfp_package: str = ""
    pfp_names: List[str] = field(default_factory=list)
    pfp_status: List[str] = field(default_factory=list)
    pfp_use: List[bool] = field(default_factory=list)    # in the run (picker); empty = all
    pfp_notes: List[str] = field(default_factory=list)  # why a flask starts out (tooltip)

    @property
    def empty(self):
        return not self.name and not self.pfp_package

    def clear(self):
        keep_kind, keep_label = self.kind, self.label
        self.__init__(self.port, keep_kind)
        self.label = keep_label if keep_kind == "tank" else ""


@dataclass
class SeqEntry:
    port: int
    pfp_flask: int = 0              # 1..12 for a PFP flask, else 0
    method: str = ""


class RunTable:
    def __init__(self, cfg):
        self.cfg = cfg
        self.ports = {}
        for p in sorted(set(cfg["tank_ports"]) | set(cfg["flask_ports"])):
            kind = "tank" if p in cfg["tank_ports"] else "flask"
            self.ports[p] = PortSample(p, kind)
        z = self.ports.get(cfg["zero_port"])
        if z:
            z.name, z.status, z.info = cfg["zero_name"], OK, "zero air"
        self.sequence: List[SeqEntry] = []

    # ---- names ------------------------------------------------------------
    def default_method(self):
        return self.cfg["methods"][0]

    def is_scan(self, entry):
        return entry.method.upper().startswith("SCAN")

    def gspc_task(self, e: SeqEntry):
        ps = self.ports[e.port]
        if e.pfp_flask:
            return f"PFP{e.port} Flask {e.pfp_flask}"
        return f"{'Tank' if ps.kind == 'tank' else 'Flask'} {e.port}"

    def block_letters(self):
        """Letter for each sequence row of a labelled tank, else ''.

        A block is a run of consecutive rows on one tank port. Within one label
        (Grav, Ref, ...) tanks are taken in order of first appearance and each
        gets consecutive letters, one per block: three Grav tanks run at the start
        and again at the end are A,B / C,D / E,F (as in Scott's sequences).
        """
        blocks = []                 # (row indexes, port)
        for i, e in enumerate(self.sequence):
            ps = self.ports[e.port]
            if ps.kind != "tank" or not ps.label.strip():
                continue
            if blocks and blocks[-1][1] == e.port and blocks[-1][0][-1] == i - 1:
                blocks[-1][0].append(i)
            else:
                blocks.append(([i], e.port))
        by_label = {}
        for rows, port in blocks:
            lab = self.ports[port].label.strip().lower()
            by_label.setdefault(lab, {}).setdefault(port, []).append(rows)
        letters = [""] * len(self.sequence)
        for tanks in by_label.values():
            n = 0
            for port, port_blocks in tanks.items():   # dict keeps first-appearance order
                for rows in port_blocks:
                    letter = chr(ord("A") + n) if n < 26 else f"Z{n - 25}"
                    for r in rows:
                        letters[r] = letter
                    n += 1
        return letters

    def sample_names(self):
        letters = self.block_letters()
        out = []
        for e, letter in zip(self.sequence, letters):
            ps = self.ports[e.port]
            if e.pfp_flask:
                i = e.pfp_flask - 1
                out.append(ps.pfp_names[i] if i < len(ps.pfp_names) else "")
            elif ps.kind == "tank" and ps.label.strip() and ps.name:
                out.append(f"{ps.name}{TANK_LABEL_GAP}{ps.label.strip()} {letter}")
            else:
                out.append(ps.name)
        return out

    def data_files(self, run):
        out, n, k = [], 0, 0
        for e in self.sequence:
            if self.is_scan(e):
                k += 1
                out.append(fmt_name(self.cfg["scan_datafile"], run, n=k))
            else:
                n += 1
                out.append(f"{self.cfg['datafile_prefix']}{n:03d}")
        return out

    def entry_status(self, e: SeqEntry):
        ps = self.ports[e.port]
        if e.pfp_flask:
            i = e.pfp_flask - 1
            return ps.pfp_status[i] if i < len(ps.pfp_status) else BAD
        return ps.status if not ps.empty else BAD

    # ---- PFP flasks --------------------------------------------------------
    def pfp_selected(self, port):
        """PFP flasks in the run: those picked, or every flask if none were set."""
        ps = self.ports[port]
        n = self.cfg["pfp_flasks"]
        use = ps.pfp_use if len(ps.pfp_use) == n else [True] * n
        return [f for f in range(1, n + 1) if use[f - 1]]

    def pfp_region(self, port):
        """(first, last) sequence rows of this PFP's block, the std after its last
        flask included, and whether only this PFP and the std are in between."""
        rows = [i for i, e in enumerate(self.sequence) if e.port == port and e.pfp_flask]
        if not rows:
            return None
        std = self.cfg["std_port"]
        lo, hi = rows[0], rows[-1]
        if hi + 1 < len(self.sequence) and self.sequence[hi + 1].port == std:
            hi += 1
        clean = all(e.port == port or e.port == std for e in self.sequence[lo:hi + 1])
        return lo, hi, clean

    def set_pfp_use(self, port, flask, on):
        """Put one PFP flask in or out of the run, and the sequence with it.

        Where the PFP's rows are one block (its flasks and the stds between),
        the block is rebuilt so the groups of 3 stay even. If other samples were
        moved in among them, only that flask's rows are added or removed."""
        ps = self.ports[port]
        n = self.cfg["pfp_flasks"]
        if len(ps.pfp_use) != n:
            ps.pfp_use = [True] * n
        ps.pfp_use[flask - 1] = bool(on)
        reg = self.pfp_region(port)
        if reg is None:
            return
        lo, hi, clean = reg
        if clean:
            self.sequence[lo:hi + 1] = self.port_block(port)
        elif not on:
            self.sequence = [e for e in self.sequence
                             if not (e.port == port and e.pfp_flask == flask)]
        elif not any(e.port == port and e.pfp_flask == flask for e in self.sequence):
            at = hi if self.sequence[hi].port == self.cfg["std_port"] else hi + 1
            m = self.default_method()
            self.sequence[at:at] = [SeqEntry(port, flask, m)
                                    for _ in range(self.cfg["pfp_injections"])]

    def pfp_hardware_check(self, detected):
        """Compare what the PFPs report with what was scanned.

        detected: {port: package} for ports where a PFP answered, {port: None}
        where the port answered but no PFP did; ports that could not be asked
        are left out. Returns (messages, conflict): conflict is True when
        applying it would change something Scott scanned."""
        msgs, conflict = [], False
        scanned_at = {ps.pfp_package: p for p, ps in self.ports.items()
                      if ps.kind == "pfp" and ps.pfp_package}
        for port, pkg in sorted(detected.items()):
            ps = self.ports[port]
            if pkg is None:
                if ps.kind == "pfp" and ps.pfp_package and ps.pfp_package not in detected.values():
                    msgs.append(f"No PFP answers on port {port}, but PFP {ps.pfp_package} "
                                "is scanned there (left as is).")
                continue
            src = scanned_at.get(pkg)
            if src == port:
                msgs.append(f"Port {port}: PFP {pkg} confirmed.")
            elif src is not None:
                msg = f"PFP {pkg} answers on port {port} but was scanned on port {src}."
                if ps.kind != "pfp" and not ps.empty:
                    msg += f" {ps.name or ps.scanned} was scanned on port {port}."
                msgs.append(msg)
                conflict = True
            elif ps.kind == "pfp" and ps.pfp_package:
                msgs.append(f"Port {port}: PFP {pkg} answers, but PFP {ps.pfp_package} was scanned there.")
                conflict = True
            elif not ps.empty:
                msgs.append(f"Port {port}: PFP {pkg} answers, but {ps.name or ps.scanned} was scanned there.")
                conflict = True
            else:
                msgs.append(f"Port {port}: PFP {pkg} found.")
        return msgs, conflict

    def apply_pfp_hardware(self, detected, new_pfp):
        """Put each detected PFP on the port it answered on. new_pfp(port, package)
        returns a looked-up PortSample for a package nobody scanned. Sequence rows
        follow their PFP to its port; rows of a sample the PFPs displaced are
        removed. Returns messages about removed rows."""
        old = dict(self.ports)
        old_pkg = {p: ps.pfp_package for p, ps in old.items() if ps.kind == "pfp" and ps.pfp_package}
        scanned_at = {pkg: p for p, pkg in old_pkg.items()}
        found = {p: pkg for p, pkg in detected.items() if pkg}
        # look everything up before changing anything, so a failed lookup leaves the table as it was
        placed, moved_from, fresh = {}, set(), []
        for port, pkg in found.items():
            src = scanned_at.get(pkg)
            if src is None:
                placed[port] = new_pfp(port, pkg)
                fresh.append((port, pkg))
            else:
                ps = copy.deepcopy(old[src])
                ps.port = port
                placed[port] = ps
                if src != port:
                    moved_from.add(src)
        for src in moved_from - set(found):
            placed[src] = PortSample(src, "flask")       # its PFP is on another port
        self.ports.update(placed)
        new_port = {ps.pfp_package: p for p, ps in self.ports.items()
                    if ps.kind == "pfp" and ps.pfp_package}
        touched = set(found) | moved_from
        seq, dropped = [], {}
        for e in self.sequence:
            if e.port not in touched:
                seq.append(e)
                continue
            pkg = old_pkg.get(e.port) if e.pfp_flask else None
            if pkg and pkg in new_port:
                seq.append(dataclasses.replace(e, port=new_port[pkg]))
            else:
                what = f"PFP {pkg}" if pkg else (old[e.port].name or f"port {e.port}")
                dropped[what] = dropped.get(what, 0) + 1
        self.sequence = seq
        out = [f"Removed {n} sequence rows of {what}: the PFPs say it is not on that port."
               for what, n in dropped.items()]
        out += [f"PFP {pkg} on port {port} is not in the sequence yet: Build standard run "
                f"or drag port {port} in." for port, pkg in fresh]
        return out

    def remove_pfp_rows(self, port):
        """The port is no longer a PFP: drop its PFP rows (and a std left doubled)."""
        reg = self.pfp_region(port)
        if reg and reg[2]:
            del self.sequence[reg[0]:reg[1] + 1]
        self.sequence = [e for e in self.sequence if not (e.port == port and e.pfp_flask)]

    # ---- equipment tests --------------------------------------------------
    def resolve_controls(self):
        """A cylinder can be the source of several tests: name each control for
        the test whose flasks are connected, else its newest test."""
        flask_tests = {ps.test_num for ps in self.ports.values()
                       if ps.test_role == "flask" and ps.test_num}
        for ps in self.ports.values():
            if ps.test_role != "control" or len(ps.test_choices) < 2:
                continue
            if ps.name != f"t{ps.test_num:04d}_control":
                continue            # name typed by hand
            pick = next((t for t in ps.test_choices if t in flask_tests), None)
            if pick is None:
                continue
            ps.test_num, ps.status = pick, OK
            ps.name = f"t{pick:04d}_control"
            others = [t for t in ps.test_choices if t != pick]
            ps.info = (f"control for test {pick} (its flasks are connected); also the source for test "
                       + ", ".join(map(str, others)))

    def is_bracket(self, port):
        """Run at the start and again at the end of the run (cal tanks, test controls)."""
        ps = self.ports[port]
        return ps.kind == "tank" or ps.test_role == "control"

    # ---- standard run -----------------------------------------------------
    def port_block(self, port, with_std=True):
        """Rows for one port as the standard run does it: a tank or flask N
        times then the standard, or a PFP in groups with the standard between."""
        cfg, ps = self.cfg, self.ports[port]
        std = cfg["std_port"]
        m = self.default_method()
        rows = []
        if ps.kind == "pfp":
            order = [f for f in cfg["pfp_order"] if f in self.pfp_selected(port)]
            g = max(1, int(cfg["pfp_group"]))
            for i in range(0, len(order), g):
                for f in order[i:i + g]:
                    rows += [SeqEntry(port, f, m)] * cfg["pfp_injections"]
                if with_std:
                    rows.append(SeqEntry(std, 0, m))
            return [SeqEntry(r.port, r.pfp_flask, r.method) for r in rows]
        n = cfg["tank_injections"] if self.is_bracket(port) else cfg["flask_injections"]
        rows = [SeqEntry(port, 0, m) for _ in range(n)]
        if with_std and port != std:
            rows.append(SeqEntry(std, 0, m))
        return rows

    def standard_run(self):
        cfg = self.cfg
        m = self.default_method()
        zero, std = cfg["zero_port"], cfg["std_port"]
        used = lambda p: p in self.ports and not self.ports[p].empty
        cals = [p for p in cfg["cal_order"] if used(p) and p not in (zero, std)]
        cals += [p for p in cfg["tank_ports"]
                 if used(p) and p not in cals and p not in (zero, std)]
        # test controls on flask ports go with the cal tanks (Scott: after them)
        cals += [p for p in dict.fromkeys(cfg["sample_order"] + cfg["flask_ports"])
                 if used(p) and p not in cals and self.is_bracket(p)]
        samples = [p for p in cfg["sample_order"] if used(p) and not self.is_bracket(p)]
        samples += [p for p in cfg["flask_ports"]
                    if used(p) and p not in samples and not self.is_bracket(p)]

        seq = []
        if used(zero):
            seq += [SeqEntry(zero, 0, m) for _ in range(cfg["zero_start"])]
        if used(std):
            seq += [SeqEntry(std, 0, m) for _ in range(cfg["std_start"])]
        for p in cals:
            seq += self.port_block(p)
        for p in samples:
            seq += self.port_block(p)
        for p in reversed(cals):
            seq += self.port_block(p)
        if used(zero):
            tail = [SeqEntry(zero, 0, m) for _ in range(cfg["zero_end"])]
            if tail and cfg["scan_at_end"]:
                tail[-1].method = cfg["scan_method"]
            seq += tail
        self.sequence = seq

    # ---- checks -----------------------------------------------------------
    def problems(self, gspc_tasks=None):
        """(errors, warnings) for Save. gspc_tasks: the task names GSPC knows."""
        errors, warns = [], []
        if not self.sequence:
            errors.append("The sequence is empty.")
        if gspc_tasks:
            unknown = {}
            for i, e in enumerate(self.sequence, 1):
                t = self.gspc_task(e)
                if t not in gspc_tasks:
                    unknown.setdefault(t, []).append(i)
            for t, lines in unknown.items():
                errors.append(f"GSPC has no task '{t}' (line {', '.join(map(str, lines[:8]))}"
                              f"{', ...' if len(lines) > 8 else ''}): it would refuse the file.")
        for i, e in enumerate(self.sequence, 1):
            ps = self.ports.get(e.port)
            if ps is None:
                errors.append(f"Line {i}: no port {e.port}.")
                continue
            if e.pfp_flask and ps.kind != "pfp":
                errors.append(f"Line {i}: port {e.port} is not a PFP any more.")
            elif not e.pfp_flask and ps.kind == "pfp":
                errors.append(f"Line {i}: port {e.port} is a PFP; pick a flask.")
        names = self.sample_names()
        missing = sorted({e.port for e, n in zip(self.sequence, names) if not n})
        if missing:
            errors.append("Nothing connected / no name for port(s) " + ", ".join(map(str, missing)) + ".")
        used = sorted({e.port for e in self.sequence})
        for p in used:
            ps = self.ports[p]
            if ps.status == BAD and not ps.empty:
                warns.append(f"Port {p} ({ps.scanned}): {ps.info}")
            elif ps.status == WARN:
                warns.append(f"Port {p} ({ps.name or ps.pfp_package}): {ps.info}")
        # same flask on two ports
        seen = {}
        for p, ps in self.ports.items():
            if ps.kind == "flask" and ps.flask_id:
                seen.setdefault(ps.flask_id.lower(), []).append(p)
        for fid, ports in seen.items():
            if len(ports) > 1:
                errors.append(f"Flask {fid} is on ports {', '.join(map(str, ports))}.")
        unsampled = {}
        for i, e in enumerate(self.sequence, 1):
            if e.pfp_flask and self.entry_status(e) == BAD:
                unsampled.setdefault((e.port, e.pfp_flask), []).append(i)
        for (p, f), lines in unsampled.items():
            ps = self.ports[p]
            warns.append(f"PFP {ps.pfp_package} flask {f} has no sampling event on the latest trip "
                         f"(line {', '.join(map(str, lines))}): its name has no site or date.")
        suspect = {}
        for i, e in enumerate(self.sequence, 1):
            if e.pfp_flask and self.entry_status(e) == WARN:
                suspect.setdefault((e.port, e.pfp_flask), []).append(i)
        for (p, f), lines in suspect.items():
            ps = self.ports[p]
            note = ps.pfp_notes[f - 1] if f - 1 < len(ps.pfp_notes) else ""
            warns.append(f"PFP {ps.pfp_package} flask {f} (line {', '.join(map(str, lines))}) "
                         f"may not have filled{': ' + note if note else ''}.")
        limit = self.cfg.get("max_name_length", 30)
        long_names = sorted({n for n in names if len(n) > limit})
        if long_names:
            warns.append(f"GCwerks keeps only the first {limit} characters of a sample name: "
                         + "; ".join(f"'{n}' -> '{n[:limit]}'" for n in long_names))
        connected = [p for p, ps in self.ports.items() if not ps.empty and p != self.cfg["zero_port"]]
        unused = [p for p in connected if p not in used]
        if unused:
            warns.append("Connected but not in the sequence: port " + ", ".join(map(str, unused)) + ".")
        return errors, warns

    # ---- output files -----------------------------------------------------
    def gspc_text(self):
        return "".join(self.gspc_task(e) + "\r\n" for e in self.sequence)

    def masshunter_xml(self, run, now=None):
        now = now or datetime.now()
        data_dir = fmt_name(self.cfg["masshunter_data_dir"], run)
        stamp = now.strftime("%a %b %d %H:%M:%S %Y")
        head = (
            '<SequenceTableDataSet SchemaVersion="1.0" SequenceComment="" SequenceOperator="" '
            f'SequenceSeqPathFileName="{xml_attr(data_dir)}" SequencePreSeqAcqCommand="" '
            'SequencePostSeqAcqCommand="" SequencePreSeqDACommand="" SequencePostSeqDACommand="" '
            'SequenceReProcessing="False" SequenceInjectBarCodeMismatch="DoNotAnalyzeBarcode" '
            'SequenceOverwriteExistingData="False" SequenceDecoupleDataAnalysis="False" '
            f'SequenceDelayECMUpload="False" SequenceModifiedTimeStamp="{stamp}" '
            'SequenceFileECMPath="" SequenceRecurringKeyword="" SequenceRecurringInterval="0" '
            'SequenceRecurringType="0" SequenceRecurringKeywordString="" '
            'xmlns="http://www.agilent.com/SequenceTable.xsd">'
        )
        lines = [head]
        for i, (e, name, dfile) in enumerate(zip(self.sequence, self.sample_names(),
                                                 self.data_files(run))):
            lines += [
                "  <Sequence>",
                "    <SequenceID>0</SequenceID>",
                f"    <SampleID>{i}</SampleID>",
                f"    <AcqMethodFileName>{xml_text(e.method or self.default_method())}</AcqMethodFileName>",
                f"    <DataFileName>{xml_text(dfile)}</DataFileName>",
                f"    <SampleName>{xml_text(name)}</SampleName>",
                "    <SampleType>Sample</SampleType>",
                f"    <Vial>{e.port}</Vial>",
                "  </Sequence>",
            ]
        lines.append("</SequenceTableDataSet>")
        return "\r\n".join(lines)

    def schedule(self, start):
        """Estimated start time of each row."""
        step = timedelta(minutes=self.cfg["cycle_minutes"])
        return [start + i * step for i in range(len(self.sequence))]

    # ---- save / load the whole table --------------------------------------
    def to_dict(self, run_date, suffix=""):
        return {
            "program": "m4_runtable",
            "run_date": run_date,
            "run_suffix": suffix,
            "ports": [asdict(ps) for ps in self.ports.values()],
            "sequence": [asdict(e) for e in self.sequence],
        }

    def from_dict(self, d, flasks=True):
        for pd_ in d.get("ports", []):
            p = int(pd_["port"])
            if p not in self.ports:
                continue
            ps = PortSample(**{k: v for k, v in pd_.items() if k in PortSample.__dataclass_fields__})
            if not flasks and ps.kind != "tank":
                continue
            # files saved before the PFP picker: unfilled flasks start out
            if ps.kind == "pfp" and not ps.pfp_use and OK in ps.pfp_status:
                ps.pfp_use = [st == OK for st in ps.pfp_status]
            self.ports[p] = ps
        if flasks:
            self.sequence = [SeqEntry(**e) for e in d.get("sequence", [])]


def xml_text(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def xml_attr(s):
    return xml_text(s).replace('"', "&quot;")


def run_id(run_date: datetime, suffix=""):
    """063026 or, for a second run that day, 063026b."""
    return run_date.strftime("%m%d%y") + suffix


def fmt_name(template, run, **kw):
    return template.format(run=run, mmddyy=run[:6], **kw)


def output_paths(cfg, run):
    from pathlib import Path
    return (
        Path(cfg["gspc_dir"]) / fmt_name(cfg["gspc_file"], run),
        Path(cfg["masshunter_seq_dir"]) / fmt_name(cfg["masshunter_file"], run),
        Path(cfg["runs_dir"]) / f"{run}_runtable.json",
    )


def write_outputs(rt: RunTable, run_date: datetime, overwrite=False, suffix=""):
    """Write the GSPC task file, the MassHunter sequence and the run table JSON.
    Returns the three paths. Raises FileExistsError unless overwrite."""
    run = run_id(run_date, suffix)
    paths = output_paths(rt.cfg, run)
    if not overwrite:
        existing = [str(p) for p in paths[:2] if p.exists()]
        if existing:
            raise FileExistsError("\n".join(existing))
    for p in paths:
        p.parent.mkdir(parents=True, exist_ok=True)
    paths[0].write_bytes(rt.gspc_text().encode("ascii", "replace"))
    paths[1].write_bytes(b"\xef\xbb\xbf" + rt.masshunter_xml(run).encode("utf-8"))
    paths[2].write_text(json.dumps(rt.to_dict(run_date.strftime("%Y-%m-%d"), suffix), indent=1),
                        encoding="utf-8")
    return paths


# ---------------------------------------------------------------------------
# Equipment test tracker: which of a test's flasks and control M4 has run.
#
# M4 runs reach a test two ways (hats.ng_analysis, inst 192):
#   - a label tNNNN_<flask> or tNNNN_control: test_num = NNNN, but no flask id
#     or fill event, so the flask comes from the label ('0073' and '73' are the
#     same flask; '...#7036-1798' names flask 7036);
#   - an ordinary flask run (test_num 0) of a test flask: its fill event
#     (hatsflask_event_num, or ccgg_event_num for a CCGG flask).

def cyl_key(s):
    return re.sub(r"[^A-Za-z0-9]", "", s or "").upper()


def flask_key(s):
    s = str(s or "").strip().upper()
    return (s.lstrip("0") or "0") if s.isdigit() else s


def test_label_sample(label, test_num):
    """What a test label names: 'control', a flask key, or '' (not this test)."""
    m = re.match(rf"^T0*{test_num}(?:[_ -]+|$)(.*)$", (label or "").strip(), re.IGNORECASE)
    if not m:
        return ""
    rest = m.group(1).strip()
    if rest.lower().startswith("control"):
        return "control"
    hm = re.search(r"#([A-Za-z0-9]+)-", rest)        # 'bld 21 apr 26 #7036-17982'
    tok = hm.group(1) if hm else re.split(r"[_ ]", rest, 1)[0]
    return flask_key(tok)


@dataclass
class TestMember:
    __test__ = False                # not a pytest class
    role: str                       # 'control' or 'flask'
    ident: str                      # flask id, or the control's cylinder id
    role_description: str = ""
    event_num: int = 0              # HATS fill event
    ccgg_event_num: int = 0
    runs: dict = field(default_factory=dict)    # date -> injections on M4

    @property
    def injections(self):
        return sum(self.runs.values())

    @property
    def last(self):
        return max(self.runs) if self.runs else None


@dataclass
class TestTrack:
    __test__ = False
    test_num: int
    type_description: str = ""
    pi: str = ""
    test_date: Optional[datetime] = None
    comment: str = ""
    members: List[TestMember] = field(default_factory=list)
    other: dict = field(default_factory=dict)   # M4 labels of this test that match no member: label -> {date: n}

    @property
    def flasks(self):
        return [m for m in self.members if m.role == "flask"]

    def add_runs(self, rows):
        """rows: port_info, test_num, hatsflask_event_num, ccgg_event_num, day, n."""
        by_event = {m.event_num: m for m in self.members if m.event_num}
        by_ccgg = {m.ccgg_event_num: m for m in self.members if m.ccgg_event_num}
        by_flask = {flask_key(m.ident): m for m in self.flasks}
        controls = [m for m in self.members if m.role == "control"]
        for r in rows:
            m = by_event.get(r.get("hatsflask_event_num") or 0) or by_ccgg.get(r.get("ccgg_event_num") or 0)
            label = r.get("port_info") or ""
            if m is None and int(r.get("test_num") or 0) == self.test_num:
                what = test_label_sample(label, self.test_num)
                if what == "control" and controls:
                    m = controls[0]
                else:
                    m = by_flask.get(what)
                    if m is None:   # control typed as its cylinder id ('t1062_DT0049855_w_reg')
                        k = cyl_key(label)
                        m = next((c for c in controls if cyl_key(c.ident) and cyl_key(c.ident) in k), None)
            day = r["day"]
            if m is None:
                runs = self.other.setdefault(label, {})
            else:
                runs = m.runs
            runs[day] = runs.get(day, 0) + int(r["n"])

    def on_ports(self, ports):
        """member -> ports in this run it is connected to."""
        out = {}
        for m in self.members:
            for p, ps in ports.items():
                if ps.empty:
                    continue
                if m.role == "control":
                    hit = (ps.test_role == "control" and ps.test_num == self.test_num) or \
                          (cyl_key(m.ident) and cyl_key(ps.scanned) == cyl_key(m.ident))
                else:
                    hit = (m.event_num and ps.event_num == m.event_num) or \
                          (ps.test_num == self.test_num and ps.test_role == "flask"
                           and ps.flask_id and flask_key(ps.flask_id) == flask_key(m.ident))
                if hit:
                    out.setdefault(id(m), []).append(p)
        return out

    def summary(self):
        fl = self.flasks
        ran = sum(1 for m in fl if m.runs)
        ctl = [m for m in self.members if m.role == "control"]
        parts = [f"{ran} of {len(fl)} flasks run on M4"]
        for c in ctl:
            parts.append(f"control {c.ident} " + (f"run on {len(c.runs)} day(s)" if c.runs else "not run"))
        return ", ".join(parts)
