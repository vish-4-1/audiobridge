"""Dark minimalist PyQt6 desktop window for PhoneSpeaker."""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QCloseEvent, QFont, QGuiApplication, QPixmap
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from audio_engine import AudioEngine, IS_WINDOWS
from network import NetworkInterface, build_url, generate_qr_png, list_local_interfaces
from server import AudioBroadcaster


DARK_STYLESHEET = """
QMainWindow, QWidget#root {
    background-color: #0b0e14;
    color: #e6edf3;
    font-family: "Inter", "Noto Sans", "Segoe UI", sans-serif;
}
QFrame#card {
    background-color: #131822;
    border: 1px solid #202838;
    border-radius: 14px;
}
QFrame#qrContainer {
    background-color: #ffffff;
    border-radius: 12px;
    padding: 8px;
}
QLabel#title {
    font-size: 20px;
    font-weight: 700;
    color: #f8fafc;
}
QLabel#subtitle {
    font-size: 12px;
    color: #8b949e;
}
QLabel#sectionLabel {
    font-size: 11px;
    font-weight: 600;
    color: #7d8590;
    text-transform: uppercase;
    letter-spacing: 0.8px;
}
QLabel#urlLabel {
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: 13px;
    font-weight: 600;
    color: #22d3ee;
    background-color: #0d1118;
    border: 1px solid #1f2737;
    border-radius: 8px;
    padding: 8px 10px;
}
QLabel#statValue {
    font-size: 17px;
    font-weight: 700;
    color: #f0f6fc;
}
QLabel#pillIdle {
    font-size: 12px;
    font-weight: 600;
    color: #9ca3af;
    background-color: #1a202c;
    border: 1px solid #2a3346;
    border-radius: 11px;
    padding: 4px 10px;
}
QLabel#pillConnected {
    font-size: 12px;
    font-weight: 600;
    color: #10b981;
    background-color: #0c261f;
    border: 1px solid #14533f;
    border-radius: 11px;
    padding: 4px 10px;
}
QComboBox {
    background-color: #0d1118;
    color: #c9d1d9;
    border: 1px solid #222b3d;
    border-radius: 8px;
    padding: 6px 10px;
    font-size: 12px;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background-color: #131822;
    color: #e6edf3;
    selection-background-color: #1f2a3d;
    border: 1px solid #222b3d;
}
QPushButton#secondaryBtn {
    background-color: #1a2130;
    color: #d1d5db;
    border: 1px solid #273145;
    border-radius: 8px;
    padding: 7px 12px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#secondaryBtn:hover {
    background-color: #232c40;
    border-color: #364460;
}
QPushButton#routeBtn {
    background-color: #1a2232;
    color: #e6edf3;
    border: 1px solid #2c3850;
    border-radius: 10px;
    padding: 13px 16px;
    font-size: 14px;
    font-weight: 700;
}
QPushButton#routeBtn:hover {
    background-color: #222d42;
    border-color: #3b4b6b;
}
QPushButton#routeBtn:checked {
    background-color: #0e3338;
    color: #22d3ee;
    border: 1px solid #167a8a;
}
QPushButton#routeBtn:checked:hover {
    background-color: #123e44;
}
"""


class MainWindow(QMainWindow):
    """Main desktop control panel displaying QR auto-connect, stats, and audio routing."""

    def __init__(
        self,
        audio_engine: AudioEngine,
        broadcaster: AudioBroadcaster,
        port: int = 8000,
        on_close_callback=None,
    ) -> None:
        super().__init__()
        self._audio = audio_engine
        self._broadcaster = broadcaster
        self._port = port
        self._on_close_callback = on_close_callback
        self._interfaces: list[NetworkInterface] = []
        self._current_url = ""
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.timeout.connect(self._reset_copy_button)

        self.setWindowTitle("AudioBridge")
        self.setMinimumWidth(420)
        self.setMaximumWidth(500)
        self.setStyleSheet(DARK_STYLESHEET)

        self._build_ui()
        self._refresh_network(preserve_selection=False)

        self._poll_timer = QTimer(self)
        self._poll_timer.timeout.connect(self._update_telemetry)
        self._poll_timer.start(250)
        self._update_telemetry()

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(20, 20, 20, 18)
        layout.setSpacing(14)

        # Header
        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("AudioBridge")
        title_lbl.setObjectName("title")
        subtitle_lbl = QLabel("Low-Latency Wi-Fi Audio Receiver")
        subtitle_lbl.setObjectName("subtitle")
        title_col.addWidget(title_lbl)
        title_col.addWidget(subtitle_lbl)

        self._header_pill = QLabel("● 0 clients")
        self._header_pill.setObjectName("pillIdle")
        self._header_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)

        header.addLayout(title_col)
        header.addStretch(1)
        header.addWidget(self._header_pill, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)

        # QR Card
        qr_card = QFrame()
        qr_card.setObjectName("card")
        qr_layout = QVBoxLayout(qr_card)
        qr_layout.setContentsMargins(16, 16, 16, 16)
        qr_layout.setSpacing(12)

        qr_top = QHBoxLayout()
        qr_heading = QLabel("QR Auto-Connect")
        qr_heading.setObjectName("sectionLabel")
        self._iface_combo = QComboBox()
        self._iface_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._iface_combo.currentIndexChanged.connect(self._on_interface_changed)
        self._refresh_ip_btn = QPushButton("Refresh")
        self._refresh_ip_btn.setObjectName("secondaryBtn")
        self._refresh_ip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_ip_btn.clicked.connect(lambda: self._refresh_network(preserve_selection=True))

        qr_top.addWidget(qr_heading)
        qr_top.addStretch(1)
        qr_top.addWidget(self._iface_combo)
        qr_top.addWidget(self._refresh_ip_btn)
        qr_layout.addLayout(qr_top)

        qr_box_wrapper = QHBoxLayout()
        qr_frame = QFrame()
        qr_frame.setObjectName("qrContainer")
        qr_frame_layout = QVBoxLayout(qr_frame)
        qr_frame_layout.setContentsMargins(6, 6, 6, 6)
        self._qr_label = QLabel()
        self._qr_label.setFixedSize(210, 210)
        self._qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        qr_frame_layout.addWidget(self._qr_label)
        qr_box_wrapper.addStretch(1)
        qr_box_wrapper.addWidget(qr_frame)
        qr_box_wrapper.addStretch(1)
        qr_layout.addLayout(qr_box_wrapper)

        url_row = QHBoxLayout()
        url_row.setSpacing(8)
        self._url_label = QLabel("http://127.0.0.1:8000")
        self._url_label.setObjectName("urlLabel")
        self._url_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._copy_btn = QPushButton("Copy")
        self._copy_btn.setObjectName("secondaryBtn")
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.clicked.connect(self._copy_url)
        url_row.addWidget(self._url_label, 1)
        url_row.addWidget(self._copy_btn)
        qr_layout.addLayout(url_row)

        layout.addWidget(qr_card)

        # Telemetry Row
        stats_row = QHBoxLayout()
        stats_row.setSpacing(12)

        self._client_stat_value = self._create_stat_card(stats_row, "Connection", "0 clients")
        self._bitrate_stat_value = self._create_stat_card(stats_row, "Live Bitrate", "0 kbps")
        layout.addLayout(stats_row)

        # Audio Routing Card
        audio_card = QFrame()
        audio_card.setObjectName("card")
        audio_layout = QVBoxLayout(audio_card)
        audio_layout.setContentsMargins(16, 14, 16, 16)
        audio_layout.setSpacing(10)

        audio_header = QHBoxLayout()
        audio_title = QLabel("Audio Routing")
        audio_title.setObjectName("sectionLabel")
        self._sink_label = QLabel(
            "Source: WASAPI Loopback (48kHz / 10ms)"
            if IS_WINDOWS
            else "Sink: AudioBridge (48kHz / 10ms)"
        )
        self._sink_label.setObjectName("subtitle")
        audio_header.addWidget(audio_title)
        audio_header.addStretch(1)
        audio_header.addWidget(self._sink_label)
        audio_layout.addLayout(audio_header)

        self._route_btn = QPushButton("Route All PC Audio to Phone")
        self._route_btn.setObjectName("routeBtn")
        self._route_btn.setCheckable(True)
        self._route_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._route_btn.toggled.connect(self._on_route_toggled)
        audio_layout.addWidget(self._route_btn)

        self._audio_hint_label = QLabel(
            "Captures your default Windows output. Mute PC speakers if you only want audio on your phone."
            if IS_WINDOWS
            else "Or select 'AudioBridge' per-app in your volume mixer."
        )
        self._audio_hint_label.setObjectName("subtitle")
        self._audio_hint_label.setWordWrap(True)
        audio_layout.addWidget(self._audio_hint_label)

        layout.addWidget(audio_card)

        # Footer
        self._footer_label = QLabel("1. Enable Android Wi-Fi Hotspot  •  2. Connect PC  •  3. Scan QR")
        self._footer_label.setObjectName("subtitle")
        self._footer_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = QFont()
        font.setPointSize(9)
        self._footer_label.setFont(font)
        layout.addWidget(self._footer_label)

        self.setCentralWidget(root)

    def _create_stat_card(self, parent_layout: QHBoxLayout, label_text: str, initial: str) -> QLabel:
        card = QFrame()
        card.setObjectName("card")
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(14, 12, 14, 12)
        vbox.setSpacing(4)

        lbl = QLabel(label_text)
        lbl.setObjectName("sectionLabel")
        val = QLabel(initial)
        val.setObjectName("statValue")

        vbox.addWidget(lbl)
        vbox.addWidget(val)
        parent_layout.addWidget(card, 1)
        return val

    def _refresh_network(self, preserve_selection: bool = True) -> None:
        previous_ip = None
        if preserve_selection and self._iface_combo.currentData():
            previous_ip = str(self._iface_combo.currentData())

        self._interfaces = list_local_interfaces()
        self._iface_combo.blockSignals(True)
        self._iface_combo.clear()
        selected_idx = 0
        for idx, iface in enumerate(self._interfaces):
            tag = "Wi-Fi" if iface.is_wifi else iface.name
            self._iface_combo.addItem(f"{tag} · {iface.ip}", iface.ip)
            if previous_ip and iface.ip == previous_ip:
                selected_idx = idx
        self._iface_combo.setCurrentIndex(selected_idx)
        self._iface_combo.blockSignals(False)
        self._apply_selected_ip()

    def _on_interface_changed(self, _index: int) -> None:
        self._apply_selected_ip()

    def _apply_selected_ip(self) -> None:
        ip = self._iface_combo.currentData() or "127.0.0.1"
        url = build_url(str(ip), self._port)
        if url == self._current_url:
            return
        self._current_url = url
        self._url_label.setText(url)
        png_bytes = generate_qr_png(url)
        pixmap = QPixmap()
        pixmap.loadFromData(png_bytes, "PNG")
        scaled = pixmap.scaled(
            self._qr_label.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        self._qr_label.setPixmap(scaled)

    def _copy_url(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._current_url)
            self._copy_btn.setText("Copied")
            self._copy_reset_timer.start(1500)

    def _reset_copy_button(self) -> None:
        self._copy_btn.setText("Copy")

    def _on_route_toggled(self, checked: bool) -> None:
        status = self._audio.set_route_all(checked)
        self._route_btn.blockSignals(True)
        self._route_btn.setChecked(status.routing_enabled)
        self._route_btn.blockSignals(False)

        if status.routing_enabled:
            self._route_btn.setText("Routing All PC Audio → Phone (Active)")
            self._audio_hint_label.setText(
                "WASAPI loopback active. Mute local PC speakers if you only want audio on your phone."
                if IS_WINDOWS
                else f"Active PC streams routed ({status.routed_streams} moved). Click again to restore PC speakers."
            )
        else:
            self._route_btn.setText("Route All PC Audio to Phone")
            self._audio_hint_label.setText(
                "Captures your default Windows output. Mute PC speakers if you only want audio on your phone."
                if IS_WINDOWS
                else "Or select 'AudioBridge' per-app in your volume mixer."
            )

    def _update_telemetry(self) -> None:
        stats = self._broadcaster.get_stats()
        audio_status = self._audio.get_status()

        if stats.client_count == 0:
            self._client_stat_value.setText("0 clients")
            self._client_stat_value.setStyleSheet("color: #9ca3af;")
            self._header_pill.setText("● 0 clients")
            if self._header_pill.objectName() != "pillIdle":
                self._header_pill.setObjectName("pillIdle")
                self._header_pill.style().unpolish(self._header_pill)
                self._header_pill.style().polish(self._header_pill)
        elif stats.client_count == 1:
            self._client_stat_value.setText("Phone Connected")
            self._client_stat_value.setStyleSheet("color: #10b981;")
            self._header_pill.setText("● Phone Connected")
            if self._header_pill.objectName() != "pillConnected":
                self._header_pill.setObjectName("pillConnected")
                self._header_pill.style().unpolish(self._header_pill)
                self._header_pill.style().polish(self._header_pill)
        else:
            self._client_stat_value.setText(f"{stats.client_count} Phones")
            self._client_stat_value.setStyleSheet("color: #10b981;")
            self._header_pill.setText(f"● {stats.client_count} clients")
            if self._header_pill.objectName() != "pillConnected":
                self._header_pill.setObjectName("pillConnected")
                self._header_pill.style().unpolish(self._header_pill)
                self._header_pill.style().polish(self._header_pill)

        if stats.bitrate_kbps >= 1.0:
            self._bitrate_stat_value.setText(f"{stats.bitrate_kbps:.0f} kbps")
            self._bitrate_stat_value.setStyleSheet("color: #22d3ee;")
        else:
            self._bitrate_stat_value.setText("0 kbps")
            self._bitrate_stat_value.setStyleSheet("color: #9ca3af;")

        if audio_status.last_error:
            self._sink_label.setText(f"Audio error: {audio_status.last_error}")
            self._sink_label.setStyleSheet("color: #f87171;")
        elif audio_status.sink_ready:
            if IS_WINDOWS:
                state_str = "capturing" if audio_status.capturing else "ready"
                self._sink_label.setText(f"Source: WASAPI ({state_str})")
            else:
                state_str = "capturing" if audio_status.capturing else audio_status.backend
                self._sink_label.setText(f"Sink: AudioBridge ({state_str})")
            self._sink_label.setStyleSheet("color: #8b949e;")
        else:
            self._sink_label.setText("Audio: unavailable")
            self._sink_label.setStyleSheet("color: #fbbf24;")

        # Auto-refresh IP if we started before Wi-Fi connected.
        if self._current_url.startswith("http://127.0.0.1"):
            self._refresh_network(preserve_selection=False)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._poll_timer.stop()
        if self._on_close_callback is not None:
            self._on_close_callback()
        event.accept()

