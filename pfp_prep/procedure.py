"""The automated M4 PFP manifold evacuation and leak-rate check (Scott's procedure, steps 3 - 6c).

Per port:
  3   Close all PFP valves (Main -> P -> C), read manifold pressure P1 (UNLOAD -> P).
  4   Move the SSV to the port's evac position, open the evacuation valve, wait 30 s, read P2.
      P2 must be below the evacuation limit (1 psia), otherwise the test stops (re-run).
  5   Keep pumping until 7.5 min after the evac valve opened, logging pressure.
  6a  Energize the vacuum valve (isolate the pump) with the evac valve still open, so the result
      includes the system plumbing.
  6b  Log manifold pressure for 7 min.
  6c  Fit a line through those readings: leak rate in torr/min, compared to the limit.
Then the evac valve is closed (manifold left sealed under vacuum) and vacuum isolation released.

Diagnosis of a failure (6d onward) is left to the operator.
"""
import asyncio
import datetime
import logging
import typing
from dataclasses import dataclass, field

from .hardware import Hardware, PORTS, PSIA_TO_TORR

_LOGGER = logging.getLogger(__name__)

PHASE_INITIAL = "initial"
PHASE_EVACUATION = "evacuation"
PHASE_PUMPDOWN = "pumpdown"
PHASE_LEAK = "leak"


@dataclass
class Settings:
    evac_check_seconds: float = 30.0
    evac_limit_psia: float = 1.0
    pumpdown_total_seconds: float = 7.5 * 60    # measured from opening the evac valve
    leak_duration_seconds: float = 7.0 * 60
    read_interval_seconds: float = 30.0         # gspc never reads the PFP faster than ~30 s
    leak_limit_torr_per_min: float = 0.15
    read_retries: int = 3


@dataclass
class Reading:
    port: int
    phase: str
    timestamp: datetime.datetime
    elapsed: float          # seconds since this port's test began
    phase_elapsed: float    # seconds since the phase began
    psia: float

    @property
    def torr(self) -> float:
        return self.psia * PSIA_TO_TORR


@dataclass
class PortResult:
    port: int
    status: str = "pending"     # pending / running / pass / fail / aborted / error
    message: str = ""
    p1: typing.Optional[float] = None
    p2: typing.Optional[float] = None
    evac_ok: typing.Optional[bool] = None
    leak_rate: typing.Optional[float] = None        # torr/min
    leak_intercept: typing.Optional[float] = None   # torr at isolation
    leak_r2: typing.Optional[float] = None
    leak_ok: typing.Optional[bool] = None
    readings: typing.List[Reading] = field(default_factory=list)


class Observer:
    """Callbacks from the procedure. Called on the asyncio thread."""

    def step(self, port: int, text: str, until: typing.Optional[float] = None) -> None:
        pass

    def reading(self, reading: Reading) -> None:
        pass

    def result(self, result: PortResult) -> None:
        pass


def fit_line(xs: typing.Sequence[float], ys: typing.Sequence[float]) -> typing.Tuple[float, float, float]:
    """Least-squares fit; returns (slope, intercept, r_squared)."""
    n = len(xs)
    if n < 2:
        raise ValueError("Need at least two points to fit")
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        raise ValueError("Degenerate x values")
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    slope = sxy / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0
    return slope, intercept, r2


class TestFailed(Exception):
    pass


class LeakCheck:
    def __init__(self, hw: Hardware, settings: Settings, observer: Observer):
        self.hw = hw
        self.settings = settings
        self.observer = observer
        self._wall0 = datetime.datetime.now()
        self._clock0 = hw.now()

    def _timestamp(self) -> datetime.datetime:
        # Derived from the procedure clock so simulated runs get consistent, accelerated timestamps.
        return self._wall0 + datetime.timedelta(seconds=self.hw.now() - self._clock0)

    async def _read(self, result: PortResult, phase: str, port_start: float,
                    phase_start: float) -> typing.Optional[Reading]:
        for attempt in range(self.settings.read_retries):
            value = await self.hw.read_manifold_pressure(result.port)
            if value is not None:
                t = self.hw.now()
                r = Reading(result.port, phase, self._timestamp(), t - port_start, t - phase_start, value)
                result.readings.append(r)
                self.observer.reading(r)
                return r
            _LOGGER.warning(f"Port {result.port}: manifold pressure read failed (attempt {attempt + 1})")
        return None

    async def _sleep_until(self, t: float) -> None:
        await self.hw.sleep(t - self.hw.now())

    async def _log_until(self, result: PortResult, phase: str, port_start: float, phase_start: float,
                         end: float, include_end: bool) -> None:
        interval = self.settings.read_interval_seconds
        k = 1
        while True:
            target = phase_start + k * interval
            if target > end - 1e-6:
                break
            await self._sleep_until(target)
            await self._read(result, phase, port_start, phase_start)
            k += 1
        await self._sleep_until(end)
        if include_end:
            await self._read(result, phase, port_start, phase_start)

    async def run_port(self, port: int) -> PortResult:
        s = self.settings
        hw = self.hw
        result = PortResult(port, status="running")
        self.observer.result(result)
        port_start = hw.now()
        try:
            cfg = PORTS[port]
            if not hw.has_pfp(port):
                raise TestFailed(f"No PFP detected on {cfg.com}")

            self.observer.step(port, "Setting valves to a known state")
            await hw.safe_state()

            self.observer.step(port, "Closing all PFP valves (Prep -> Close all)")
            response = await hw.close_all_pfp_valves(port)
            _LOGGER.info(f"Port {port}: close all -> {response}")

            self.observer.step(port, "Reading initial manifold pressure P1")
            r = await self._read(result, PHASE_INITIAL, port_start, hw.now())
            if r is None:
                raise TestFailed("Could not read P1")
            result.p1 = r.psia
            _LOGGER.info(f"Port {port}: P1 = {r.psia:.3f} psia")
            self.observer.result(result)

            self.observer.step(port, f"Selecting SSV {cfg.evac_ssv} and opening evacuation valve")
            await hw.select_evacuation(port)
            await hw.set_evacuation_valve(port, True)
            evac_start = hw.now()
            _LOGGER.info(f"Port {port}: evacuation valve open")

            check_at = evac_start + s.evac_check_seconds
            self.observer.step(port, "Evacuation check: waiting before reading P2", until=check_at)
            await self._sleep_until(check_at)
            r = await self._read(result, PHASE_EVACUATION, port_start, evac_start)
            if r is None:
                raise TestFailed("Could not read P2")
            result.p2 = r.psia
            result.evac_ok = r.psia < s.evac_limit_psia
            _LOGGER.info(f"Port {port}: P2 = {r.psia:.3f} psia, P1 - P2 = {result.p1 - r.psia:.3f} psia")
            self.observer.result(result)
            if not result.evac_ok:
                raise TestFailed(f"Evacuation check failed: P2 {r.psia:.2f} psia is not below "
                                 f"{s.evac_limit_psia:.2f} psia after {s.evac_check_seconds:.0f} s. "
                                 f"Check connections and re-run.")

            pump_end = evac_start + s.pumpdown_total_seconds
            self.observer.step(port, "Pumping down the manifold", until=pump_end)
            await self._log_until(result, PHASE_PUMPDOWN, port_start, evac_start, pump_end, include_end=False)

            self.observer.step(port, "Energizing vacuum valve (isolating pump)")
            await hw.set_vacuum_isolation(True)
            leak_start = hw.now()
            _LOGGER.info(f"Port {port}: vacuum isolated, logging leak-up")
            leak_end = leak_start + s.leak_duration_seconds
            self.observer.step(port, "Leak rate: logging manifold pressure", until=leak_end)
            await self._read(result, PHASE_LEAK, port_start, leak_start)
            await self._log_until(result, PHASE_LEAK, port_start, leak_start, leak_end, include_end=True)

            leak = [x for x in result.readings if x.phase == PHASE_LEAK]
            if len(leak) < 3:
                raise TestFailed("Too few leak-rate readings to fit")
            slope, intercept, r2 = fit_line([x.phase_elapsed / 60.0 for x in leak], [x.torr for x in leak])
            result.leak_rate, result.leak_intercept, result.leak_r2 = slope, intercept, r2
            result.leak_ok = slope <= s.leak_limit_torr_per_min
            _LOGGER.info(f"Port {port}: leak rate {slope:.3f} torr/min (R² {r2:.3f})")
            if result.leak_ok:
                result.status = "pass"
                result.message = f"Leak rate {slope:.3f} torr/min"
            else:
                result.status = "fail"
                result.message = (f"Leak rate {slope:.3f} torr/min exceeds {s.leak_limit_torr_per_min:.3f}. "
                                  f"Isolate system vs. cap vs. PFP to locate the leak.")
                _LOGGER.warning(f"Port {port}: LEAK CHECK FAIL - {slope:.3f} > "
                                f"{s.leak_limit_torr_per_min:.3f} torr/min")
        except TestFailed as e:
            result.status = "fail"
            result.message = str(e)
            _LOGGER.warning(f"Port {port}: {e}")
        except asyncio.CancelledError:
            result.status = "aborted"
            result.message = "Aborted by operator"
            _LOGGER.warning(f"Port {port}: aborted")
            raise
        except Exception as e:
            result.status = "error"
            result.message = f"{type(e).__name__}: {e}"
            _LOGGER.error(f"Port {port}: error", exc_info=True)
        finally:
            # Close evac first so the manifold stays sealed under vacuum, then release isolation.
            try:
                await asyncio.shield(hw.safe_state())
            except Exception:
                _LOGGER.error("Failed to return valves to safe state", exc_info=True)
            self.observer.step(port, f"Finished: {result.status.upper()}")
            self.observer.result(result)
        return result

    async def run(self, ports: typing.Sequence[int]) -> typing.List[PortResult]:
        results = []
        for port in ports:
            results.append(await self.run_port(port))
        return results
