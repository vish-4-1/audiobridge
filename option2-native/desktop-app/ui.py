"""Dark minimalist PyQt6 desktop window for Option 2 (Native UDP + TCP)."""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QCloseEvent, QFont
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from audio_engine import AudioEngine, IS_WINDOWS
from transport import NativeTransport, TCP_CONTROL_PORT, UDP_AUDIO_PORT, detect_gateway_ip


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
QLabel#statValue {
    font-size: 16px;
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
QLabel#pillConnecting {
    font-size: 12px;
    font-weight: 600;
    color: #fbbf24;
    background-color: #2b210d;
    border: 1px solid #634912;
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
QLineEdit {
    background-color: #0d1118;
    color: #22d3ee;
    border: 1px solid #222b3d;
    border-radius: 8px;
    padding: 8px 10px;
    font-family: "JetBrains Mono", "Fira Code", monospace;
    font-size: 13px;
    font-weight: 600;
}
QPushButton#secondaryBtn {
    background-color: #1a2130;
    color: #d1d5db;
    border: 1px solid #273145;
    border-radius: 8px;
    padding: 8px 12px;
    font-size: 12px;
    font-weight: 600;
}
QPushButton#secondaryBtn:hover {
    background-color: #232c40;
}
QPushButton#primaryBtn {
    background-color: #0e3338;
    color: #22d3ee;
    border: 1px solid #167a8a;
    border-radius: 10px;
    padding: 11px 16px;
    font-size: 14px;
    font-weight: 700;
}
QPushButton#primaryBtn:hover {
    background-color: #123e44;
}
QPushButton#primaryBtn[connected="true"] {
    background-color: #35141a;
    color: #f87171;
    border: 1px solid #7f2936;
}
QPushButton#routeBtn {
    background-color: #1a2232;
    color: #e6edf3;
    border: 1px solid #2c3850;
    border-radius: 10px;
    padding: 12px 16px;
    font-size: 14px;
    font-weight: 700;
}
QPushButton#routeBtn:checked {
    background-color: #0e3338;
    color: #22d3ee;
    border: 1px solid #167a8a;
}
QSlider::groove:horizontal {
    height: 6px;
    background: #1f283a;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #22d3ee;
    width: 16px;
    height: 16px;
    margin: -5px 0;
    border-radius: 8px;
}
"""


class MainWindow(QMainWindow):
    """Main desktop control panel for Option 2 native UDP/TCP streaming."""

    def __init__(
        self,
        audio_engine: AudioEngine,
        transport: NativeTransport,
        on_close_callback=None,
    ) -> None:
        super().__init__()
        self._audio = audio_engine
        self._transport = transport
        self._on_close_callback = on_close_callback

        self.setWindowTitle("AudioBridge Native (UDP)")
        self.setMinimumWidth(430)
        self.setMaximumWidth(500)
        self.setStyleSheet(DARK_STYLESHEET)

        self._build_ui()
        self._detect_ip()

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
        title_lbl = QLabel("AudioBridge Native")
        title_lbl.setObjectName("title")
        subtitle_lbl = QLabel(f"UDP {UDP_AUDIO_PORT} Audio  •  TCP {TCP_CONTROL_PORT} Control")
        subtitle_lbl.setObjectName("subtitle")
        title_col.addWidget(title_lbl)
        title_col.addWidget(subtitle_lbl)

        self._status_pill = QLabel("● Disconnected")
        self._status_pill.setObjectName("pillIdle")
        header.addLayout(title_col)
        header.addStretch(1)
        header.addWidget(self._status_pill, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)

        # Hotspot Target Card
        net_card = QFrame()
        net_card.setObjectName("card")
        net_layout = QVBoxLayout(net_card)
        net_layout.setContentsMargins(16, 14, 16, 16)
        net_layout.setSpacing(10)

        net_heading = QLabel("Android Hotspot IP (Default Gateway)")
        net_heading.setObjectName("sectionLabel")
        net_layout.addWidget(net_heading)

        ip_row = QHBoxLayout()
        ip_row.setSpacing(8)
        self._ip_input = QLineEdit()
        self._ip_input.setPlaceholderText("192.168.43.1")
        self._detect_btn = QPushButton("Detect")
        self._detect_btn.setObjectName("secondaryBtn")
        self._detect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._detect_btn.clicked.connect(self._detect_ip)
        ip_row.addWidget(self._ip_input, 1)
        ip_row.addWidget(self._detect_btn)
        net_layout.addLayout(ip_row)

        self._connect_btn = QPushButton("Connect to Phone")
        self._connect_btn.setObjectName("primaryBtn")
        self._connect_btn.setProperty("connected", "false")
        self._connect_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._connect_btn.clicked.connect(self._on_connect_clicked)
        net_layout.addWidget(self._connect_btn)

        self._net_error_lbl = QLabel("Start the AudioBridge app on your phone first.")
        self._net_error_lbl.setObjectName("subtitle")
        self._net_error_lbl.setWordWrap(True)
        net_layout.addWidget(self._net_error_lbl)

        layout.addWidget(net_card)

        # Telemetry Row
        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)
        self._rtt_val = self._create_stat_card(stats_row, "RTT Latency", "-- ms")
        self._bitrate_val = self._create_stat_card(stats_row, "Bitrate", "0 kbps")
        self._loss_val = self._create_stat_card(stats_row, "Packet Loss", "0")
        layout.addLayout(stats_row)

        # Audio Routing & Gain Card
        audio_card = QFrame()
        audio_card.setObjectName("card")
        audio_layout = QVBoxLayout(audio_card)
        audio_layout.setContentsMargins(16, 14, 16, 16)
        audio_layout.setSpacing(12)

        audio_header = QHBoxLayout()
        audio_title = QLabel("Audio Routing & Gain")
        audio_title.setObjectName("sectionLabel")
        self._sink_label = QLabel(
            "Source: WASAPI Loopback" if IS_WINDOWS else "Sink: AudioBridge"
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

        gain_layout = audio_layout
        if IS_WINDOWS:
            win_hint = QLabel("Mute local PC speakers if you only want audio on your phone.")
            win_hint.setObjectName("subtitle")
            win_hint.setWordWrap(True)
            gain_layout.addWidget(win_hint)

        gain_header = QHBoxLayout()
        gain_lbl = QLabel("Output Gain")
        gain_lbl.setObjectName("subtitle")
        self._gain_val_lbl = QLabel("100%")
        self._gain_val_lbl.setStyleSheet("color: #22d3ee; font-weight: 700; font-size: 12px;")
        gain_header.addWidget(gain_lbl)
        gain_header.addStretch(1)
        gain_header.addWidget(self._gain_val_lbl)
        audio_layout.addLayout(gain_header)

        self._gain_slider = QSlider(Qt.Orientation.Horizontal)
        self._gain_slider.setRange(0, 200)
        self._gain_slider.setValue(100)
        self._gain_slider.valueChanged.connect(self._on_gain_changed)
        audio_layout.addWidget(self._gain_slider)

        layout.addWidget(audio_card)

        footer = QLabel("48 kHz • 16-bit LE Stereo • 10 ms UDP Frames")
        footer.setObjectName("subtitle")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = QFont()
        font.setPointSize(9)
        footer.setFont(font)
        layout.addWidget(footer)

        self.setCentralWidget(root)

    def _create_stat_card(self, parent_layout: QHBoxLayout, label_text: str, initial: str) -> QLabel:
        card = QFrame()
        card.setObjectName("card")
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(12, 10, 12, 10)
        vbox.setSpacing(4)
        lbl = QLabel(label_text)
        lbl.setObjectName("sectionLabel")
        val = QLabel(initial)
        val.setObjectName("statValue")
        vbox.addWidget(lbl)
        vbox.addWidget(val)
        parent_layout.addWidget(card, 1)
        return val

    def _detect_ip(self) -> None:
        gw_ip = detect_gateway_ip()
        if gw_ip:
            self._ip_input.setText(gw_ip)

    def _on_connect_clicked(self) -> None:
        stats = self._transport.get_stats()
        if stats.state in ("connecting", "connected"):
            self._transport.disconnect()
        else:
            self._transport.connect(self._ip_input.text())
        self._update_telemetry()

    def _on_route_toggled(self, checked: bool) -> None:
        status = self._audio.set_route_all(checked)
        self._route_btn.blockSignals(True)
        self._route_btn.setChecked(status.routing_enabled)
        self._route_btn.blockSignals(False)
        self._route_btn.setText(
            "Routing All PC Audio → Phone (Active)"
            if status.routing_enabled
            else "Route All PC Audio to Phone"
        )

    def _on_gain_changed(self, value: int) -> None:
        self._gain_val_lbl.setText(f"{value}%")
        self._audio.set_gain(value / 100.0)

    def _set_pill(self, obj_name: str, text: str) -> None:
        self._status_pill.setText(text)
        if self._status_pill.objectName() != obj_name:
            self._status_pill.setObjectName(obj_name)
            self._status_pill.style().unpolish(self._status_pill)
            self._status_pill.style().polish(self._status_pill)

    def _update_telemetry(self) -> None:
        stats = self._transport.get_stats()
        audio_status = self._audio.get_status()

        if stats.state == "connected":
            self._set_pill("pillConnected", "● Connected")
            self._connect_btn.setText("Disconnect")
            self._connect_btn.setProperty("connected", "true")
        elif stats.state == "connecting":
            self._set_pill("pillConnecting", "● Connecting...")
            self._connect_btn.setText("Cancel")
            self._connect_btn.setProperty("connected", "true")
        else:
            self._set_pill("pillIdle", "● Disconnected")
            self._connect_btn.setText("Connect to Phone")
            self._connect_btn.setProperty("connected", "false")
        self._connect_btn.style().unpolish(self._connect_btn)
        self._connect_btn.style().polish(self._connect_btn)

        if stats.last_error:
            self._net_error_lbl.setText(stats.last_error)
            self._net_error_lbl.setStyleSheet("color: #f87171;")
        elif stats.state == "connected":
            self._net_error_lbl.setText(f"Streaming to {stats.target_ip}:{UDP_AUDIO_PORT}")
            self._net_error_lbl.setStyleSheet("color: #10b981;")
        else:
            self._net_error_lbl.setText("Start the AudioBridge app on your phone first.")
            self._net_error_lbl.setStyleSheet("color: #8b949e;")

        self._rtt_val.setText(f"{stats.rtt_ms:.1f} ms" if stats.rtt_ms is not None else "-- ms")
        self._bitrate_val.setText(f"{stats.bitrate_kbps:.0f} kbps" if stats.bitrate_kbps >= 1 else "0 kbps")
        self._loss_val.setText(str(stats.packet_loss))

        if audio_status.last_error:
            self._sink_label.setText(f"Error: {audio_status.last_error}")
            self._sink_label.setStyleSheet("color: #f87171;")
        elif audio_status.sink_ready:
            if IS_WINDOWS:
                mode = "capturing" if audio_status.capturing else "ready"
                self._sink_label.setText(f"Source: WASAPI ({mode})")
            else:
                mode = "capturing" if audio_status.capturing else audio_status.backend
                self._sink_label.setText(f"Sink: AudioBridge ({mode})")
            self._sink_label.setStyleSheet("color: #8b949e;")
        else:
            self._sink_label.setText("Audio: unavailable")
            self._sink_label.setStyleSheet("color: #fbbf24;")

    def closeEvent(self, event: QCloseEvent) -> None:
        self._poll_timer.stop()
        if self._on_close_callback is not None:
            self._on_close_callback()
        event.accept()
