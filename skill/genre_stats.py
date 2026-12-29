"""Persistent per-user genre play counts for sorting APL genre tiles."""

from __future__ import annotations

import json
import os
import threading

_LOCK = threading.Lock()
_DEFAULT_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "data", "genre_stats.json")
)


def _stats_path() -> str:
    return os.environ.get("GENRE_STATS_PATH") or _DEFAULT_PATH


def _load_all() -> dict[str, dict[str, int]]:
    path = _stats_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_all(data: dict[str, dict[str, int]]) -> None:
    path = _stats_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def record_genre_play(user_id: str | None, genre: str) -> None:
    """Increment the play counter for ``genre`` under ``user_id``."""
    uid = user_id or "default"
    if not genre:
        return
    with _LOCK:
        data = _load_all()
        user_counts = data.setdefault(uid, {})
        user_counts[genre] = int(user_counts.get(genre, 0)) + 1
        _save_all(data)


def sort_genres_by_usage(user_id: str | None, genres: list[str]) -> list[str]:
    """Return genres sorted by descending play count for ``user_id``, then alphabetically."""
    uid = user_id or "default"
    with _LOCK:
        data = _load_all()
    counts = data.get(uid) or {}
    return sorted(genres, key=lambda g: (-int(counts.get(g, 0)), g.casefold()))
