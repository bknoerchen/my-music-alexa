"""In-memory playback queue manager keyed by Alexa device ID."""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from typing import Callable, Literal

from subsonic import Song

QueueMode = Literal["single", "genre", "all", "artist"]
RefillFn = Callable[[QueueMode, str | None], list[Song]]


@dataclass
class DeviceQueue:
    """Playback queue state for a single Echo device."""

    queue_id: str
    songs: list[Song] = field(default_factory=list)
    current_index: int = 0
    mode: QueueMode = "single"
    genre: str | None = None
    enqueued_index: int | None = None


def make_token(queue_id: str, index: int, song_id: str) -> str:
    """Create a unique Alexa AudioPlayer token identifying a queue slot."""
    return f"{queue_id}:{index}:{song_id}"


def parse_token(token: str | None) -> tuple[str, int, str] | None:
    """Parse ``<queue_id>:<index>:<song_id>`` back into components."""
    if not token:
        return None
    parts = token.split(":", 2)
    if len(parts) != 3:
        return None
    queue_id, index_str, song_id = parts
    try:
        index = int(index_str)
    except ValueError:
        return None
    if index < 0 or not queue_id or not song_id:
        return None
    return queue_id, index, song_id


class QueueManager:
    """Thread-safe in-memory queue manager (designed for single-worker gunicorn)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queues: dict[str, DeviceQueue] = {}
        self._last_queue_id: str | None = None

    @staticmethod
    def _key(device_id: str | None) -> str:
        return device_id or "default"

    def _find_queue_locked(
        self,
        device_id: str | None,
        queue_id: str | None = None,
    ) -> DeviceQueue | None:
        """Locate the queue by device_id, falling back to token queue_id or last active queue."""
        key = self._key(device_id)
        queue = self._queues.get(key)
        if queue and (queue_id is None or queue.queue_id == queue_id):
            return queue

        if queue_id:
            for candidate in self._queues.values():
                if candidate.queue_id == queue_id:
                    self._queues[key] = candidate
                    return candidate

        if queue:
            return queue

        if self._last_queue_id:
            for candidate in self._queues.values():
                if candidate.queue_id == self._last_queue_id:
                    return candidate
        return None

    def start_queue(
        self,
        device_id: str | None,
        songs: list[Song],
        mode: QueueMode,
        genre: str | None = None,
    ) -> tuple[Song, str]:
        """Replace a device's queue and return the first song and its token."""
        if not songs:
            raise ValueError("Cannot start an empty queue")
        queue_id = secrets.token_hex(4)
        queue = DeviceQueue(
            queue_id=queue_id,
            songs=list(songs),
            current_index=0,
            mode=mode,
            genre=genre,
            enqueued_index=None,
        )
        with self._lock:
            self._queues[self._key(device_id)] = queue
            self._last_queue_id = queue_id
        first = queue.songs[0]
        return first, make_token(queue_id, 0, first.song_id)

    def sync_started(self, device_id: str | None, token: str | None) -> None:
        """Advance/synchronize ``current_index`` when ``PlaybackStarted`` arrives."""
        parsed = parse_token(token)
        if not parsed:
            return
        queue_id, index, _ = parsed
        with self._lock:
            queue = self._find_queue_locked(device_id, queue_id=queue_id)
            if not queue or queue.queue_id != queue_id:
                return
            if 0 <= index < len(queue.songs):
                queue.current_index = index
                if queue.enqueued_index is not None and queue.enqueued_index <= index:
                    queue.enqueued_index = None

    def get_current(
        self, device_id: str | None, token: str | None = None
    ) -> tuple[Song, str] | None:
        """Return the currently active song and token for a device."""
        parsed = parse_token(token)
        token_qid = parsed[0] if parsed else None
        with self._lock:
            queue = self._find_queue_locked(device_id, queue_id=token_qid)
            if not queue or not queue.songs:
                return None
            idx = queue.current_index
            if parsed and parsed[0] == queue.queue_id and 0 <= parsed[1] < len(queue.songs):
                idx = parsed[1]
                queue.current_index = idx
            song = queue.songs[idx]
            return song, make_token(queue.queue_id, idx, song.song_id)

    def prepare_enqueue_next(
        self,
        device_id: str | None,
        current_token: str | None,
        refill_fn: RefillFn,
    ) -> tuple[Song, str, str] | None:
        """Prepare the next song for ``AudioPlayer.PlaybackNearlyFinished``.

        Returns ``(next_song, next_token, expected_previous_token)`` or ``None``
        if playback should end (single-song mode or already enqueued).
        """
        parsed = parse_token(current_token)
        token_qid = parsed[0] if parsed else None

        need_refill = False
        mode: QueueMode = "single"
        genre: str | None = None
        queue_id: str | None = None

        with self._lock:
            queue = self._find_queue_locked(device_id, queue_id=token_qid)
            if not queue or not queue.songs:
                return None

            base_index = queue.current_index
            if parsed and parsed[0] == queue.queue_id and 0 <= parsed[1] < len(queue.songs):
                base_index = parsed[1]
                queue.current_index = base_index

            next_index = base_index + 1
            if queue.enqueued_index == next_index:
                return None

            if next_index < len(queue.songs):
                queue.enqueued_index = next_index
                current_song = queue.songs[base_index]
                next_song = queue.songs[next_index]
                expected_prev = make_token(queue.queue_id, base_index, current_song.song_id)
                next_token = make_token(queue.queue_id, next_index, next_song.song_id)
                return next_song, next_token, expected_prev

            if queue.mode in ("single", "artist"):
                return None

            need_refill = True
            mode = queue.mode
            genre = queue.genre
            queue_id = queue.queue_id

        # Fetch refill tracks outside the lock so network I/O never blocks other requests
        if not need_refill:
            return None

        more_songs = refill_fn(mode, genre)
        if not more_songs:
            return None

        with self._lock:
            queue = self._find_queue_locked(device_id, queue_id=queue_id)
            if not queue or queue.queue_id != queue_id:
                return None
            base_index = queue.current_index
            next_index = base_index + 1
            if queue.enqueued_index == next_index:
                return None
            if next_index >= len(queue.songs):
                queue.songs.extend(more_songs)
            if next_index >= len(queue.songs):
                return None
            queue.enqueued_index = next_index
            current_song = queue.songs[base_index]
            next_song = queue.songs[next_index]
            expected_prev = make_token(queue.queue_id, base_index, current_song.song_id)
            next_token = make_token(queue.queue_id, next_index, next_song.song_id)
            return next_song, next_token, expected_prev

    def advance_next(
        self,
        device_id: str | None,
        refill_fn: RefillFn,
    ) -> tuple[Song, str] | None:
        """Advance to the next track (``AMAZON.NextIntent``)."""
        need_refill = False
        mode: QueueMode = "single"
        genre: str | None = None
        queue_id: str | None = None

        with self._lock:
            queue = self._find_queue_locked(device_id)
            if not queue or not queue.songs:
                return None
            next_index = queue.current_index + 1
            if next_index < len(queue.songs):
                queue.current_index = next_index
                queue.enqueued_index = None
                song = queue.songs[next_index]
                return song, make_token(queue.queue_id, next_index, song.song_id)
            if queue.mode in ("single", "artist"):
                return None
            need_refill = True
            mode = queue.mode
            genre = queue.genre
            queue_id = queue.queue_id

        if not need_refill:
            return None

        more_songs = refill_fn(mode, genre)
        if not more_songs:
            return None

        with self._lock:
            queue = self._find_queue_locked(device_id, queue_id=queue_id)
            if not queue or queue.queue_id != queue_id:
                return None
            next_index = queue.current_index + 1
            if next_index >= len(queue.songs):
                queue.songs.extend(more_songs)
            if next_index >= len(queue.songs):
                return None
            queue.current_index = next_index
            queue.enqueued_index = None
            song = queue.songs[next_index]
            return song, make_token(queue.queue_id, next_index, song.song_id)

    def go_previous(self, device_id: str | None) -> tuple[Song, str] | None:
        """Move to the previous track (``AMAZON.PreviousIntent``)."""
        with self._lock:
            queue = self._find_queue_locked(device_id)
            if not queue or not queue.songs or queue.current_index <= 0:
                return None
            queue.current_index -= 1
            queue.enqueued_index = None
            song = queue.songs[queue.current_index]
            return song, make_token(queue.queue_id, queue.current_index, song.song_id)

    def get_status_snapshot(self, up_next_limit: int = 10) -> dict:
        """Return a read-only snapshot of the most recently active queue for the status page."""
        with self._lock:
            queue = self._find_queue_locked(None)
            if not queue or not queue.songs:
                return {"mode": None, "genre": None, "current": None, "upNext": []}
            idx = max(0, min(queue.current_index, len(queue.songs) - 1))
            current = queue.songs[idx]
            upcoming = queue.songs[idx + 1 : idx + 1 + up_next_limit]
            return {
                "mode": queue.mode,
                "genre": queue.genre,
                "current": {
                    "songId": current.song_id,
                    "title": current.title,
                    "artist": current.artist,
                    "genre": current.genre,
                    "coverArt": current.cover_art,
                },
                "upNext": [
                    {
                        "songId": s.song_id,
                        "title": s.title,
                        "artist": s.artist,
                        "genre": s.genre,
                        "coverArt": s.cover_art,
                    }
                    for s in upcoming
                ],
            }
