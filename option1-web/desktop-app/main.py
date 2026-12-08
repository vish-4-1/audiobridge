"""Desktop application entry point for PhoneSpeaker."""

from __future__ import annotations

import atexit
import logging
import os
from pathlib import Path
import signal
import sys

# Ensure sibling modules inside desktop-app/ are importable regardless of cwd.
APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from audio_engine import AudioEngine
from server import AudioBroadcaster, BackgroundServer
from ui import MainWindow


DEFAULT_PORT = int(os.environ.get("AUDIOBRIDGE_PORT", os.environ.get("PHONESPEAKER_PORT", "8000")))


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    broadcaster = AudioBroadcaster()
    audio_engine = AudioEngine(on_pcm_chunk=broadcaster.push_chunk)
    server = BackgroundServer(broadcaster=broadcaster, host="0.0.0.0", port=DEFAULT_PORT)

    cleaned_up = False

    def shutdown() -> None:
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
        audio_engine.cleanup()
        server.stop()

    atexit.register(shutdown)

    audio_engine.start()
    server.start()

    app = QApplication(sys.argv)
    app.setApplicationName("AudioBridge")
    app.aboutToQuit.connect(shutdown)

    window = MainWindow(
        audio_engine=audio_engine,
        broadcaster=broadcaster,
        port=DEFAULT_PORT,
        on_close_callback=shutdown,
    )
    window.show()

    shutdown_requested = False

    def handle_signal(_signum: int, _frame) -> None:
        nonlocal shutdown_requested
        shutdown_requested = True

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    # Periodic no-op timer lets Python process POSIX signals promptly inside Qt's loop.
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

