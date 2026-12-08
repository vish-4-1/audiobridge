"""FastAPI + uvicorn HTTP/WebSocket server for low-latency PCM audio streaming."""

from __future__ import annotations

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import threading
import time

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from audio_engine import CHANNELS, CHUNK_MS, SAMPLE_RATE, SAMPLE_WIDTH_BYTES


logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_CLIENT_QUEUE_FRAMES = 3  # 30 ms max server-side queue per client


@dataclass
class ClientState:
    """Per-client bounded outbound frame queue and counters."""

    queue: asyncio.Queue[bytes] = field(
        default_factory=lambda: asyncio.Queue(maxsize=MAX_CLIENT_QUEUE_FRAMES)
    )
    dropped_frames: int = 0


@dataclass(frozen=True)
class BroadcasterStats:
    """Thread-safe snapshot of WebSocket streaming metrics."""

    client_count: int
    bitrate_kbps: float
    dropped_frames: int


class AudioBroadcaster:
    """Fan-out raw PCM frames to connected WebSocket clients without latency drift."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: dict[WebSocket, ClientState] = {}
        self._sent_window: deque[tuple[float, int]] = deque()
        self._dropped_total = 0

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._loop = loop

    def unbind_loop(self) -> None:
        with self._lock:
            self._loop = None

    def register_client(self, ws: WebSocket) -> ClientState:
        state = ClientState()
        with self._lock:
            self._clients[ws] = state
        return state

    def unregister_client(self, ws: WebSocket) -> None:
        with self._lock:
            self._clients.pop(ws, None)

    def push_chunk(self, chunk: bytes) -> None:
        """Called from the capture thread to enqueue a 10ms PCM frame."""
        with self._lock:
            loop = self._loop
            has_clients = bool(self._clients)
        if loop is None or not has_clients or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._enqueue_for_all, chunk)
        except RuntimeError:
            pass

    def _enqueue_for_all(self, chunk: bytes) -> None:
        with self._lock:
            clients = list(self._clients.values())

        dropped_now = 0
        for state in clients:
            if state.queue.full():
                try:
                    state.queue.get_nowait()
                    state.dropped_frames += 1
                    dropped_now += 1
                except asyncio.QueueEmpty:
                    pass
            try:
                state.queue.put_nowait(chunk)
            except asyncio.QueueFull:
                pass

        if dropped_now:
            with self._lock:
                self._dropped_total += dropped_now

    def record_bytes_sent(self, num_bytes: int) -> None:
        now = time.monotonic()
        cutoff = now - 1.0
        with self._lock:
            self._sent_window.append((now, num_bytes))
            while self._sent_window and self._sent_window[0][0] < cutoff:
                self._sent_window.popleft()

    def get_stats(self) -> BroadcasterStats:
        now = time.monotonic()
        cutoff = now - 1.0
        with self._lock:
            while self._sent_window and self._sent_window[0][0] < cutoff:
                self._sent_window.popleft()
            total_bytes = sum(size for _, size in self._sent_window)
            client_count = len(self._clients)
            dropped = self._dropped_total

        kbps = (total_bytes * 8.0) / 1000.0
        return BroadcasterStats(
            client_count=client_count,
            bitrate_kbps=kbps,
            dropped_frames=dropped,
        )


def create_app(broadcaster: AudioBroadcaster) -> FastAPI:
    """Create the FastAPI application serving the PWA UI and /ws/audio."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        broadcaster.bind_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            broadcaster.unbind_loop()

    app = FastAPI(title="PhoneSpeaker", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "index.html",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/status")
    async def api_status() -> JSONResponse:
        stats = broadcaster.get_stats()
        return JSONResponse(
            {
                "clients": stats.client_count,
                "bitrate_kbps": round(stats.bitrate_kbps, 1),
                "dropped_frames": stats.dropped_frames,
                "sample_rate": SAMPLE_RATE,
                "channels": CHANNELS,
                "bits_per_sample": SAMPLE_WIDTH_BYTES * 8,
                "chunk_ms": CHUNK_MS,
            }
        )

    @app.websocket("/ws/audio")
    async def ws_audio(websocket: WebSocket) -> None:
        await websocket.accept()
        state = broadcaster.register_client(websocket)
        logger.info("Phone client connected (%s)", websocket.client)

        config_payload = json.dumps(
            {
                "type": "config",
                "sampleRate": SAMPLE_RATE,
                "channels": CHANNELS,
                "bitsPerSample": SAMPLE_WIDTH_BYTES * 8,
                "chunkMs": CHUNK_MS,
            }
        )
        await websocket.send_text(config_payload)

        async def sender() -> None:
            while True:
                chunk = await state.queue.get()
                await asyncio.wait_for(websocket.send_bytes(chunk), timeout=1.0)
                broadcaster.record_bytes_sent(len(chunk))

        async def receiver() -> None:
            while True:
                msg = await websocket.receive_text()
                try:
                    data = json.loads(msg)
                except json.JSONDecodeError:
                    continue
                if data.get("type") == "ping":
                    await websocket.send_text(
                        json.dumps(
                            {
                                "type": "pong",
                                "t": data.get("t"),
                            }
                        )
                    )

        sender_task = asyncio.create_task(sender())
        receiver_task = asyncio.create_task(receiver())
        try:
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
        except (WebSocketDisconnect, asyncio.TimeoutError):
            pass
        except Exception:
            logger.debug("WebSocket session ended", exc_info=True)
        finally:
            broadcaster.unregister_client(websocket)
            logger.info("Phone client disconnected")

    return app


class BackgroundServer:
    """Runs uvicorn in a background daemon thread with clean shutdown support."""

    def __init__(self, broadcaster: AudioBroadcaster, host: str = "0.0.0.0", port: int = 8000) -> None:
        self._app = create_app(broadcaster)
        config = uvicorn.Config(
            self._app,
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
            ws_ping_interval=15.0,
            ws_ping_timeout=10.0,
        )
        self._server = uvicorn.Server(config)
        # Keep signal handling owned by the main desktop process.
        self._server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._thread = threading.Thread(
            target=self._server.run,
            name="uvicorn-server",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.should_exit = True
        if self._thread.is_alive():
            self._thread.join(timeout=2.0)

