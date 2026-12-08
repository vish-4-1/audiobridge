"""Entry point for Option 2 Linux Desktop Sender."""

from __future__ import annotations

import atexit
import logging
from pathlib import Path
import signal
import sys

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from audio_engine import AudioEngine
from transport import NativeTransport
from ui import MainWindow


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    transport = NativeTransport()
    audio_engine = AudioEngine(on_pcm_chunk=transport.send_pcm_frame)

    cleaned_up = False

    def shutdown() -> None:
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
        audio_engine.cleanup()
        transport.close()

    atexit.register(shutdown)
    audio_engine.start()

    app = QApplication(sys.argv)
    app.setApplicationName("PhoneSpeaker Native")
    app.aboutToQuit.connect(shutdown)

    window = MainWindow(
        audio_engine=audio_engine,
        transport=transport,
        on_close_callback=shutdown,
    )
    window.show()

    shutdown_requested = False

    def handle_signal(_signum: int, _frame) -> None:
        nonlocal shutdown_requested
        shutdown_requested = True

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    signal_timer = QTimer()
    signal_timer.setInterval(200)

    def check_signal() -> None:
        if shutdown_requested:
            signal_timer.stop()
            shutdown()
            app.quit()

    signal_timer.timeout.connect(check_signal)
    signal_timer.start()

    try:
        return app.exec()
    finally:
        shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
