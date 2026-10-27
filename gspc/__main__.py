import os
import sys
import time
import asyncio
import logging
import threading
import traceback
import faulthandler
import gspc.tasks
from gspc.util import initialize_ui_thread, background_task
from gspc.output import install_output_log_handler
from threading import Thread, Event
from PyQt5 import QtWidgets
from gspc.control import Window


def event_thread():
    loop = asyncio.new_event_loop()

    def _run():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    Thread(name="EventProcessing", target=_run, daemon=True).start()
    return loop


_CRASH_LOG = os.path.join(os.path.expanduser("~"), "gspc_crash.log")


def install_crash_handlers():
    """Record otherwise-silent exits: unhandled Python exceptions and native crashes."""
    # Keep the file open for the life of the process; faulthandler writes to it on a hard crash
    # (e.g. inside the LabJack DLL or Qt) where no Python handler gets a chance to run.
    crash_file = open(_CRASH_LOG, "a", buffering=1)
    crash_file.write(f"\n=== GSPC started {time.strftime('%Y-%m-%d %H:%M:%S')} pid={os.getpid()} ===\n")
    faulthandler.enable(file=crash_file, all_threads=True)

    def log_unhandled(exc_type, exc_value, exc_tb):
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        crash_file.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} Unhandled exception:\n{text}")
        logging.getLogger().critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))

    # Replacing the default hook also stops PyQt5 from aborting on exceptions raised in slots.
    sys.excepthook = log_unhandled
    if hasattr(threading, "excepthook"):
        threading.excepthook = lambda args: log_unhandled(args.exc_type, args.exc_value, args.exc_traceback)
    return crash_file


def main():
    crash_file = install_crash_handlers()
    loop = event_thread()
    app = QtWidgets.QApplication(sys.argv)
    app.setStyleSheet("QLabel{font-size: 12pt;}")

    root_logger = logging.getLogger()
    if "--debug" in app.arguments():
        root_logger.setLevel(logging.DEBUG)
        console = logging.StreamHandler()
        formatter = logging.Formatter('%(asctime)s %(name)s: %(message)s')
        console.setFormatter(formatter)
        console.setLevel(logging.DEBUG)
        root_logger.addHandler(console)
    else:
        root_logger.setLevel(logging.INFO)

    initialize_ui_thread()

    enable_pfp: bool = True
    if "--simulate" in app.arguments():
        from gspc.ui.simulator import Display
        from gspc.control import Simulator
        simulator = Display()
        simulator.show()
        interface = Simulator(loop, simulator)
    else:
        from gspc.hw.instrument import Instrument
        interface = Instrument(loop)
        enable_pfp = interface.has_pfp
        loop.call_soon_threadsafe(lambda: background_task(interface.initialization()))

    window = Window(loop, interface, enable_pfp=enable_pfp)
    window.show()

    install_output_log_handler()

    rc = app.exec_()
    crash_file.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} Qt event loop exited normally, rc={rc}\n")
    logging.getLogger().info(f"GSPC exiting, rc={rc}")
    shutdown_complete = Event()

    async def safe_shutdown():
        await interface.shutdown()
        shutdown_complete.set()

    loop.call_soon_threadsafe(lambda: background_task(safe_shutdown()))
    shutdown_complete.wait(30)
    sys.exit(rc)


if __name__ == "__main__":
    sys.exit(main())
