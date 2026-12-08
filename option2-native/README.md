# Option 2: Native UDP + Android Kotlin Receiver

Ultra-low-latency audio streaming over raw UDP (`5005`) with a TCP control channel (`5006`) and a native Android foreground service (`AudioTrack` low-latency mode + jitter buffer).

## Components
- `desktop-app/` — Linux PipeWire/PulseAudio virtual sink + PyQt6 sender (`./run.sh`).
- `android-app/` — Kotlin + Jetpack Compose receiver APK (`minSdk 26`, `targetSdk 35`), built automatically via GitHub Actions (`.github/workflows/build-apk.yml`).
