(() => {
  const SOURCE_SAMPLE_RATE = 48000;

  const statusDot = document.getElementById("statusDot");
  const engineLabel = document.getElementById("engineLabel");
  const connBadge = document.getElementById("connBadge");
  const toggleBtn = document.getElementById("toggleBtn");
  const toggleLabel = document.getElementById("toggleLabel");
  const toggleSub = document.getElementById("toggleSub");
  const bufferFillVal = document.getElementById("bufferFillVal");
  const rttVal = document.getElementById("rttVal");
  const kbpsVal = document.getElementById("kbpsVal");
  const bufferMeter = document.getElementById("bufferMeter");
  const bufferSlider = document.getElementById("bufferSlider");
  const bufferTargetVal = document.getElementById("bufferTargetVal");
  const volumeSlider = document.getElementById("volumeSlider");
  const volumeVal = document.getElementById("volumeVal");
  const wakeLockToggle = document.getElementById("wakeLockToggle");
  const wakeLockSub = document.getElementById("wakeLockSub");
  const secureNotice = document.getElementById("secureNotice");

  let isListening = false;
  let ws = null;
  let audioCtx = null;
  let gainNode = null;
  let workletNode = null;
  let fallbackProcessor = null;
  let fallbackRing = null;
  let wakeLock = null;
  let keepAliveAudio = null;
  let pingTimer = null;
  let reconnectTimer = null;
  let reconnectDelayMs = 500;
  let bytesInWindow = 0;
  let lastRateSampleTime = performance.now();

  function createFallbackRing(targetMs) {
    const capacity = SOURCE_SAMPLE_RATE;
    return {
      capacity,
      left: new Float32Array(capacity),
      right: new Float32Array(capacity),
      readPos: 0,
      writePos: 0,
      available: 0,
      targetMs,
      phase: 0,
      push(arrayBuffer) {
        const frameCount = Math.floor(arrayBuffer.byteLength / 4);
        if (frameCount <= 0) return;
        const view = new DataView(arrayBuffer);
        const inv = 1.0 / 32768.0;
        for (let i = 0; i < frameCount; i++) {
          const off = i * 4;
          this.left[this.writePos] = view.getInt16(off, true) * inv;
          this.right[this.writePos] = view.getInt16(off + 2, true) * inv;
          this.writePos = (this.writePos + 1) % this.capacity;
        }
        this.available += frameCount;
        if (this.available > this.capacity) {
          const overflow = this.available - this.capacity;
          this.readPos = (this.readPos + overflow) % this.capacity;
          this.available = this.capacity;
        }
        this.trim();
      },
      trim() {
        const targetFrames = Math.round((this.targetMs / 1000) * SOURCE_SAMPLE_RATE);
        const maxFrames = targetFrames + Math.round(0.015 * SOURCE_SAMPLE_RATE);
        if (this.available > maxFrames) {
          const drop = this.available - targetFrames;
          this.readPos = (this.readPos + drop) % this.capacity;
          this.available -= drop;
        }
      },
    };
  }

  function createSilentWavDataUri() {
    // 1-second 8 kHz mono 8-bit silent WAV (8044 bytes) to keep Android media session active.
    const sampleCount = 8000;
    const buffer = new ArrayBuffer(44 + sampleCount);
    const view = new DataView(buffer);
    const writeAscii = (offset, str) => {
      for (let i = 0; i < str.length; i++) {
        view.setUint8(offset + i, str.charCodeAt(i));
      }
    };
    writeAscii(0, "RIFF");
    view.setUint32(4, 36 + sampleCount, true);
    writeAscii(8, "WAVE");
    writeAscii(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, 8000, true);
    view.setUint32(28, 8000, true);
    view.setUint16(32, 1, true);
    view.setUint16(34, 8, true);
    writeAscii(36, "data");
    view.setUint32(40, sampleCount, true);
    new Uint8Array(buffer, 44).fill(128);
    const blob = new Blob([buffer], { type: "audio/wav" });
    return URL.createObjectURL(blob);
  }

  function startKeepAliveMedia() {
    if (!keepAliveAudio) {
      keepAliveAudio = new Audio(createSilentWavDataUri());
      keepAliveAudio.loop = true;
      keepAliveAudio.volume = 0.001;
    }
    keepAliveAudio.play().catch(() => {});

    if ("mediaSession" in navigator) {
      try {
        navigator.mediaSession.metadata = new MediaMetadata({
          title: "PC Audio Stream",
          artist: "PhoneSpeaker",
          album: location.hostname,
        });
        navigator.mediaSession.playbackState = "playing";
        navigator.mediaSession.setActionHandler("play", () => {
          if (!isListening) startListening();
        });
        navigator.mediaSession.setActionHandler("pause", () => {
          if (isListening) stopListening();
        });
        navigator.mediaSession.setActionHandler("stop", () => {
          if (isListening) stopListening();
        });
      } catch (_) {
        // Ignore unsupported MediaSession actions
      }
    }
  }

  function stopKeepAliveMedia() {
    if (keepAliveAudio) {
      keepAliveAudio.pause();
    }
    if ("mediaSession" in navigator) {
      try {
        navigator.mediaSession.playbackState = "none";
      } catch (_) {}
    }
  }

  function syncWakeLock() {
    if (!isListening || !wakeLockToggle.checked) {
      if (wakeLock) {
        const currentLock = wakeLock;
        wakeLock = null;
        currentLock.release().catch(() => {});
      }
      wakeLockSub.textContent = wakeLockToggle.checked
        ? "Activates while listening"
        : "Screen sleep allowed";
      return Promise.resolve();
    }

    if (!("wakeLock" in navigator)) {
      wakeLockSub.textContent = "Unavailable on plain HTTP in this browser";
      return Promise.resolve();
    }

    return navigator.wakeLock
      .request("screen")
      .then((lock) => {
        wakeLock = lock;
        wakeLockSub.textContent = "Screen wake lock active";
        wakeLock.addEventListener("release", () => {
          wakeLock = null;
        });
      })
      .catch(() => {
        wakeLockSub.textContent = "Wake lock blocked (requires HTTPS or focus)";
      });
  }

  function setStatus(state, badgeText) {
    statusDot.className = "brand-dot" + (state ? " " + state : "");
    connBadge.className = "badge" + (state ? " " + state : "");
    connBadge.textContent = badgeText;
  }

  function updateBufferUi(bufferedMs) {
    const targetMs = Number(bufferSlider.value);
    bufferFillVal.textContent = `${Math.round(bufferedMs)} ms`;
    const pct = Math.max(0, Math.min(100, (bufferedMs / Math.max(targetMs * 1.5, 40)) * 100));
    bufferMeter.style.width = `${pct.toFixed(1)}%`;
  }

  function initAudioPipeline() {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!audioCtx) {
      audioCtx = new AudioCtx({
        sampleRate: SOURCE_SAMPLE_RATE,
        latencyHint: "interactive",
      });
    }

    const resumePromise = audioCtx.state === "suspended"
      ? audioCtx.resume()
      : Promise.resolve();

    return resumePromise.then(() => {
      if (!gainNode) {
        gainNode = audioCtx.createGain();
        gainNode.gain.value = Number(volumeSlider.value) / 100;
        gainNode.connect(audioCtx.destination);
      }

      const targetMs = Number(bufferSlider.value);

      if (audioCtx.audioWorklet && !workletNode) {
        return audioCtx.audioWorklet.addModule("/static/audio-processor.js").then(() => {
          workletNode = new AudioWorkletNode(audioCtx, "pcm-ring-processor", {
            numberOfInputs: 0,
            numberOfOutputs: 1,
            outputChannelCount: [2],
            processorOptions: {
              targetBufferMs: targetMs,
              sourceSampleRate: SOURCE_SAMPLE_RATE,
            },
          });
          workletNode.port.onmessage = (event) => {
            const msg = event.data;
            if (msg && msg.type === "stats") {
              updateBufferUi(msg.bufferedMs);
            }
          };
          workletNode.connect(gainNode);
          engineLabel.textContent = `AudioWorklet · ${audioCtx.sampleRate} Hz`;
        });
      }

      if (!audioCtx.audioWorklet && !fallbackProcessor) {
        secureNotice.classList.remove("hidden");
        fallbackRing = createFallbackRing(targetMs);
        fallbackProcessor = audioCtx.createScriptProcessor(512, 0, 2);
        const step = SOURCE_SAMPLE_RATE / audioCtx.sampleRate;
        fallbackProcessor.onaudioprocess = (ev) => {
          const outL = ev.outputBuffer.getChannelData(0);
          const outR = ev.outputBuffer.getChannelData(1);
          for (let i = 0; i < outL.length; i++) {
            if (fallbackRing.available >= 2) {
              const i0 = fallbackRing.readPos;
              const i1 = (fallbackRing.readPos + 1) % fallbackRing.capacity;
              const f = fallbackRing.phase;
              outL[i] = fallbackRing.left[i0] * (1 - f) + fallbackRing.left[i1] * f;
              outR[i] = fallbackRing.right[i0] * (1 - f) + fallbackRing.right[i1] * f;
              fallbackRing.phase += step;
              const adv = Math.floor(fallbackRing.phase);
              if (adv > 0) {
                const consumed = Math.min(adv, fallbackRing.available);
                fallbackRing.readPos = (fallbackRing.readPos + consumed) % fallbackRing.capacity;
                fallbackRing.available -= consumed;
                fallbackRing.phase -= adv;
              }
            } else {
              outL[i] = 0;
              outR[i] = 0;
            }
          }
          updateBufferUi((fallbackRing.available / SOURCE_SAMPLE_RATE) * 1000);
        };
        fallbackProcessor.connect(gainNode);
        engineLabel.textContent = `Fallback Ring · ${audioCtx.sampleRate} Hz`;
      }

      return Promise.resolve();
    });
  }

  function resetAudioBuffer() {
    if (workletNode) {
      workletNode.port.postMessage({ type: "reset" });
    }
    if (fallbackRing) {
      fallbackRing.readPos = 0;
      fallbackRing.writePos = 0;
      fallbackRing.available = 0;
      fallbackRing.phase = 0;
    }
  }

  function connectWebSocket() {
    if (!isListening) return;
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
      return;
    }

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/ws/audio`;
    setStatus("connecting", "Connecting...");

    ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";

    ws.onopen = () => {
      reconnectDelayMs = 500;
      bytesInWindow = 0;
      lastRateSampleTime = performance.now();
      setStatus("live", "Connected");
      toggleSub.textContent = "Streaming live PC audio";

      pingTimer = window.setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "ping", t: performance.now() }));
        }
        const now = performance.now();
        const elapsedSec = (now - lastRateSampleTime) / 1000;
        if (elapsedSec > 0.25) {
          const kbps = (bytesInWindow * 8) / (elapsedSec * 1000);
          kbpsVal.textContent = `${Math.round(kbps)} kbps`;
          bytesInWindow = 0;
          lastRateSampleTime = now;
        }
      }, 1000);
    };

    ws.onmessage = (event) => {
      if (typeof event.data === "string") {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === "pong" && typeof msg.t === "number") {
            const rtt = Math.max(0, performance.now() - msg.t);
            rttVal.textContent = `${Math.round(rtt)} ms`;
          }
        } catch (_) {}
        return;
      }

      if (event.data instanceof ArrayBuffer) {
        bytesInWindow += event.data.byteLength;
        if (workletNode) {
          // Zero-copy ArrayBuffer transfer to the AudioWorklet thread.
          workletNode.port.postMessage({ type: "pcm", buffer: event.data }, [event.data]);
        } else if (fallbackRing) {
          fallbackRing.push(event.data);
        }
      }
    };

    ws.onclose = () => {
      if (pingTimer) {
        clearInterval(pingTimer);
        pingTimer = null;
      }
      ws = null;
      kbpsVal.textContent = "0 kbps";
      rttVal.textContent = "-- ms";
      if (isListening) {
        setStatus("connecting", "Reconnecting...");
        toggleSub.textContent = "Waiting for server...";
        reconnectTimer = window.setTimeout(connectWebSocket, reconnectDelayMs);
        reconnectDelayMs = Math.min(3000, Math.round(reconnectDelayMs * 1.5));
      } else {
        setStatus("", "Disconnected");
      }
    };

    ws.onerror = () => {
      if (ws) ws.close();
    };
  }

  function startListening() {
    isListening = true;
    toggleBtn.classList.add("active");
    toggleBtn.setAttribute("aria-pressed", "true");
    toggleLabel.textContent = "Stop Listening";
    toggleSub.textContent = "Initializing audio...";

    initAudioPipeline()
      .then(() => {
        if (!isListening) return;
        resetAudioBuffer();
        startKeepAliveMedia();
        return syncWakeLock().then(() => {
          if (isListening) connectWebSocket();
        });
      })
      .catch((err) => {
        isListening = false;
        toggleBtn.classList.remove("active");
        toggleBtn.setAttribute("aria-pressed", "false");
        toggleLabel.textContent = "Start Listening";
        toggleSub.textContent = `Audio error: ${(err && err.message) || err}`;
        setStatus("", "Error");
      });
  }

  function stopListening() {
    isListening = false;
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (pingTimer) {
      clearInterval(pingTimer);
      pingTimer = null;
    }
    if (ws) {
      ws.close();
      ws = null;
    }
    resetAudioBuffer();
    stopKeepAliveMedia();
    syncWakeLock();

    toggleBtn.classList.remove("active");
    toggleBtn.setAttribute("aria-pressed", "false");
    toggleLabel.textContent = "Start Listening";
    toggleSub.textContent = "Tap to unlock mobile audio";
    setStatus("", "Disconnected");
    bufferFillVal.textContent = "-- ms";
    rttVal.textContent = "-- ms";
    kbpsVal.textContent = "0 kbps";
    bufferMeter.style.width = "0%";
  }

  toggleBtn.addEventListener("click", () => {
    if (isListening) {
      stopListening();
    } else {
      startListening();
    }
  });

  bufferSlider.addEventListener("input", () => {
    const ms = Number(bufferSlider.value);
    bufferTargetVal.textContent = `${ms} ms`;
    if (workletNode) {
      workletNode.port.postMessage({ type: "setTargetBuffer", ms });
    }
    if (fallbackRing) {
      fallbackRing.targetMs = ms;
      fallbackRing.trim();
    }
  });

  volumeSlider.addEventListener("input", () => {
    const pct = Number(volumeSlider.value);
    volumeVal.textContent = `${pct}%`;
    if (gainNode && audioCtx) {
      gainNode.gain.setTargetAtTime(pct / 100, audioCtx.currentTime, 0.015);
    }
  });

  wakeLockToggle.addEventListener("change", () => {
    syncWakeLock();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && isListening) {
      if (audioCtx && audioCtx.state === "suspended") {
        audioCtx.resume().catch(() => {});
      }
      syncWakeLock();
    }
  });

  if (!window.isSecureContext) {
    secureNotice.classList.remove("hidden");
  }
})();
