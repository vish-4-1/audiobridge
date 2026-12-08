"""Hotspot gateway discovery, UDP PCM sender (port 5005), and TCP control client (port 5006)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import ipaddress
import json
import logging
import socket
import struct
import subprocess
import sys
import threading
import time


logger = logging.getLogger(__name__)

UDP_AUDIO_PORT = 5005
TCP_CONTROL_PORT = 5006
HEADER_STRUCT = struct.Struct(">II")  # uint32 seq, uint32 timestamp_ms


@dataclass(frozen=True)
class TransportStats:
    """Thread-safe snapshot of UDP/TCP connection telemetry."""

    state: str  # "disconnected" | "connecting" | "connected"
    target_ip: str
    rtt_ms: float | None
    bitrate_kbps: float
    packet_loss: int
    last_error: str | None = None


def _detect_gateway_windows() -> str:
    """Detect default gateway on Windows via `route print 0.0.0.0` or `ipconfig`."""
    try:
        proc = subprocess.run(
            ["route", "print", "0.0.0.0"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode == 0:
            candidates: list[tuple[int, str]] = []
            for line in proc.stdout.splitlines():
                tokens = line.split()
                if len(tokens) >= 4 and tokens[0] == "0.0.0.0" and tokens[1] == "0.0.0.0":
                    gw = tokens[2]
                    try:
                        ipaddress.IPv4Address(gw)
                    except ipaddress.AddressValueError:
                        continue
                    score = 50 if gw.startswith("192.168.") else 10
                    if gw.startswith(("192.168.43.", "192.168.137.")):
                        score += 20
                    candidates.append((score, gw))
            if candidates:
                candidates.sort(key=lambda item: -item[0])
                return candidates[0][1]
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        proc = subprocess.run(["ipconfig"], capture_output=True, text=True, timeout=3.0, check=False)
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if "Default Gateway" in line and ":" in line:
                    gw = line.split(":", 1)[1].strip()
                    try:
                        ipaddress.IPv4Address(gw)
                        return gw
                    except ipaddress.AddressValueError:
                        continue
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def detect_gateway_ip() -> str:
    """Detect the Android hotspot IP via `ip route show default` (Linux) or `route print` (Windows)."""
    if sys.platform == "win32":
        return _detect_gateway_windows()
    try:
        proc = subprocess.run(
            ["ip", "route", "show", "default"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode != 0:
            return ""
        candidates: list[tuple[int, str]] = []
        for line in proc.stdout.splitlines():
            tokens = line.split()
            if "via" not in tokens:
                continue
            via_idx = tokens.index("via")
            if via_idx + 1 >= len(tokens):
                continue
            gw_ip = tokens[via_idx + 1]
            try:
                ipaddress.IPv4Address(gw_ip)
            except ipaddress.AddressValueError:
                continue
            dev_name = ""
            if "dev" in tokens:
                dev_idx = tokens.index("dev")
                if dev_idx + 1 < len(tokens):
                    dev_name = tokens[dev_idx + 1]
            score = 100 if dev_name.startswith(("wl", "wlan", "wlp")) else 10
            if gw_ip.startswith("192.168."):
                score += 20
            candidates.append((score, gw_ip))
        if candidates:
            candidates.sort(key=lambda item: -item[0])
            return candidates[0][1]
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


class NativeTransport:
    """Streams sequenced 10ms PCM UDP packets and manages the TCP control link."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = "disconnected"
        self._target_ip = ""
        self._last_error: str | None = None
        self._rtt_ms: float | None = None
        self._packet_loss = 0

        self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._tcp_sock: socket.socket | None = None
        self._control_thread: threading.Thread | None = None
        self._stop_event = threading.Event()

        self._seq = 0
        self._sent_window: deque[tuple[float, int]] = deque()
        self._pending_pings: dict[int, float] = {}

    def connect(self, target_ip: str) -> None:
        clean_ip = target_ip.strip()
        try:
            ipaddress.IPv4Address(clean_ip)
        except ipaddress.AddressValueError:
            with self._lock:
                self._state = "disconnected"
                self._last_error = f"Invalid IPv4 address: {clean_ip or '<empty>'}"
            return

        self.disconnect()

        with self._lock:
            self._target_ip = clean_ip
            self._state = "connecting"
            self._last_error = None
            self._rtt_ms = None
            self._packet_loss = 0
            self._seq = 0
            self._sent_window.clear()
            self._pending_pings.clear()

        self._stop_event.clear()
        self._control_thread = threading.Thread(
            target=self._control_loop,
            args=(clean_ip,),
            name="tcp-control",
            daemon=True,
        )
        self._control_thread.start()

    def disconnect(self) -> None:
        self._stop_event.set()
        with self._lock:
            sock = self._tcp_sock
            self._tcp_sock = None
            self._state = "disconnected"
            self._rtt_ms = None
        if sock is not None:
            try:
                sock.sendall(b'{"type":"stop"}\n')
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self._control_thread is not None and self._control_thread.is_alive():
            self._control_thread.join(timeout=1.5)
        self._control_thread = None

    def send_pcm_frame(self, pcm_bytes: bytes) -> None:
        """Called from the capture thread to transmit a 10ms UDP audio packet."""
        with self._lock:
            if self._state != "connected":
                return
            target_ip = self._target_ip
            seq = self._seq
            self._seq = (self._seq + 1) & 0xFFFFFFFF

        ts_ms = int(time.monotonic() * 1000) & 0xFFFFFFFF
        packet = HEADER_STRUCT.pack(seq, ts_ms) + pcm_bytes
        try:
            self._udp_sock.sendto(packet, (target_ip, UDP_AUDIO_PORT))
        except OSError:
            return

        now = time.monotonic()
        cutoff = now - 1.0
        with self._lock:
            self._sent_window.append((now, len(pcm_bytes)))
            while self._sent_window and self._sent_window[0][0] < cutoff:
                self._sent_window.popleft()

    def _control_loop(self, target_ip: str) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(3.0)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.connect((target_ip, TCP_CONTROL_PORT))
            with self._lock:
                self._tcp_sock = sock

            hello = json.dumps(
                {
                    "type": "hello",
                    "sampleRate": 48000,
                    "channels": 2,
                    "bitsPerSample": 16,
                    "chunkMs": 10,
                    "udpPort": UDP_AUDIO_PORT,
                }
            ) + "\n"
            sock.sendall(hello.encode("utf-8"))
            sock.sendall(b'{"type":"start"}\n')

            with self._lock:
                self._state = "connected"
                self._last_error = None

            sock.settimeout(0.25)
            rx_buf = bytearray()
            last_ping = 0.0

            while not self._stop_event.is_set():
                now = time.monotonic()
                if now - last_ping >= 1.0:
                    ping_id = int(now * 1000) & 0x7FFFFFFF
                    with self._lock:
                        self._pending_pings[ping_id] = now
                    ping_msg = json.dumps({"type": "ping", "t": ping_id}) + "\n"
                    sock.sendall(ping_msg.encode("utf-8"))
                    last_ping = now

                try:
                    chunk = sock.recv(4096)
                    if not chunk:
                        raise ConnectionResetError("Phone closed control connection")
                    rx_buf.extend(chunk)
                    while b"\n" in rx_buf:
                        idx = rx_buf.index(b"\n")
                        line = bytes(rx_buf[:idx]).decode("utf-8", errors="replace").strip()
                        del rx_buf[: idx + 1]
                        if line:
                            self._handle_control_message(line)
                except socket.timeout:
                    continue

        except OSError as exc:
            if not self._stop_event.is_set():
                with self._lock:
                    self._last_error = f"Control connection failed: {exc}"
        finally:
            with self._lock:
                self._tcp_sock = None
                self._state = "disconnected"
            try:
                sock.close()
            except OSError:
                pass

    def _handle_control_message(self, raw_line: str) -> None:
        try:
            msg = json.loads(raw_line)
        except json.JSONDecodeError:
            return

        msg_type = msg.get("type")
        if msg_type == "pong":
            ping_id = msg.get("t")
            dropped = msg.get("dropped")
            now = time.monotonic()
            with self._lock:
                if isinstance(ping_id, int) and ping_id in self._pending_pings:
                    sent_at = self._pending_pings.pop(ping_id)
                    self._rtt_ms = (now - sent_at) * 1000.0
                if isinstance(dropped, int) and dropped >= 0:
                    self._packet_loss = dropped

    def get_stats(self) -> TransportStats:
        now = time.monotonic()
        cutoff = now - 1.0
        with self._lock:
            while self._sent_window and self._sent_window[0][0] < cutoff:
                self._sent_window.popleft()
            total_bytes = sum(size for _, size in self._sent_window)
            return TransportStats(
                state=self._state,
                target_ip=self._target_ip,
                rtt_ms=self._rtt_ms,
                bitrate_kbps=(total_bytes * 8.0) / 1000.0,
                packet_loss=self._packet_loss,
                last_error=self._last_error,
            )

    def close(self) -> None:
        self.disconnect()
        try:
            self._udp_sock.close()
        except OSError:
            pass
