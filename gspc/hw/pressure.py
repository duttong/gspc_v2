import asyncio
import logging
import typing
import serial
import serial.tools.list_ports
from threading import Thread
from . import claimed_serial_ports

_LOGGER = logging.getLogger(__name__)


class Pressure:
    TIMEOUT = 2

    def __init__(self, port: typing.Optional[str] = None):
        if port is None:
            port = self._autodetect()
        else:
            port = serial.Serial(port=port, baudrate=9600,
                                 timeout=self.TIMEOUT, inter_byte_timeout=0, write_timeout=0)
        claimed_serial_ports.add(port.port)
        self._port = port
        self._bad_reply = None

        self._loop = asyncio.new_event_loop()
        self._thread = Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _is_on_port(self, port: serial.Serial) -> bool:
        try:
            port.write(b'p\r')
            line = port.readline()
            line = line.strip()
            fields = line.split()
            if len(fields) < 2:
                return False
            v = float(fields[0])
            if v > -0.1 and v < 1500.0:
                return True
        except (ValueError, serial.SerialException):
            pass
        return False

    def _autodetect(self) -> serial.Serial:
        for port_info in serial.tools.list_ports.comports():
            if port_info.name in claimed_serial_ports:
                continue
            port = serial.Serial(port=port_info.name, baudrate=9600,
                                 timeout=self.TIMEOUT, inter_byte_timeout=0, write_timeout=0)
            if not self._is_on_port(port):
                continue
            return port
        raise RuntimeError("Pressure reporter not found")

    async def read(self) -> float:
        """Read the pressure"""

        async def execute_read() -> float:
            self._port.write(b"p\r")
            v = self._port.readline()
            try:
                v = v.strip().split()[0]
            except IndexError:
                # Added try/except due to an occasional empty read.
                return None
            try:
                v = float(v)
            except ValueError:
                # The gauge reports a status word (e.g. b'Off') instead of a number
                # when the sensor is switched off; log once per occurrence, not every poll.
                if self._bad_reply != v:
                    _LOGGER.warning(f"Pressure gauge returned non-numeric reading {v!r}")
                self._bad_reply = v
                return None
            self._bad_reply = None
            return v

        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(execute_read(), self._loop))
