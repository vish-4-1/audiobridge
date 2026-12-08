# AudioBridge — Low-Latency Linux PC to Android Phone Audio Streamer

[![Build Android APK](https://github.com/vish-4-1/audiobridge/actions/workflows/build-apk.yml/badge.svg)](https://github.com/vish-4-1/audiobridge/actions/workflows/build-apk.yml)
![Platform](https://img.shields.io/badge/Platform-Linux%20(PipeWire%2FPulseAudio)%20%7C%20Windows%20%7C%20Android-blue)
![License](https://img.shields.io/badge/License-MIT-green)

**AudioBridge** is a free, open-source **AudioRelay alternative** that turns your Android phone into a low-latency wireless speaker for your Linux or Windows PC—built specifically to work over a **mobile Wi-Fi hotspot** with zero router required.

### Choose Your Mode
| Feature | Option 1: Web / PWA (`option1-web/`) | Option 2: Native APK (`option2-native/`) |
| :--- | :--- | :--- |
| **Setup on Phone** | Zero install (scan QR code in Chrome) | Native Android app (`.apk`) |
| **Transport** | WebSockets + Web Audio API (`AudioWorklet`) | Raw PCM over UDP (`5005`) + TCP control (`5006`) |
| **Screen-Off Playback** | Wake Lock + Media Session | Native `MEDIA_PLAYBACK` Foreground Service |
| **Desktop Deployment** | Native Python (`run.sh` / `run.bat`) or **Docker** | Native Python PyQt6 (`run.sh` / `run.bat`) |

## Repository Structure

```text
.
├── .github/workflows/ # GitHub Actions cloud build for Option 2 Android APK
├── docs/              # UI screenshots and documentation assets
├── option1-web/       # Zero-APK Web/PWA Receiver (FastAPI + WebSockets + AudioWorklet + PyQt6)
├── option2-native/    # Native UDP + Android Kotlin APK Receiver (PyQt6 + Jetpack Compose)
└── .gitignore
```

---

## Option 1: Web / PWA Receiver (`option1-web/`)

No Android APK required — opens directly in your phone's mobile browser via QR code.

### Quick Start (Linux — Native)

Requires `pactl` and `parec` (or `pw-cat`) installed on the host (`sudo pacman -S libpulse pipewire-pulse`):

```bash
./option1-web/run.sh
```

### Quick Start (Linux — Docker)

Runs the PyQt6 desktop app and FastAPI server inside a container with host networking, PipeWire/PulseAudio socket forwarding, and Wayland/X11 display passthrough:

```bash
./option1-web/docker-run.sh
```

Press `Ctrl+C` to stop the container cleanly and unload the `AudioBridge` virtual audio sink.

### Quick Start (Windows 10/11)

Double-click or run from Command Prompt / PowerShell:

```bat
option1-web\run.bat
```

### Phone Connection
1. Enable Wi-Fi Hotspot on your Android phone and connect your PC to it.
2. Scan the QR code shown in the desktop window (or open `http://<PC_IP>:8000`).
3. Tap **Start Listening** on your phone and toggle **Route All PC Audio to Phone** on your PC. *(On Windows, mute your local PC speakers if you only want audio on your phone.)*

### Screenshots

| Desktop App (PyQt6) | Mobile Web Receiver (Android) |
| :---: | :---: |
| <img src="docs/screenshots/desktop-ui.png" alt="Desktop PyQt6 UI" width="320" /> | <img src="docs/screenshots/mobile-ui.jpg" alt="Mobile Web Receiver UI" width="260" /> |

---

## Option 2: Native UDP + Android APK (`option2-native/`)

Ultra-low-latency streaming over raw **UDP port 5005** (with an 8-byte sequence/timestamp header) and a **TCP port 5006** control channel, backed by an Android `MEDIA_PLAYBACK` foreground service and `AudioTrack` low-latency jitter buffer.

### 1. Download / Build the Android APK (GitHub Actions)

You do **not** need Android Studio locally:

1. Push this repository to GitHub on the `main` branch.
2. GitHub Actions (`.github/workflows/build-apk.yml`) automatically runs `gradle assembleDebug` with Java 17 + Gradle 8.9.
3. Open your repository's **Actions** tab → latest **Build Option 2 Android APK** run → download the **`AudioBridge-APK`** artifact (`app-debug.apk`) and install it on your Android phone.

### 2. Run the Desktop Sender

- **Linux:**
  ```bash
  ./option2-native/desktop-app/run.sh
  ```
- **Windows 10/11:**
  ```bat
  option2-native\desktop-app\run.bat
  ```

1. Enable Wi-Fi Hotspot on your Android phone and connect your PC to it.
2. Open the **AudioBridge** Android app and tap **Start Receiver Service**.
3. On your PC, click **Connect to Phone** (auto-detects your phone's gateway IP) and toggle **Route All PC Audio to Phone**.

### Screenshots

| Desktop Sender (PyQt6) | Android Receiver App (Jetpack Compose) |
| :---: | :---: |
| <img src="docs/screenshots/option2-desktop-ui.png" alt="Option 2 Desktop PyQt6 UI" width="320" /> | <img src="docs/screenshots/option2-mobile-ui.png" alt="Option 2 Android App UI" width="260" /> |

---

## Windows Firewall Notes

When prompted by **Windows Defender Firewall**, allow **Python** on **Private networks** (or open these ports manually):
- **Option 1 (Web/PWA):** `8000/TCP` (inbound HTTP + WebSocket)
- **Option 2 (Native UDP):** `5005/UDP` (outbound audio stream) and `5006/TCP` (control channel)

---

## Initialize & Push to GitHub

```bash
git init
git add .
git commit -m "AudioBridge: Option 1 (Web/Docker) + Option 2 (Native UDP + APK) + Windows support"
git branch -M main
git remote add origin git@github.com:<YOUR_USERNAME>/<YOUR_REPO>.git
git push -u origin main
```
