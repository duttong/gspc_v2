import asyncio
import datetime
import os

import pytest

from pfp_prep.hardware import SimulatedHardware, PSIA_TO_TORR
from pfp_prep.output import LeakRateFile, leakrate_file_name, HEADER
from pfp_prep.procedure import (LeakCheck, Observer, Settings, fit_line,
                                PHASE_INITIAL, PHASE_EVACUATION, PHASE_PUMPDOWN, PHASE_LEAK)


class Recorder(Observer):
    def __init__(self):
        self.steps = []
        self.readings = []
        self.results = []

    def step(self, port, text, until=None):
        self.steps.append((port, text))

    def reading(self, reading):
        self.readings.append(reading)

    def result(self, result):
        self.results.append(result.status)


def fast_sim(**kw) -> SimulatedHardware:
    sim = SimulatedHardware()
    sim.set_speed(5000)
    sim.noise_psia = 0.0
    for k, v in kw.items():
        setattr(sim, k, v)
    return sim


def run(sim, ports, settings=None):
    rec = Recorder()
    results = asyncio.run(LeakCheck(sim, settings or Settings(), rec).run(ports))
    return results, rec


def test_fit_line():
    slope, intercept, r2 = fit_line([0, 1, 2, 3], [1, 3, 5, 7])
    assert slope == pytest.approx(2)
    assert intercept == pytest.approx(1)
    assert r2 == pytest.approx(1)
    with pytest.raises(ValueError):
        fit_line([1], [1])


def test_pass():
    sim = fast_sim(leak_rate_torr_per_min=0.12)
    (res,), rec = run(sim, [1])
    assert res.status == "pass", res.message
    assert res.evac_ok and res.leak_ok
    assert res.p1 == pytest.approx(SimulatedHardware.AMBIENT_PSIA, abs=0.01)
    assert res.p2 < 1.0
    assert res.leak_rate == pytest.approx(0.12, abs=0.01)
    phases = [r.phase for r in res.readings]
    assert phases[0] == PHASE_INITIAL and phases[1] == PHASE_EVACUATION
    assert PHASE_PUMPDOWN in phases
    leak = [r for r in res.readings if r.phase == PHASE_LEAK]
    # 7 min at 30 s, readings at 0 .. 7 min inclusive
    assert len(leak) == 15
    assert leak[0].phase_elapsed < 10
    assert leak[-1].phase_elapsed >= 7 * 60
    # Pump-down runs until ~7.5 min after the evac valve opened
    evac = [r for r in res.readings if r.phase in (PHASE_EVACUATION, PHASE_PUMPDOWN)]
    assert evac[0].phase_elapsed >= 30
    assert evac[-1].phase_elapsed < 7.5 * 60
    # Valves left safe: evac closed, pump not isolated
    assert not sim.evac_open(1) and not sim.vacuum_isolated
    assert sim.ssv == 16
    assert rec.results[-1] == "pass"


def test_port12_uses_its_evac_position():
    sim = fast_sim()
    (res,), _ = run(sim, [12])
    assert res.status == "pass"
    assert sim.ssv == 11


def test_leak_fail():
    sim = fast_sim(leak_rate_torr_per_min=0.5)
    (res,), _ = run(sim, [1])
    assert res.status == "fail"
    assert res.evac_ok and res.leak_ok is False
    assert res.leak_rate == pytest.approx(0.5, abs=0.02)
    assert not sim.evac_open(1) and not sim.vacuum_isolated


def test_evacuation_fail_stops_before_leak_check():
    sim = fast_sim(pump_time_constant=60)
    (res,), _ = run(sim, [1])
    assert res.status == "fail"
    assert res.evac_ok is False
    assert res.leak_rate is None
    assert not any(r.phase == PHASE_LEAK for r in res.readings)
    assert not sim.evac_open(1)


def test_missing_pfp_then_next_port_runs():
    sim = fast_sim()
    sim.pfp_present[1] = False
    results, _ = run(sim, [1, 12])
    assert [r.status for r in results] == ["fail", "pass"]
    assert "COM4" in results[0].message


def test_abort_returns_to_safe_state():
    sim = fast_sim()

    async def go():
        task = asyncio.ensure_future(LeakCheck(sim, Settings(), Observer()).run([1, 12]))
        while not sim.evac_open(1):
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert not sim.evac_open(1) and not sim.evac_open(12)
    assert not sim.vacuum_isolated


def test_csv_output(tmp_path):
    sim = fast_sim()
    path = leakrate_file_name(str(tmp_path), datetime.datetime(2026, 12, 10, 14, 30, 5))
    assert os.path.basename(path) == "pfp_leakrate_2026-12-10-143005.csv"
    f = LeakRateFile(path)
    (res,), _ = asyncio.run(_run_with_file(sim, f))
    f.close()
    lines = open(path).read().splitlines()
    assert lines[0] + "\n" == HEADER
    assert len(lines) == 1 + len(res.readings)
    fields = lines[-1].split(",")
    assert fields[1] == "1" and fields[2] == PHASE_LEAK
    assert float(fields[6]) == pytest.approx(float(fields[5]) * PSIA_TO_TORR, abs=0.01)


async def _run_with_file(sim, f):
    class W(Observer):
        def reading(self, r):
            f.write(r)
    return await LeakCheck(sim, Settings(), W()).run([1]), None


def test_leak_fail_logs_warning(caplog):
    sim = fast_sim(leak_rate_torr_per_min=0.5)
    with caplog.at_level("WARNING", logger="pfp_prep.procedure"):
        run(sim, [1])
    assert any("LEAK CHECK FAIL" in r.message and r.levelname == "WARNING" for r in caplog.records)


def test_leak_pass_no_warning(caplog):
    sim = fast_sim(leak_rate_torr_per_min=0.1)
    with caplog.at_level("WARNING", logger="pfp_prep.procedure"):
        run(sim, [1])
    assert not any(r.levelname == "WARNING" for r in caplog.records)
