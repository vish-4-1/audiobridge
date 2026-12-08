package com.phonespeaker.nativeapp

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.PrintWriter
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.Inet4Address
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Collections
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.abs

data class ReceiverUiState(
    val isRunning: Boolean = false,
    val isPaused: Boolean = false,
    val isClientConnected: Boolean = false,
    val hotspotIp: String = "0.0.0.0",
    val jitterMs: Int = 30,
    val audioLevel: Float = 0f,
    val droppedPackets: Long = 0L,
    val packetsReceived: Long = 0L,
)

class AudioReceiverService : Service() {

    companion object {
        const val UDP_PORT = 5005
        const val TCP_PORT = 5006
        private const val SAMPLE_RATE = 48000
        private const val HEADER_BYTES = 8
        private const val CHANNEL_ID = "phonespeaker_playback"
        private const val NOTIFICATION_ID = 1001

        const val ACTION_START = "com.phonespeaker.nativeapp.START"
        const val ACTION_TOGGLE_PAUSE = "com.phonespeaker.nativeapp.TOGGLE_PAUSE"
        const val ACTION_STOP = "com.phonespeaker.nativeapp.STOP"

        private val _uiState = MutableStateFlow(ReceiverUiState(hotspotIp = detectLocalIpv4()))
        val uiState: StateFlow<ReceiverUiState> = _uiState.asStateFlow()

        private val jitterBuffer = AudioJitterBuffer(initialTargetMs = 30)

        fun setJitterBufferMs(ms: Int) {
            jitterBuffer.setTargetBufferMs(ms)
            _uiState.update { it.copy(jitterMs = jitterBuffer.getTargetBufferMs()) }
        }

        fun refreshHotspotIp() {
            _uiState.update { it.copy(hotspotIp = detectLocalIpv4()) }
        }

        fun startService(context: Context) {
            val intent = Intent(context, AudioReceiverService::class.java).apply {
                action = ACTION_START
            }
            ContextCompat.startForegroundService(context, intent)
        }

        fun togglePause(context: Context) {
            val intent = Intent(context, AudioReceiverService::class.java).apply {
                action = ACTION_TOGGLE_PAUSE
            }
            context.startService(intent)
        }

        fun stopService(context: Context) {
            val intent = Intent(context, AudioReceiverService::class.java).apply {
                action = ACTION_STOP
            }
            context.startService(intent)
        }

        fun detectLocalIpv4(): String {
            return try {
                val candidates = mutableListOf<Pair<Int, String>>()
                val ifaces = Collections.list(NetworkInterface.getNetworkInterfaces())
                for (iface in ifaces) {
                    if (!iface.isUp || iface.isLoopback) continue
                    val name = iface.name.lowercase()
                    for (addr in Collections.list(iface.inetAddresses)) {
                        if (addr is Inet4Address && !addr.isLoopbackAddress) {
                            val ip = addr.hostAddress ?: continue
                            var score = 0
                            if (name.contains("wlan") || name.contains("ap") || name.contains("softap")) {
                                score += 100
                            }
                            if (ip.startsWith("192.168.")) score += 50
                            if (ip.startsWith("192.168.43.")) score += 20
                            candidates.add(score to ip)
                        }
                    }
                }
                candidates.maxByOrNull { it.first }?.second ?: "0.0.0.0"
            } catch (_: Exception) {
                "0.0.0.0"
            }
        }
    }

    private val running = AtomicBoolean(false)
    private val paused = AtomicBoolean(false)

    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var udpSocket: DatagramSocket? = null
    private var tcpServer: ServerSocket? = null
    private var activeTcpClient: Socket? = null
    private var audioTrack: AudioTrack? = null

    private var udpThread: Thread? = null
    private var tcpThread: Thread? = null
    private var playThread: Thread? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopReceiver()
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_TOGGLE_PAUSE -> {
                val nowPaused = !paused.get()
                paused.set(nowPaused)
                if (nowPaused) {
                    audioTrack?.pause()
                    jitterBuffer.reset()
                } else {
                    audioTrack?.play()
                }
                _uiState.update { it.copy(isPaused = nowPaused, audioLevel = 0f) }
                updateNotification()
            }
            else -> {
                if (!running.get()) {
                    startReceiver()
                }
            }
        }
        return START_STICKY
    }

    private fun startReceiver() {
        running.set(true)
        paused.set(false)
        jitterBuffer.resetStats()

        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK,
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }

        acquireLocks()
        initAudioTrack()

        _uiState.update {
            it.copy(
                isRunning = true,
                isPaused = false,
                hotspotIp = detectLocalIpv4(),
                droppedPackets = 0L,
                packetsReceived = 0L,
                audioLevel = 0f,
            )
        }

        udpThread = Thread(::udpReceiveLoop, "udp-audio-rx").apply { start() }
        tcpThread = Thread(::tcpControlLoop, "tcp-control-rx").apply { start() }
        playThread = Thread(::audioPlaybackLoop, "audiotrack-tx").apply { start() }
    }

    private fun stopReceiver() {
        if (!running.getAndSet(false)) return

        try { udpSocket?.close() } catch (_: Exception) {}
        try { activeTcpClient?.close() } catch (_: Exception) {}
        try { tcpServer?.close() } catch (_: Exception) {}
        udpSocket = null
        activeTcpClient = null
        tcpServer = null

        udpThread?.join(500)
        tcpThread?.join(500)
        playThread?.join(500)

        try {
            audioTrack?.pause()
            audioTrack?.flush()
            audioTrack?.release()
        } catch (_: Exception) {}
        audioTrack = null

        releaseLocks()
        jitterBuffer.reset()

        _uiState.update {
            it.copy(
                isRunning = false,
                isPaused = false,
                isClientConnected = false,
                audioLevel = 0f,
            )
        }
        stopForeground(STOP_FOREGROUND_REMOVE)
    }

    private fun acquireLocks() {
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PhoneSpeaker::AudioWakeLock").apply {
            setReferenceCounted(false)
            acquire()
        }

        val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        val lockMode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            WifiManager.WIFI_MODE_FULL_LOW_LATENCY
        } else {
            @Suppress("DEPRECATION")
            WifiManager.WIFI_MODE_FULL_HIGH_PERF
        }
        wifiLock = wm.createWifiLock(lockMode, "PhoneSpeaker::WifiLowLatency").apply {
            setReferenceCounted(false)
            acquire()
        }
    }

    private fun releaseLocks() {
        try {
            if (wakeLock?.isHeld == true) wakeLock?.release()
        } catch (_: Exception) {}
        wakeLock = null

        try {
            if (wifiLock?.isHeld == true) wifiLock?.release()
        } catch (_: Exception) {}
        wifiLock = null
    }

    private fun initAudioTrack() {
        val minBuf = AudioTrack.getMinBufferSize(
            SAMPLE_RATE,
            AudioFormat.CHANNEL_OUT_STEREO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        val bufferSize = maxOf(minBuf, AudioJitterBuffer.CHUNK_BYTES * 4)

        val track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(SAMPLE_RATE)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO)
                    .build()
            )
            .setBufferSizeInBytes(bufferSize)
            .setTransferMode(AudioTrack.MODE_STREAM)
            .setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY)
            .build()

        track.play()
        audioTrack = track
    }

    private fun udpReceiveLoop() {
        val packetBuf = ByteArray(HEADER_BYTES + AudioJitterBuffer.CHUNK_BYTES + 64)
        val packet = DatagramPacket(packetBuf, packetBuf.size)
        var rxCount = 0L

        try {
            val sock = DatagramSocket(UDP_PORT).apply {
                receiveBufferSize = 128 * 1024
            }
            udpSocket = sock

            while (running.get()) {
                sock.receive(packet)
                if (paused.get()) continue
                if (packet.length < HEADER_BYTES + AudioJitterBuffer.CHUNK_BYTES) continue

                val header = ByteBuffer.wrap(packet.data, 0, HEADER_BYTES).order(ByteOrder.BIG_ENDIAN)
                val seq = header.int.toLong() and 0xFFFFFFFFL
                // header.int timestampMs is available for diagnostics if needed

                val pcm = ByteArray(AudioJitterBuffer.CHUNK_BYTES)
                System.arraycopy(packet.data, HEADER_BYTES, pcm, 0, AudioJitterBuffer.CHUNK_BYTES)
                jitterBuffer.pushPacket(seq, pcm)
                rxCount++

                if ((rxCount and 3L) == 0L) {
                    val level = computePeakLevel(pcm)
                    _uiState.update {
                        it.copy(
                            audioLevel = level,
                            droppedPackets = jitterBuffer.getDroppedPackets(),
                            packetsReceived = rxCount,
                        )
                    }
                }
            }
        } catch (_: Exception) {
            // Socket closed on stop
        }
    }

    private fun computePeakLevel(pcm: ByteArray): Float {
        var peak = 0
        var i = 0
        while (i + 1 < pcm.size) {
            val lo = pcm[i].toInt() and 0xFF
            val hi = pcm[i + 1].toInt()
            val sample = (hi shl 8) or lo
            val magnitude = abs(sample)
            if (magnitude > peak) peak = magnitude
            i += 8 // Sample every 4th byte pair for fast meter updates
        }
        return (peak / 32768f).coerceIn(0f, 1f)
    }

    private fun audioPlaybackLoop() {
        val frame = ByteArray(AudioJitterBuffer.CHUNK_BYTES)
        while (running.get()) {
            val track = audioTrack
            if (track == null || paused.get()) {
                Thread.sleep(10)
                continue
            }

            val hasAudio = jitterBuffer.popFrame(frame)
            if (!hasAudio) {
                // Avoid writing huge bursts of silence while waiting for stream start
                Thread.sleep(5)
                continue
            }
            track.write(frame, 0, frame.size, AudioTrack.WRITE_BLOCKING)
        }
    }

    private fun tcpControlLoop() {
        try {
            val server = ServerSocket(TCP_PORT)
            tcpServer = server

            while (running.get()) {
                val client = server.accept()
                activeTcpClient = client
                _uiState.update { it.copy(isClientConnected = true) }
                updateNotification()

                try {
                    client.tcpNoDelay = true
                    val reader = BufferedReader(InputStreamReader(client.getInputStream()))
                    val writer = PrintWriter(client.getOutputStream(), true)

                    while (running.get()) {
                        val line = reader.readLine() ?: break
                        val msg = try {
                            JSONObject(line)
                        } catch (_: Exception) {
                            continue
                        }
                        when (msg.optString("type")) {
                            "hello" -> {
                                val ack = JSONObject()
                                    .put("type", "hello_ack")
                                    .put("status", "ok")
                                    .put("jitterMs", jitterBuffer.getTargetBufferMs())
                                writer.println(ack.toString())
                            }
                            "start" -> {
                                jitterBuffer.reset()
                            }
                            "stop" -> {
                                jitterBuffer.reset()
                                _uiState.update { it.copy(audioLevel = 0f) }
                            }
                            "ping" -> {
                                val pong = JSONObject()
                                    .put("type", "pong")
                                    .put("t", msg.optLong("t", 0L))
                                    .put("dropped", jitterBuffer.getDroppedPackets())
                                    .put("jitterMs", jitterBuffer.getTargetBufferMs())
                                writer.println(pong.toString())
                            }
                        }
                    }
                } catch (_: Exception) {
                    // Client disconnected
                } finally {
                    try { client.close() } catch (_: Exception) {}
                    activeTcpClient = null
                    _uiState.update { it.copy(isClientConnected = false, audioLevel = 0f) }
                    updateNotification()
                }
            }
        } catch (_: Exception) {
            // Server socket closed on stop
        }
    }

    private fun createNotificationChannel() {
        val manager = getSystemService(NotificationManager::class.java)
        val channel = NotificationChannel(
            CHANNEL_ID,
            "PhoneSpeaker Audio Receiver",
            NotificationManager.IMPORTANCE_LOW,
        ).apply {
            description = "Keeps low-latency UDP audio playback active while screen is off"
        }
        manager.createNotificationChannel(channel)
    }

    private fun updateNotification() {
        val manager = getSystemService(NotificationManager::class.java)
        manager.notify(NOTIFICATION_ID, buildNotification())
    }

    private fun buildNotification(): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val pauseIntent = PendingIntent.getService(
            this,
            1,
            Intent(this, AudioReceiverService::class.java).apply { action = ACTION_TOGGLE_PAUSE },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val stopIntent = PendingIntent.getService(
            this,
            2,
            Intent(this, AudioReceiverService::class.java).apply { action = ACTION_STOP },
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val state = _uiState.value
        val statusText = when {
            state.isPaused -> "Paused (${state.hotspotIp})"
            state.isClientConnected -> "Streaming from PC • ${state.hotspotIp}"
            else -> "Listening on ${state.hotspotIp}:$UDP_PORT"
        }

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_speaker)
            .setContentTitle("PhoneSpeaker Receiver")
            .setContentText(statusText)
            .setContentIntent(openIntent)
            .setOngoing(true)
            .addAction(0, if (state.isPaused) "Resume" else "Pause", pauseIntent)
            .addAction(0, "Stop", stopIntent)
            .build()
    }

    override fun onDestroy() {
        stopReceiver()
        super.onDestroy()
    }
}
