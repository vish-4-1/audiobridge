"""Network interface detection and QR code generation for local Wi-Fi hotspots."""

from __future__ import annotations

from dataclasses import dataclass
import io
import ipaddress
import json
import re
import socket
import subprocess
import sys

import qrcode
from qrcode.constants import ERROR_CORRECT_M


IS_WINDOWS = sys.platform == "win32"

_VIRTUAL_PREFIXES = (
    "lo",
    "docker",
    "br-",
    "veth",
    "virbr",
    "vmnet",
    "vbox",
    "tun",
    "tap",
    "wg",
    "tailscale",
    "zt",
)
_WIFI_PREFIXES = ("wl", "wlan", "wlp")


@dataclass(frozen=True)
class NetworkInterface:
    """Represents a candidate local IPv4 network interface."""

    name: str
    ip: str
    is_wifi: bool
    score: int


def _score_interface(name: str, ip: str) -> int:
    """Rank interfaces so Android Wi-Fi hotspots (192.168.x.x on wl*) come first."""
    lower = name.lower()
    score = 0
    if any(lower.startswith(prefix) for prefix in _WIFI_PREFIXES) or "wi-fi" in lower or "wireless" in lower:
        score += 100
    elif lower.startswith(("usb", "rndis", "enp", "eth")) or "ethernet" in lower:
        score += 30

    if ip.startswith("192.168."):
        score += 50
        if ip.startswith(("192.168.43.", "192.168.42.", "192.168.137.")):
            score += 20
    elif ip.startswith("172."):
        score += 20
    elif ip.startswith("10."):
        score += 15

    return score


def _is_virtual_interface(name: str) -> bool:
    lower = name.lower()
    if any(lower.startswith(prefix) for prefix in _VIRTUAL_PREFIXES):
        return True
    return any(tok in lower for tok in ("vethernet", "wsl", "virtualbox", "vmware", "hyper-v", "loopback"))


def _detect_via_ip_cli() -> list[NetworkInterface]:
    """Linux: query active IPv4 interfaces using `ip -j -4 addr show up`."""
    try:
        proc = subprocess.run(
            ["ip", "-j", "-4", "addr", "show", "up"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        data = json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return []

    results: list[NetworkInterface] = []
    for iface in data:
        name = str(iface.get("ifname", ""))
        if not name or _is_virtual_interface(name):
            continue
        is_wifi = any(name.startswith(prefix) for prefix in _WIFI_PREFIXES)
        for addr in iface.get("addr_info", []):
            if addr.get("family") != "inet":
                continue
            ip = str(addr.get("local", ""))
            if not ip or ip.startswith("127."):
                continue
            try:
                parsed = ipaddress.IPv4Address(ip)
            except ipaddress.AddressValueError:
                continue
            if parsed.is_link_local or parsed.is_loopback:
                continue
            results.append(
                NetworkInterface(
                    name=name,
                    ip=ip,
                    is_wifi=is_wifi,
                    score=_score_interface(name, ip),
                )
            )
    return results


def _detect_via_ipconfig() -> list[NetworkInterface]:
    """Windows: parse `ipconfig` for active IPv4 addresses, prioritizing Wi-Fi."""
    try:
        proc = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode != 0:
            return []
    except (OSError, subprocess.SubprocessError):
        return []

    results: list[NetworkInterface] = []
    current_adapter = ""
    ipv4_re = re.compile(r"IPv4 Address[^:]*:\s*([0-9]+\.[0-9]+\.[0-9]+\.[0-9]+)")

    for line in proc.stdout.splitlines():
        if line and not line[0].isspace() and line.rstrip().endswith(":"):
            current_adapter = line.rstrip()[:-1].strip()
            continue
        if not current_adapter or _is_virtual_interface(current_adapter):
            continue
        match = ipv4_re.search(line)
        if not match:
            continue
        ip = match.group(1)
        try:
            parsed = ipaddress.IPv4Address(ip)
        except ipaddress.AddressValueError:
            continue
        if parsed.is_link_local or parsed.is_loopback:
            continue
        lower = current_adapter.lower()
        is_wifi = "wi-fi" in lower or "wireless" in lower or "wlan" in lower
        short_name = "Wi-Fi" if is_wifi else current_adapter[:18]
        results.append(
            NetworkInterface(
                name=short_name,
                ip=ip,
                is_wifi=is_wifi,
                score=_score_interface(current_adapter, ip),
            )
        )
    return results


def _detect_via_udp_probe() -> str | None:
    """Fallback route probe that does not transmit packets."""
    for target in ("192.168.43.1", "8.8.8.8", "1.1.1.1"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((target, 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            continue
        finally:
            sock.close()
    return None


def list_local_interfaces() -> list[NetworkInterface]:
    """Return candidate local IPv4 interfaces sorted by hotspot suitability."""
    interfaces = _detect_via_ipconfig() if IS_WINDOWS else _detect_via_ip_cli()
    if interfaces:
        return sorted(interfaces, key=lambda item: (-item.score, item.name, item.ip))

    probe_ip = _detect_via_udp_probe()
    if probe_ip:
        return [
            NetworkInterface(
                name="default",
                ip=probe_ip,
                is_wifi=probe_ip.startswith("192.168."),
                score=_score_interface("default", probe_ip),
            )
        ]

    return [NetworkInterface(name="loopback", ip="127.0.0.1", is_wifi=False, score=-1)]


def get_primary_ip() -> str:
    """Return the best local IPv4 address for phones on the same Wi-Fi hotspot."""
    return list_local_interfaces()[0].ip


def build_url(ip: str, port: int = 8000) -> str:
    """Build the HTTP URL displayed in the UI and encoded in the QR code."""
    return f"http://{ip}:{port}"


def generate_qr_png(url: str, box_size: int = 8, border: int = 2) -> bytes:
    """Render a high-contrast PNG QR code for the given URL."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=box_size,
        border=border,
    )
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="#0b0e14", back_color="#ffffff").convert("RGB")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()
