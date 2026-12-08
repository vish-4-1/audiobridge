"""PipeWire / PulseAudio virtual sink management, stream routing, and PCM capture."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import shutil
import subprocess
import threading
import time
from typing import Callable


logger = logging.getLogger(__name__)

SINK_NAME = "PhoneSpeaker"
MONITOR_SOURCE = f"{SINK_NAME}.monitor"
SAMPLE_RATE = 48000
CHANNELS = 2
SAMPLE_WIDTH_BYTES = 2
CHUNK_MS = 10
CHUNK_BYTES = (SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH_BYTES * CHUNK_MS) // 1000  # 1920 bytes


@dataclass(frozen=True)
class SinkInput:
    """Active PulseAudio / PipeWire playback stream."""

    input_id: str
    sink_id: str
    client: str


@dataclass
class AudioStatus:
    """Snapshot of the audio engine state for the desktop UI."""

    sink_ready: bool
    routing_enabled: bool
    capturing: bool
    backend: str
    routed_streams: int
    last_error: str | None = None


class AudioEngine:
    """Manages the PhoneSpeaker virtual sink, routing, and 10ms raw PCM capture."""

    def __init__(self, on_pcm_chunk: Callable[[bytes], None]) -> None:
        self._on_pcm_chunk = on_pcm_chunk
        self._lock = threading.Lock()
        self._module_id: int | None = None
        self._previous_default_sink: str | None = None
        self._moved_inputs: dict[str, str] = {}
        self._routing_enabled = False
        self._running = False
        self._cleaned_up = False
        self._capture_proc: subprocess.Popen[bytes] | None = None
        self._capture_thread: threading.Thread | None = None
        self._backend = self._detect_capture_backend()
        self._last_error: str | None = None
        self._routed_streams = 0

    @staticmethod
    def _detect_capture_backend() -> str:
        if shutil.which("parec"):
            return "parec"
        if shutil.which("pw-cat"):
            return "pw-cat"
        return "none"

    @staticmethod
    def _run_pactl(*args: str, timeout: float = 3.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["pactl", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def _find_sink_info(self, sink_name: str) -> tuple[str, str] | None:
        """Return (sink_id, owner_module_or_empty) if sink exists."""
        proc = self._run_pactl("list", "short", "sinks")
        if proc.returncode != 0:
            return None
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1].strip() == sink_name:
                return parts[0].strip(), ""
        return None

    def _find_null_sink_module_ids(self) -> list[int]:
        """Find any loaded module-null-sink instances for PhoneSpeaker."""
        proc = self._run_pactl("list", "short", "modules")
        if proc.returncode != 0:
            return []
        ids: list[int] = []
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[1].strip() == "module-null-sink" and f"sink_name={SINK_NAME}" in parts[2]:
                try:
                    ids.append(int(parts[0].strip()))
                except ValueError:
                    continue
        return ids

    def _list_sink_names(self) -> list[tuple[str, str]]:
        """Return [(sink_id, sink_name), ...] for all sinks."""
        proc = self._run_pactl("list", "short", "sinks")
        if proc.returncode != 0:
            return []
        sinks: list[tuple[str, str]] = []
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                sinks.append((parts[0].strip(), parts[1].strip()))
        return sinks

    def _list_sink_inputs(self) -> list[SinkInput]:
        proc = self._run_pactl("list", "short", "sink-inputs")
        if proc.returncode != 0:
            return []
        inputs: list[SinkInput] = []
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                inputs.append(
                    SinkInput(
                        input_id=parts[0].strip(),
                        sink_id=parts[1].strip(),
                        client=parts[2].strip(),
                    )
                )
        return inputs

    def _get_default_sink(self) -> str | None:
        proc = self._run_pactl("get-default-sink")
        if proc.returncode != 0:
            return None
        name = proc.stdout.strip()
        return name or None

    def start(self) -> None:
        """Create virtual sink PhoneSpeaker and start capturing raw PCM."""
        with self._lock:
            self._cleaned_up = False
            self._setup_virtual_sink_locked()
            if self._backend == "none":
                self._last_error = "Neither 'parec' nor 'pw-cat' is installed."
                logger.error(self._last_error)
                return

            if not self._running:
                self._running = True
                self._capture_thread = threading.Thread(
                    target=self._capture_loop,
                    name="pcm-capture",
                    daemon=True,
                )
                self._capture_thread.start()

    def _setup_virtual_sink_locked(self) -> None:
        if not shutil.which("pactl"):
            self._last_error = "'pactl' binary not found. Install libpulse / pipewire-pulse."
            logger.error(self._last_error)
            return

        # Unload stale PhoneSpeaker modules from any previous unclean exit.
        for stale_id in self._find_null_sink_module_ids():
            self._run_pactl("unload-module", str(stale_id))

        proc = self._run_pactl(
            "load-module",
            "module-null-sink",
            "media.class=Audio/Sink",
            f"sink_name={SINK_NAME}",
            "channel_map=stereo",
        )
        if proc.returncode != 0:
            err = proc.stderr.strip() or f"pactl exited with code {proc.returncode}"
            self._last_error = f"Failed to create virtual sink: {err}"
            logger.error(self._last_error)
            self._module_id = None
            return

        try:
            self._module_id = int(proc.stdout.strip())
            self._last_error = None
            logger.info("Created virtual sink %s (module %d)", SINK_NAME, self._module_id)
        except ValueError:
            self._module_id = None
            self._last_error = f"Unexpected pactl output: {proc.stdout.strip()}"
            logger.error(self._last_error)

    def set_route_all(self, enable: bool) -> AudioStatus:
        """Route all active PC audio streams to PhoneSpeaker or restore them."""
        with self._lock:
            if enable:
                self._enable_routing_locked()
            else:
                self._disable_routing_locked()
            return self._status_locked()

    def _enable_routing_locked(self) -> None:
        if self._module_id is None and self._find_sink_info(SINK_NAME) is None:
            self._setup_virtual_sink_locked()
            if self._module_id is None and self._find_sink_info(SINK_NAME) is None:
                return

        current_default = self._get_default_sink()
        if current_default and current_default != SINK_NAME:
            self._previous_default_sink = current_default

        proc = self._run_pactl("set-default-sink", SINK_NAME)
        if proc.returncode != 0:
            self._last_error = proc.stderr.strip() or "Failed to set default sink."
            return

        moved = 0
        for stream in self._list_sink_inputs():
            self._moved_inputs.setdefault(stream.input_id, stream.sink_id)
            move_proc = self._run_pactl("move-sink-input", stream.input_id, SINK_NAME)
            if move_proc.returncode == 0:
                moved += 1

        self._routing_enabled = True
        self._routed_streams = moved
        self._last_error = None
        logger.info("Routed %d active audio streams to %s", moved, SINK_NAME)

    def _disable_routing_locked(self) -> None:
        sinks = self._list_sink_names()
        valid_sink_ids = {sid for sid, name in sinks if name != SINK_NAME}
        valid_sink_names = {name for _, name in sinks if name != SINK_NAME}

        fallback_sink = self._previous_default_sink
        if not fallback_sink or fallback_sink not in valid_sink_names:
            fallback_sink = next((name for _, name in sinks if name != SINK_NAME), None)

        if fallback_sink:
            self._run_pactl("set-default-sink", fallback_sink)

        phone_sink_info = self._find_sink_info(SINK_NAME)
        phone_sink_id = phone_sink_info[0] if phone_sink_info else None

        for stream in self._list_sink_inputs():
            if phone_sink_id is not None and stream.sink_id != phone_sink_id:
                continue
            prev_sink_id = self._moved_inputs.get(stream.input_id)
            target = prev_sink_id if (prev_sink_id and prev_sink_id in valid_sink_ids) else fallback_sink
            if target:
                self._run_pactl("move-sink-input", stream.input_id, target)

        self._moved_inputs.clear()
        self._routing_enabled = False
        self._routed_streams = 0
        logger.info("Restored PC audio routing to %s", fallback_sink or "system default")

    def _build_capture_cmd(self) -> list[str]:
        if self._backend == "parec":
            return [
                "parec",
                "--raw",
                f"--device={MONITOR_SOURCE}",
                f"--rate={SAMPLE_RATE}",
                "--format=s16le",
                f"--channels={CHANNELS}",
                f"--latency-msec={CHUNK_MS}",
                f"--process-time-msec={CHUNK_MS}",
                "--client-name=PhoneSpeakerCapture",
            ]
        return [
            "pw-cat",
            "--record",
            "--raw",
            f"--rate={SAMPLE_RATE}",
            f"--channels={CHANNELS}",
            "--format=s16",
            f"--latency={CHUNK_MS}ms",
            f"--target={SINK_NAME}",
            "-P",
            "stream.capture.sink=true",
            "-",
        ]

    def _capture_loop(self) -> None:
        """Continuously spawn capture subprocess and emit exact 1920-byte PCM frames."""
        cmd = self._build_capture_cmd()
        while True:
            with self._lock:
                if not self._running:
                    return

            proc: subprocess.Popen[bytes] | None = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
                with self._lock:
                    self._capture_proc = proc
                    self._last_error = None

                stdout = proc.stdout
                if stdout is None:
                    raise RuntimeError("Capture stdout pipe unavailable")

                pending = bytearray()
                while True:
                    with self._lock:
                        if not self._running:
                            break
                    data = stdout.read(CHUNK_BYTES)
                    if not data:
                        break
                    pending.extend(data)
                    while len(pending) >= CHUNK_BYTES:
                        frame = bytes(pending[:CHUNK_BYTES])
                        del pending[:CHUNK_BYTES]
                        self._on_pcm_chunk(frame)

                if proc.poll() is not None and proc.returncode not in (0, -15, -9):
                    err = ""
                    if proc.stderr is not None:
                        err = proc.stderr.read().decode("utf-8", errors="replace").strip()
                    with self._lock:
                        if self._running:
                            self._last_error = f"{self._backend} exited ({proc.returncode}): {err}"
                            logger.warning(self._last_error)
            except Exception as exc:
                with self._lock:
                    if self._running:
                        self._last_error = f"Audio capture error: {exc}"
                        logger.exception("Audio capture loop failed")
            finally:
                with self._lock:
                    self._capture_proc = None
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()

            with self._lock:
                if not self._running:
                    return
            time.sleep(0.5)

    def _status_locked(self) -> AudioStatus:
        return AudioStatus(
            sink_ready=self._module_id is not None or self._find_sink_info(SINK_NAME) is not None,
            routing_enabled=self._routing_enabled,
            capturing=self._running and self._capture_proc is not None,
            backend=self._backend,
            routed_streams=self._routed_streams,
            last_error=self._last_error,
        )

    def get_status(self) -> AudioStatus:
        """Return current audio sink, routing, and capture state."""
        with self._lock:
            return self._status_locked()

    def cleanup(self) -> None:
        """Restore PC audio routing, stop capture, and unload the virtual sink."""
        with self._lock:
            if self._cleaned_up:
                return
            self._cleaned_up = True
            self._running = False

            if self._routing_enabled:
                try:
                    self._disable_routing_locked()
                except Exception:
                    logger.exception("Failed to restore routing during cleanup")

            proc = self._capture_proc
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
            self._capture_proc = None

            if self._module_id is not None:
                self._run_pactl("unload-module", str(self._module_id))
                logger.info("Unloaded virtual sink module %d", self._module_id)
                self._module_id = None
            else:
                for mod_id in self._find_null_sink_module_ids():
                    self._run_pactl("unload-module", str(mod_id))

