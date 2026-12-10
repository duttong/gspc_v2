"""Hardware access for pfp_prep.

The real implementation reuses gspc's Instrument (LabJack valve map, SSV, PFP serial driver) so that
channel assignments live in exactly one place. The simulator models manifold pressure well enough to
exercise the whole procedure on a Mac, with an adjustable clock speed so a 15 minute test takes
seconds.
"""
import asyncio
import math
import random
import threading
import time
import typing
from abc import ABC, abstractmethod

PSIA_TO_TORR = 51.71493


class PortConfig(typing.NamedTuple):
    port: int        # PFP port label used by operators (1 or 12)
    com: str         # serial port the PFP is attached to
    ssv_index: int   # SSV position gspc uses to address this PFP
    evac_ssv: int    # SSV position that selects this port's evacuation valve in gspc


# Mirrors gspc.hw.instrument.Instrument: PFP on COM4 is SSV 1 (evac at 16 -> FIO7),
# PFP on COM5 is SSV 12 (evac at 11 -> CIO3).
PORTS: typing.Dict[int, PortConfig] = {
    1: PortConfig(1, "COM4", 1, 16),
    12: PortConfig(12, "COM5", 12, 11),
}


class Hardware(ABC):
    """Operations the leak-check procedure needs. All coroutines run on the asyncio loop."""

    def now(self) -> float:
        """Procedure clock in seconds (scaled in simulation)."""
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        if seconds > 0:
            await asyncio.sleep(seconds)

    @abstractmethod
    def has_pfp(self, port: int) -> bool:
        pass

    @abstractmethod
    async def close_all_pfp_valves(self, port: int) -> str:
        pass

    @abstractmethod
    async def read_manifold_pressure(self, port: int) -> typing.Optional[float]:
        """PFP manifold pressure in psia (UNLOAD -> P), or None if the read failed."""
        pass

    @abstractmethod
    async def select_evacuation(self, port: int) -> None:
        """Move the SSV to this port's evacuation position, as gspc does before evacuating."""
        pass

    @abstractmethod
    async def set_evacuation_valve(self, port: int, enable: bool) -> None:
        pass

    @abstractmethod
    async def set_vacuum_isolation(self, enable: bool) -> None:
        """Energize (True) the vacuum valve to stop pumping, i.e. gspc's set_vacuum / CIO2."""
        pass

    @abstractmethod
    async def safe_state(self) -> None:
        """Close all evacuation valves and release vacuum isolation."""
        pass


class RealHardware(Hardware):
    def __init__(self, loop: asyncio.AbstractEventLoop):
        from gspc.hw.instrument import Instrument
        self._inst = Instrument(loop)

    def has_pfp(self, port: int) -> bool:
        return self._inst.has_pfp_at(PORTS[port].ssv_index)

    async def close_all_pfp_valves(self, port: int) -> str:
        result = await self._inst.close_all_pfp_valves(PORTS[port].ssv_index)
        if result is None:
            raise RuntimeError(f"No PFP on port {port}")
        return result

    async def read_manifold_pressure(self, port: int) -> typing.Optional[float]:
        value = await self._inst.get_pfp_pressure(PORTS[port].ssv_index)
        if value is None or value < 0:
            return None
        return value

    async def select_evacuation(self, port: int) -> None:
        await self._inst.set_ssv(PORTS[port].evac_ssv)

    async def set_evacuation_valve(self, port: int, enable: bool) -> None:
        # Instrument picks the channel from the selected SSV, so select it first (no-op if already there).
        if enable:
            await self.select_evacuation(port)
            await self._inst.set_evacuation_valve(True)
        else:
            await self._inst.close_all_evacuation_valves()

    async def set_vacuum_isolation(self, enable: bool) -> None:
        await self._inst.set_vacuum(enable)

    async def safe_state(self) -> None:
        await self._inst.close_all_evacuation_valves()
        await self._inst.set_vacuum(False)


class SimulatedHardware(Hardware):
    """Simple manifold model.

    Pumping (evac valve open, vacuum not isolated): exponential decay toward a base pressure.
    Otherwise: pressure rises linearly at the configured leak rate.
    """

    AMBIENT_PSIA = 11.8
    BASE_PSIA = 0.03

    def __init__(self):
        self.speed = 20.0
        self.leak_rate_torr_per_min = 0.12
        self.pump_time_constant = 4.0      # seconds; large values simulate a failed evacuation
        self.noise_psia = 0.0005
        self.close_all_seconds = 8.0
        self.read_seconds = 2.5            # a real PFP read takes ~2-3 s
        self.pfp_present = {1: True, 12: True}
        self.on_state_change: typing.Optional[typing.Callable[[], None]] = None

        self._real0 = time.monotonic()
        self._sim0 = 0.0
        self._pressure = {p: self.AMBIENT_PSIA for p in PORTS}
        self._evac_open = {p: False for p in PORTS}
        self.vacuum_isolated = False
        self.ssv = 2
        self._last_update = 0.0
        self._lock = threading.RLock()   # the simulator panel reads state from the Qt thread

    # --- clock ---
    def now(self) -> float:
        return self._sim0 + (time.monotonic() - self._real0) * self.speed

    def set_speed(self, speed: float) -> None:
        self._sim0 = self.now()
        self._real0 = time.monotonic()
        self.speed = max(speed, 0.01)

    async def sleep(self, seconds: float) -> None:
        # Sleep in small slices so a speed change mid-sleep takes effect promptly.
        end = self.now() + seconds
        while True:
            remaining = end - self.now()
            if remaining <= 0:
                return
            await asyncio.sleep(min(remaining / self.speed, 0.2))

    # --- physics ---
    def _advance(self) -> None:
        with self._lock:
            self._advance_locked()

    def _advance_locked(self) -> None:
        t = self.now()
        dt = t - self._last_update
        self._last_update = t
        if dt <= 0:
            return
        leak_psia_per_s = self.leak_rate_torr_per_min / PSIA_TO_TORR / 60.0
        for p in PORTS:
            if self._evac_open[p] and not self.vacuum_isolated:
                decay = math.exp(-dt / max(self.pump_time_constant, 1e-3))
                self._pressure[p] = self.BASE_PSIA + (self._pressure[p] - self.BASE_PSIA) * decay
            else:
                self._pressure[p] = min(self._pressure[p] + leak_psia_per_s * dt, self.AMBIENT_PSIA)

    def evac_open(self, port: int) -> bool:
        return self._evac_open[port]

    def pressure(self, port: int) -> float:
        self._advance()
        return self._pressure[port]

    def vent(self, port: int) -> None:
        self._advance()
        self._pressure[port] = self.AMBIENT_PSIA

    def _changed(self) -> None:
        if self.on_state_change:
            self.on_state_change()

    # --- Hardware ---
    def has_pfp(self, port: int) -> bool:
        return self.pfp_present.get(port, False)

    async def close_all_pfp_valves(self, port: int) -> str:
        if not self.has_pfp(port):
            raise RuntimeError(f"No PFP on port {port}")
        await self.sleep(self.close_all_seconds)
        return "ALL VALVES CLOSED (simulated)"

    async def read_manifold_pressure(self, port: int) -> typing.Optional[float]:
        if not self.has_pfp(port):
            return None
        await self.sleep(self.read_seconds)
        return max(self.pressure(port) + random.gauss(0, self.noise_psia), 0.0)

    async def select_evacuation(self, port: int) -> None:
        self.ssv = PORTS[port].evac_ssv
        self._changed()

    async def set_evacuation_valve(self, port: int, enable: bool) -> None:
        self._advance()
        if enable:
            await self.select_evacuation(port)
            self._evac_open[port] = True
        else:
            for p in PORTS:
                self._evac_open[p] = False
        self._changed()

    async def set_vacuum_isolation(self, enable: bool) -> None:
        self._advance()
        self.vacuum_isolated = enable
        self._changed()

    async def safe_state(self) -> None:
        self._advance()
        for p in PORTS:
            self._evac_open[p] = False
        self.vacuum_isolated = False
        self._changed()
