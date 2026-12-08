package com.phonespeaker.nativeapp

import java.util.TreeMap
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong

/**
 * Sequence-ordered jitter buffer for 10 ms (1920-byte) 48 kHz 16-bit stereo PCM packets.
 * Drops stale/late sequence numbers and trims excess queued frames to prevent latency drift.
 */
class AudioJitterBuffer(initialTargetMs: Int = 30) {

    companion object {
        const val CHUNK_MS = 10
        const val CHUNK_BYTES = 1920 // 48000 * 2ch * 2bytes * 0.010s
        private const val MAX_BUFFER_SLOTS = 24
    }

    private val lock = Any()
    private val slots = TreeMap<Long, ByteArray>()
    private var nextPlaySeq: Long = -1L
    private var priming = true

    private val targetSlots = AtomicInteger((initialTargetMs / CHUNK_MS).coerceIn(1, 8))
    private val droppedCount = AtomicLong(0L)

    fun setTargetBufferMs(ms: Int) {
        val clamped = (ms.coerceIn(10, 80) + CHUNK_MS / 2) / CHUNK_MS
        targetSlots.set(clamped.coerceIn(1, 8))
    }

    fun getTargetBufferMs(): Int = targetSlots.get() * CHUNK_MS

    fun getDroppedPackets(): Long = droppedCount.get()

    fun reset() {
        synchronized(lock) {
            slots.clear()
            nextPlaySeq = -1L
            priming = true
        }
    }

    fun resetStats() {
        droppedCount.set(0L)
        reset()
    }

    /** Signed 32-bit unsigned-sequence difference (a - b) handling uint32 wrap-around. */
    private fun seqDiff(a: Long, b: Long): Long {
        val diff = (a - b) and 0xFFFFFFFFL
        return if (diff >= 0x80000000L) diff - 0x100000000L else diff
    }

    fun pushPacket(seq: Long, pcmData: ByteArray) {
        if (pcmData.size != CHUNK_BYTES) return
        synchronized(lock) {
            if (nextPlaySeq == -1L) {
                nextPlaySeq = seq
                priming = true
            }

            val diff = seqDiff(seq, nextPlaySeq)
            if (diff < 0L) {
                // Arrived too late (already played or skipped)
                droppedCount.incrementAndGet()
                return
            }

            if (diff > MAX_BUFFER_SLOTS) {
                // Sender jumped or restarted; resync playhead
                slots.clear()
                nextPlaySeq = seq
                priming = true
            }

            slots[seq] = pcmData

            val target = targetSlots.get()
            val maxAhead = target + 2
            while (slots.size > maxAhead) {
                val oldestKey = slots.firstKey()
                slots.remove(oldestKey)
                if (seqDiff(oldestKey, nextPlaySeq) >= 0L) {
                    nextPlaySeq = (oldestKey + 1L) and 0xFFFFFFFFL
                }
                droppedCount.incrementAndGet()
            }
        }
    }

    /**
     * Pop the next 10 ms frame into [outFrame].
     * Returns true if real audio was written, false if silence was written (priming/underrun).
     */
    fun popFrame(outFrame: ByteArray): Boolean {
        synchronized(lock) {
            if (nextPlaySeq == -1L || slots.isEmpty()) {
                outFrame.fill(0)
                priming = true
                return false
            }

            val target = targetSlots.get()
            if (priming) {
                if (slots.size < target) {
                    outFrame.fill(0)
                    return false
                }
                priming = false
            }

            val exact = slots.remove(nextPlaySeq)
            if (exact != null) {
                System.arraycopy(exact, 0, outFrame, 0, CHUNK_BYTES)
                nextPlaySeq = (nextPlaySeq + 1L) and 0xFFFFFFFFL
                return true
            }

            // Missing packet at nextPlaySeq: if newer frames are already queued, advance past gap.
            val firstQueued = slots.firstKey()
            val gap = seqDiff(firstQueued, nextPlaySeq)
            if (gap > 0L) {
                droppedCount.incrementAndGet()
                nextPlaySeq = (nextPlaySeq + 1L) and 0xFFFFFFFFL
            } else {
                priming = true
            }
            outFrame.fill(0)
            return false
        }
    }
}
