/**
 * AudioWorkletProcessor converting incoming Int16 LE stereo PCM frames
 * into Float32 stereo output with bounded-latency ring buffer auto-trimming.
 */
class PcmRingProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.sourceSampleRate = opts.sourceSampleRate || 48000;
    this.targetBufferMs = opts.targetBufferMs || 40;

    // 1 second stereo ring buffer
    this.capacity = this.sourceSampleRate;
    this.leftRing = new Float32Array(this.capacity);
    this.rightRing = new Float32Array(this.capacity);
    this.readPos = 0;
    this.writePos = 0;
    this.available = 0;

    // Fractional phase for resampling when device sampleRate != 48000
    this.resamplePhase = 0;
    this.underruns = 0;
    this.trimmedSamples = 0;
    this.fadeSamples = 0;
    this.statsCounter = 0;
    this.wasPlaying = false;

    const probe = new Uint16Array([1]);
    this.isLittleEndian = new Uint8Array(probe.buffer)[0] === 1;

    this.port.onmessage = (event) => {
      const msg = event.data;
      if (!msg || typeof msg !== "object") return;

      if (msg.type === "pcm" && msg.buffer) {
        this._pushPcm(msg.buffer);
      } else if (msg.type === "setTargetBuffer") {
        const ms = Number(msg.ms);
        if (Number.isFinite(ms)) {
          this.targetBufferMs = Math.max(20, Math.min(120, ms));
          this._trimIfNeeded();
        }
      } else if (msg.type === "reset") {
        this.readPos = 0;
        this.writePos = 0;
        this.available = 0;
        this.resamplePhase = 0;
        this.wasPlaying = false;
      }
    };
  }

  _pushPcm(arrayBuffer) {
    const frameCount = Math.floor(arrayBuffer.byteLength / 4);
    if (frameCount <= 0) return;

    const invScale = 1.0 / 32768.0;
    if (this.isLittleEndian) {
      const samples = new Int16Array(arrayBuffer, 0, frameCount * 2);
      for (let i = 0; i < frameCount; i++) {
        const base = i * 2;
        this.leftRing[this.writePos] = samples[base] * invScale;
        this.rightRing[this.writePos] = samples[base + 1] * invScale;
        this.writePos = (this.writePos + 1) % this.capacity;
      }
    } else {
      const view = new DataView(arrayBuffer);
      for (let i = 0; i < frameCount; i++) {
        const offset = i * 4;
        this.leftRing[this.writePos] = view.getInt16(offset, true) * invScale;
        this.rightRing[this.writePos] = view.getInt16(offset + 2, true) * invScale;
        this.writePos = (this.writePos + 1) % this.capacity;
      }
    }

    this.available += frameCount;
    if (this.available > this.capacity) {
      const overflow = this.available - this.capacity;
      this.readPos = (this.readPos + overflow) % this.capacity;
      this.available = this.capacity;
      this.trimmedSamples += overflow;
    }

    this._trimIfNeeded();
  }

  _trimIfNeeded() {
    const targetFrames = Math.round((this.targetBufferMs / 1000) * this.sourceSampleRate);
    const jitterMargin = Math.round(0.015 * this.sourceSampleRate); // +15 ms headroom
    const maxFrames = targetFrames + jitterMargin;

    if (this.available > maxFrames) {
      const drop = this.available - targetFrames;
      this.readPos = (this.readPos + drop) % this.capacity;
      this.available -= drop;
      this.trimmedSamples += drop;
      this.fadeSamples = 32;
    }
  }

  process(_inputs, outputs) {
    const output = outputs[0];
    if (!output || output.length === 0) return true;

    const outLeft = output[0];
    const outRight = output.length > 1 ? output[1] : null;
    const framesNeeded = outLeft.length;

    if (sampleRate === this.sourceSampleRate) {
      for (let i = 0; i < framesNeeded; i++) {
        if (this.available > 0) {
          let l = this.leftRing[this.readPos];
          let r = this.rightRing[this.readPos];
          this.readPos = (this.readPos + 1) % this.capacity;
          this.available--;
          this.wasPlaying = true;

          if (this.fadeSamples > 0) {
            const gain = (33 - this.fadeSamples) / 33;
            l *= gain;
            r *= gain;
            this.fadeSamples--;
          }

          outLeft[i] = l;
          if (outRight) outRight[i] = r;
        } else {
          if (this.wasPlaying) {
            this.underruns++;
            this.wasPlaying = false;
          }
          outLeft[i] = 0.0;
          if (outRight) outRight[i] = 0.0;
        }
      }
    } else {
      const step = this.sourceSampleRate / sampleRate;
      for (let i = 0; i < framesNeeded; i++) {
        if (this.available >= 2) {
          const idx0 = this.readPos;
          const idx1 = (this.readPos + 1) % this.capacity;
          const frac = this.resamplePhase;
          outLeft[i] = this.leftRing[idx0] * (1 - frac) + this.leftRing[idx1] * frac;
          if (outRight) {
            outRight[i] = this.rightRing[idx0] * (1 - frac) + this.rightRing[idx1] * frac;
          }
          this.wasPlaying = true;
          this.resamplePhase += step;
          const advance = Math.floor(this.resamplePhase);
          if (advance > 0) {
            const consumed = Math.min(advance, this.available);
            this.readPos = (this.readPos + consumed) % this.capacity;
            this.available -= consumed;
            this.resamplePhase -= advance;
          }
        } else {
          if (this.wasPlaying) {
            this.underruns++;
            this.wasPlaying = false;
          }
          outLeft[i] = 0.0;
          if (outRight) outRight[i] = 0.0;
        }
      }
    }

    this.statsCounter++;
    if (this.statsCounter >= 18) {
      this.statsCounter = 0;
      const bufferedMs = (this.available / this.sourceSampleRate) * 1000;
      this.port.postMessage({
        type: "stats",
        bufferedMs,
        underruns: this.underruns,
        trimmedSamples: this.trimmedSamples,
      });
    }

    return true;
  }
}

registerProcessor("pcm-ring-processor", PcmRingProcessor);

