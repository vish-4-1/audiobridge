"""Cross-platform audio capture: PipeWire/PulseAudio on Linux, WASAPI Loopback on Windows."""

from __future__ import annotations

from array import array
from dataclasses import dataclass
import logging
import shutil
import subprocess
import sys
import threading
import time
from typing import Callable


logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"
SINK_NAME = "AudioBridge"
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


def apply_pcm_gain(pcm_bytes: bytes, gain: float) -> bytes:
    """Scale 16-bit signed LE PCM samples by `gain` with int16 saturation."""
    if abs(gain - 1.0) < 1e-3:
        return pcm_bytes
    if gain <= 0.0:
        return b"\x00" * len(pcm_bytes)

    samples = array("h")
    samples.frombytes(pcm_bytes)
    if sys.byteorder != "little":
        samples.byteswap()

    for i, sample in enumerate(samples):
        scaled = int(sample * gain)
        if scaled > 32767:
            scaled = 32767
        elif scaled < -32768:
            scaled = -32768
        samples[i] = scaled

    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def _convert_loopback_pcm(raw: bytes, src_channels: int, src_rate: int) -> bytes:
    """Convert raw int16 WASAPI loopback PCM to 48000 Hz stereo int16 LE."""
    import numpy as np

    samples = np.frombuffer(raw, dtype=np.int16)
    if samples.size == 0:
        return b""

    frame_count = samples.size // src_channels
    if frame_count <= 0:
        return b""
    samples = samples[: frame_count * src_channels].reshape(frame_count, src_channels)

    if src_channels == 1:
        stereo = np.column_stack((samples[:, 0], samples[:, 0]))
    else:
        stereo = samples[:, :2]

    if src_rate != SAMPLE_RATE and frame_count > 1:
        out_frames = max(1, int(round(frame_count * SAMPLE_RATE / src_rate)))
        x_old = np.linspace(0.0, 1.0, frame_count, endpoint=False)
        x_new = np.linspace(0.0, 1.0, out_frames, endpoint=False)
        left = np.interp(x_new, x_old, stereo[:, 0].astype(np.float32))
        right = np.interp(x_new, x_old, stereo[:, 1].astype(np.float32))
        stereo = np.clip(np.column_stack((left, right)), -32768, 32767).astype(np.int16)

    return np.ascontiguousarray(stereo, dtype="<i2").tobytes()


class AudioEngine:
    """Manages audio capture on Linux (PipeWire/PulseAudio) and Windows (WASAPI Loopback)."""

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
        self._win_capturing = False
        self._win_stop_event = threading.Event()
        self._backend = self._detect_capture_backend()
        self._last_error: str | None = None
        self._routed_streams = 0
        self._gain = 1.0

    @staticmethod
    def _detect_capture_backend() -> str:
        if IS_WINDOWS:
            try:
                import pyaudiowpatch  # noqa: F401
                import numpy  # noqa: F401
                return "wasapi"
            except ImportError:
                return "none"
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

    def set_gain(self, gain: float) -> None:
        with self._lock:
            self._gain = max(0.0, min(2.0, gain))

    def _find_sink_info(self, sink_name: str) -> str | None:
        proc = self._run_pactl("list", "short", "sinks")
        if proc.returncode != 0:
            return None
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1].strip() == sink_name:
                return parts[0].strip()
        return None

    def _find_null_sink_module_ids(self) -> list[int]:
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
        return proc.stdout.strip() or None

    def start(self) -> None:
        with self._lock:
            self._cleaned_up = False
            if self._backend == "none":
                self._last_error = (
                    "Install pyaudiowpatch and numpy for Windows WASAPI loopback."
                    if IS_WINDOWS
                    else "Neither 'parec' nor 'pw-cat' is installed."
                )
                logger.error(self._last_error)
                return

            if IS_WINDOWS:
                self._last_error = None
                return

            self._setup_virtual_sink_locked()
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
        except ValueError:
            self._module_id = None
            self._last_error = f"Unexpected pactl output: {proc.stdout.strip()}"

    def set_route_all(self, enable: bool) -> AudioStatus:
        if IS_WINDOWS:
            if enable:
                self._start_windows_loopback()
            else:
                self._stop_windows_loopback()
            return self.get_status()

        with self._lock:
            if enable:
                self._enable_routing_locked()
            else:
                self._disable_routing_locked()
            return self._status_locked()

    def _start_windows_loopback(self) -> None:
        with self._lock:
            if self._backend == "none":
                self._last_error = "pyaudiowpatch or numpy is missing."
                return
            if self._running:
                return
            self._running = True
            self._routing_enabled = True
            self._last_error = None
            self._win_stop_event.clear()
            self._capture_thread = threading.Thread(
                target=self._windows_capture_loop,
                name="wasapi-loopback",
                daemon=True,
            )
            self._capture_thread.start()

    def _stop_windows_loopback(self) -> None:
        thread: threading.Thread | None = None
        with self._lock:
            self._running = False
            self._routing_enabled = False
            self._win_capturing = False
            self._win_stop_event.set()
            thread = self._capture_thread
            self._capture_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def _windows_capture_loop(self) -> None:
        import pyaudiowpatch as pyaudio

        pa = None
        stream = None
        try:
            pa = pyaudio.PyAudio()
            wasapi_info = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            default_speakers = pa.get_device_info_by_index(wasapi_info["defaultOutputDevice"])

            loopback = default_speakers
            if not loopback.get("isLoopbackDevice", False):
                matched = None
                for candidate in pa.get_loopback_device_info_generator():
                    if default_speakers["name"] in candidate["name"]:
                        matched = candidate
                        break
                if matched is None:
                    matched = pa.get_default_wasapi_loopback()
                loopback = matched

            src_rate = int(loopback["defaultSampleRate"])
            src_channels = max(1, int(loopback["maxInputChannels"]))
            frames_per_buffer = max(128, int(round(src_rate * CHUNK_MS / 1000.0)))

            stream = pa.open(
                format=pyaudio.paInt16,
                channels=src_channels,
                rate=src_rate,
                frames_per_buffer=frames_per_buffer,
                input=True,
                input_device_index=int(loopback["index"]),
            )
            with self._lock:
                self._win_capturing = True
                self._last_error = None

            pending = bytearray()
            while not self._win_stop_event.is_set():
                raw = stream.read(frames_per_buffer, exception_on_overflow=False)
                converted = _convert_loopback_pcm(raw, src_channels, src_rate)
                if not converted:
                    continue
                pending.extend(converted)
                while len(pending) >= CHUNK_BYTES:
                    frame = bytes(pending[:CHUNK_BYTES])
                    del pending[:CHUNK_BYTES]
                    with self._lock:
                        gain = self._gain
                    if gain != 1.0:
                        frame = apply_pcm_gain(frame, gain)
                    self._on_pcm_chunk(frame)
        except Exception as exc:
            with self._lock:
                if self._running:
                    self._last_error = f"WASAPI loopback error: {exc}"
                    self._routing_enabled = False
                    self._running = False
                logger.exception("Windows WASAPI loopback capture failed")
        finally:
            with self._lock:
                self._win_capturing = False
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            if pa is not None:
                try:
                    pa.terminate()
                except Exception:
                    pass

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

    def _disable_routing_locked(self) -> None:
        sinks = self._list_sink_names()
        valid_sink_ids = {sid for sid, name in sinks if name != SINK_NAME}
        valid_sink_names = {name for _, name in sinks if name != SINK_NAME}

        fallback_sink = self._previous_default_sink
        if not fallback_sink or fallback_sink not in valid_sink_names:
            fallback_sink = next((name for _, name in sinks if name != SINK_NAME), None)

        if fallback_sink:
            self._run_pactl("set-default-sink", fallback_sink)

        phone_sink_id = self._find_sink_info(SINK_NAME)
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
                "--client-name=AudioBridgeNative",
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
        cmd = self._build_capture_cmd()
        while True:
            with self._lock:
                if not self._running:
                    return

            proc: subprocess.Popen[bytes] | None = None
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
                with self._lock:
                    self._capture_proc = proc
                    self._last_error = None

                stdout = proc.stdout
                if stdout is None:
                    raise RuntimeError("Capture stdout unavailable")

                pending = bytearray()
                while True:
                    with self._lock:
                        if not self._running:
                            break
                        gain = self._gain
                    data = stdout.read(CHUNK_BYTES)
                    if not data:
                        break
                    pending.extend(data)
                    while len(pending) >= CHUNK_BYTES:
                        frame = bytes(pending[:CHUNK_BYTES])
                        del pending[:CHUNK_BYTES]
                        if gain != 1.0:
                            frame = apply_pcm_gain(frame, gain)
                        self._on_pcm_chunk(frame)

                if proc.poll() is not None and proc.returncode not in (0, -15, -9):
                    err = ""
                    if proc.stderr is not None:
                        err = proc.stderr.read().decode("utf-8", errors="replace").strip()
                    with self._lock:
                        if self._running:
                            self._last_error = f"{self._backend} exited ({proc.returncode}): {err}"
            except Exception as exc:
                with self._lock:
                    if self._running:
                        self._last_error = f"Audio capture error: {exc}"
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
        if IS_WINDOWS:
            return AudioStatus(
                sink_ready=self._backend == "wasapi",
                routing_enabled=self._routing_enabled,
                capturing=self._win_capturing,
                backend=self._backend,
                routed_streams=1 if self._win_capturing else 0,
                last_error=self._last_error,
            )
        return AudioStatus(
            sink_ready=self._module_id is not None or self._find_sink_info(SINK_NAME) is not None,
            routing_enabled=self._routing_enabled,
            capturing=self._running and self._capture_proc is not None,
            backend=self._backend,
            routed_streams=self._routed_streams,
            last_error=self._last_error,
        )

    def get_status(self) -> AudioStatus:
        with self._lock:
            return self._status_locked()

    def cleanup(self) -> None:
        if IS_WINDOWS:
            with self._lock:
                if self._cleaned_up:
                    return
                self._cleaned_up = True
            self._stop_windows_loopback()
            return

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
                self._module_id = None
            else:
                for mod_id in self._find_null_sink_module_ids():
                    self._run_pactl("unload-module", str(mod_id))
