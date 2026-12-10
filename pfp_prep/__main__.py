import argparse
import logging
import sys
import threading
import asyncio

from PyQt5 import QtWidgets

from gspc.util import initialize_ui_thread, background_task


def event_thread() -> asyncio.AbstractEventLoop:
    loop = asyncio.new_event_loop()

    def _run():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    threading.Thread(name="EventProcessing", target=_run, daemon=True).start()
    return loop


def main():
    parser = argparse.ArgumentParser(description="Automated M4 PFP manifold leak check")
    parser.add_argument("--simulate", action="store_true", help="Use simulated hardware")
    parser.add_argument("--debug", action="store_true", help="Verbose console logging")
    args, qt_args = parser.parse_known_args()

    root = logging.getLogger()
    root.setLevel(logging.DEBUG if args.debug else logging.INFO)
    if args.debug:
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter('%(asctime)s %(name)s: %(message)s'))
        root.addHandler(console)

    loop = event_thread()
    app = QtWidgets.QApplication([sys.argv[0]] + qt_args)
    initialize_ui_thread()

    from .window import MainWindow, SimulatorPanel
    panel = None
    if args.simulate:
        from .hardware import SimulatedHardware
        hw = SimulatedHardware()
        panel = SimulatorPanel(hw)
        panel.show()
    else:
        from .hardware import RealHardware
        try:
            hw = RealHardware(loop)
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                None, "PFP Prep",
                f"Could not open the instrument hardware:\n{e}\n\nIs gspc still running?")
            return 1

    window = MainWindow(loop, hw, simulated=args.simulate)
    window.show()
    rc = app.exec_()

    # Leave the manifold sealed and the pump un-isolated on exit.
    done = threading.Event()

    async def shutdown():
        try:
            await hw.safe_state()
        finally:
            done.set()

    loop.call_soon_threadsafe(lambda: background_task(shutdown()))
    done.wait(15)
    return rc


if __name__ == "__main__":
    sys.exit(main())
