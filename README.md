# PC-to-Phone Audio Speaker

Stream real-time desktop audio from Linux (Arch Linux / PipeWire / PulseAudio) to an Android phone over its Wi-Fi Hotspot.

## Repository Structure

```text
.
├── option1-web/       # Zero-APK Web/PWA Receiver (FastAPI + WebSockets + AudioWorklet + PyQt6)
├── option2-native/    # Native UDP + Android Kotlin APK Receiver (planned)
└── .gitignore
```

---

## Option 1: Web / PWA Receiver (`option1-web/`)

### Quick Start (Native on Arch Linux)

Requires `pactl` and `parec` (or `pw-cat`) installed on the host (`sudo pacman -S libpulse pipewire-pulse`):

```bash
./option1-web/run.sh
```

### Quick Start (Docker)

Runs the PyQt6 desktop app and FastAPI server inside a container with host networking, PipeWire/PulseAudio socket forwarding, and Wayland/X11 display passthrough:

```bash
./option1-web/docker-run.sh
```

Press `Ctrl+C` to stop the container cleanly and unload the `PhoneSpeaker` virtual audio sink.

### Phone Connection
1. Enable Wi-Fi Hotspot on your Android phone and connect your Linux laptop to it.
2. Scan the QR code shown in the desktop window (or open `http://<LAPTOP_IP>:8000`).
3. Tap **Start Listening** on your phone and toggle **Route All PC Audio to Phone** on your PC.

---

## Initialize & Push to GitHub

```bash
git init
git add .
git commit -m "Initial monorepo: Option 1 web receiver + Docker setup"
git branch -M main
git remote add origin git@github.com:<YOUR_USERNAME>/<YOUR_REPO>.git
git push -u origin main
```
