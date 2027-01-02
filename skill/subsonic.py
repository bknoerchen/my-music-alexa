"""Subsonic API client for Navidrome."""

from __future__ import annotations

import difflib
import hashlib
import io
import logging
import random
import re
import secrets
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import urlencode

import requests
from PIL import Image

from config import UserConfig

logger = logging.getLogger(__name__)

SUBSONIC_API_VERSION = "1.16.1"
SUBSONIC_CLIENT_NAME = "alexa-skill"
REQUEST_TIMEOUT_SECONDS = 6.5
GENRE_CACHE_TTL_SECONDS = 600.0

_SEARCH_STOPWORDS = {
    "der",
    "die",
    "das",
    "ein",
    "eine",
    "einen",
    "von",
    "mit",
    "und",
    "the",
    "and",
    "of",
    "in",
    "on",
    "to",
    "a",
    "an",
    "lied",
    "song",
    "titel",
    "track",
}


class SubsonicError(RuntimeError):
    """Raised when a Subsonic API call fails or returns an error status."""


@dataclass(frozen=True)
class Song:
    """Minimal song metadata required for queue management and playback."""

    song_id: str
    title: str
    artist: str
    genre: str = ""
    cover_art: str = ""


def _normalize_search_text(text: str) -> str:
    cleaned = unicodedata.normalize("NFKD", text.strip().lower())
    cleaned = "".join(ch for ch in cleaned if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned)
    return " ".join(cleaned.split())


def _score_song_match(query_norm: str, song: Song) -> float:
    """Score how closely a candidate song matches a spoken query."""
    title_norm = _normalize_search_text(song.title)
    artist_norm = _normalize_search_text(song.artist)
    combined_norm = f"{artist_norm} {title_norm}".strip()
    reversed_norm = f"{title_norm} {artist_norm}".strip()

    scores = [
        difflib.SequenceMatcher(None, query_norm, title_norm).ratio(),
        difflib.SequenceMatcher(None, query_norm, combined_norm).ratio(),
        difflib.SequenceMatcher(None, query_norm, reversed_norm).ratio(),
    ]
    best = max(scores)
    if query_norm == title_norm or query_norm == combined_norm:
        best += 0.3
    elif query_norm in title_norm or title_norm in query_norm:
        best += 0.1
    return best


class SubsonicClient:
    """Thread-safe Subsonic API client targeting Navidrome."""

    def __init__(
        self,
        config: UserConfig,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        genre_cache_ttl: float = GENRE_CACHE_TTL_SECONDS,
    ) -> None:
        self._config = config
        self._timeout = timeout
        self._genre_cache_ttl = genre_cache_ttl
        self._session = requests.Session()
        self._genre_lock = threading.Lock()
        self._cached_genres: list[str] = []
        self._genre_cache_expires_at: float = 0.0
        self._cached_genre_cards: dict[str, dict[str, str]] = {}
        self._genre_cards_expires_at: float = 0.0
        self._cards_refreshing: bool = False

    def _auth_params(self, include_json: bool = True) -> dict[str, str]:
        salt = secrets.token_hex(8)
        token = hashlib.md5(
            (self._config.navidrome_password + salt).encode("utf-8")
        ).hexdigest()
        params = {
            "u": self._config.navidrome_user,
            "s": salt,
            "t": token,
            "v": SUBSONIC_API_VERSION,
            "c": SUBSONIC_CLIENT_NAME,
        }
        if include_json:
            params["f"] = "json"
        return params

    def _request(self, endpoint: str, extra_params: dict[str, str | int] | None = None) -> dict:
        params: dict[str, str | int] = self._auth_params(include_json=True)
        if extra_params:
            params.update(extra_params)

        url = f"{self._config.navidrome_internal_url}/rest/{endpoint}"
        try:
            response = self._session.get(url, params=params, timeout=self._timeout)
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            # Never log params/URLs containing auth tokens
            logger.error("Subsonic network error on endpoint '%s': %s", endpoint, type(exc).__name__)
            raise SubsonicError(f"Network error calling {endpoint}") from exc
        except ValueError as exc:
            logger.error("Invalid JSON from Subsonic endpoint '%s'", endpoint)
            raise SubsonicError(f"Invalid JSON from {endpoint}") from exc

        subsonic = payload.get("subsonic-response", {})
        if subsonic.get("status") != "ok":
            error_info = subsonic.get("error", {})
            code = error_info.get("code", "unknown")
            message = error_info.get("message", "Subsonic API failure")
            logger.error(
                "Subsonic API error on '%s' (code=%s): %s", endpoint, code, message
            )
            raise SubsonicError(f"Subsonic error {code}: {message}")
        return subsonic

    @staticmethod
    def _parse_songs(raw_songs: list[dict] | None) -> list[Song]:
        if not raw_songs:
            return []
        songs: list[Song] = []
        for item in raw_songs:
            song_id = str(item.get("id", "")).strip()
            if not song_id:
                continue
            songs.append(
                Song(
                    song_id=song_id,
                    title=str(item.get("title") or "Unbekannter Titel"),
                    artist=str(item.get("artist") or "Unbekannter Künstler"),
                    genre=str(item.get("genre") or ""),
                    cover_art=str(item.get("coverArt") or "").strip(),
                )
            )
        return songs

    def ping(self) -> bool:
        """Verify connectivity to Navidrome via ``rest/ping``."""
        self._request("ping")
        return True

    def scrobble(self, song_id: str, submission: bool = False) -> None:
        """Report now-playing (``submission=False``) or played (``submission=True``) to Navidrome."""
        self._request(
            "scrobble",
            {
                "id": song_id,
                "submission": "true" if submission else "false",
            },
        )

    def search_songs(self, query: str, count: int = 10) -> list[Song]:
        """Search songs via ``rest/search3``."""
        data = self._request(
            "search3",
            {
                "query": query,
                "songCount": count,
                "artistCount": 0,
                "albumCount": 0,
            },
        )
        result = data.get("searchResult3", {})
        return self._parse_songs(result.get("song"))

    def search_song_fuzzy(self, query: str) -> Song | None:
        """Search for the best matching song, with fallback for mispronunciations.

        1. Runs a direct ``search3`` query and ranks the returned hits.
        2. If nothing is found, extracts significant tokens and queries each
           token (up to 3 queries), then picks the highest-scoring candidate
           above a conservative similarity threshold.
        """
        query_norm = _normalize_search_text(query)
        if not query_norm:
            return None

        direct_hits = self.search_songs(query, count=10)
        if direct_hits:
            return max(direct_hits, key=lambda song: _score_song_match(query_norm, song))

        # Fallback: query significant tokens (longest first) and fuzzy-rank candidates
        tokens = [
            tok
            for tok in query_norm.split()
            if len(tok) >= 3 and tok not in _SEARCH_STOPWORDS
        ]
        # Prefer longer, more distinctive tokens first
        tokens.sort(key=len, reverse=True)
        candidates_by_id: dict[str, Song] = {}

        # Also try prefix queries for long words (helps with German/English spelling drift)
        fallback_queries: list[str] = []
        for tok in tokens[:3]:
            fallback_queries.append(tok)
            if len(tok) >= 6:
                fallback_queries.append(tok[:5])

        seen_queries: set[str] = set()
        for q in fallback_queries:
            if q in seen_queries:
                continue
            seen_queries.add(q)
            for song in self.search_songs(q, count=15):
                candidates_by_id.setdefault(song.song_id, song)
            if len(candidates_by_id) >= 30:
                break

        if not candidates_by_id:
            return None

        best_song = max(
            candidates_by_id.values(),
            key=lambda song: _score_song_match(query_norm, song),
        )
        best_score = _score_song_match(query_norm, best_song)
        if best_score < 0.48:
            return None
        return best_song

    def get_genres(self, force_refresh: bool = False) -> list[str]:
        """Fetch available genres from Navidrome with a 10-minute in-memory cache."""
        now = time.monotonic()
        with self._genre_lock:
            if (
                not force_refresh
                and self._cached_genres
                and now < self._genre_cache_expires_at
            ):
                return list(self._cached_genres)

        data = self._request("getGenres")
        raw_genres = data.get("genres", {}).get("genre", [])
        genres = sorted(
            {
                str(entry.get("value", "")).strip()
                for entry in raw_genres
                if str(entry.get("value", "")).strip()
            }
        )

        with self._genre_lock:
            self._cached_genres = genres
            self._genre_cache_expires_at = time.monotonic() + self._genre_cache_ttl
            return list(self._cached_genres)

    def get_random_songs(self, size: int = 50, genre: str | None = None) -> list[Song]:
        """Fetch random songs optionally filtered by exact Navidrome genre name."""
        params: dict[str, str | int] = {"size": size}
        if genre:
            params["genre"] = genre
        data = self._request("getRandomSongs", params)
        return self._parse_songs(data.get("randomSongs", {}).get("song"))

    def get_playlists(self) -> list[dict[str, object]]:
        """Fetch playlists visible to the configured Navidrome user."""
        data = self._request("getPlaylists")
        raw = data.get("playlists", {}).get("playlist") or []
        playlists: list[dict[str, object]] = []
        for entry in raw:
            pid = str(entry.get("id") or "").strip()
            name = str(entry.get("name") or "").strip()
            if pid and name:
                playlists.append(
                    {
                        "id": pid,
                        "name": name,
                        "songCount": int(entry.get("songCount") or 0),
                    }
                )
        return sorted(playlists, key=lambda p: str(p["name"]).casefold())

    def get_playlist_songs(self, playlist_id: str) -> list[Song]:
        """Fetch all tracks belonging to a Navidrome playlist."""
        data = self._request("getPlaylist", {"id": playlist_id})
        entries = data.get("playlist", {}).get("entry") or []
        return self._parse_songs(entries)

    def find_playlist(self, query: str) -> dict[str, object] | None:
        """Match a spoken playlist name against Navidrome playlists."""
        cleaned = _normalize_search_text(query)
        if not cleaned:
            return None
        playlists = self.get_playlists()
        if not playlists:
            return None
        by_norm = {_normalize_search_text(str(p["name"])): p for p in playlists}
        if cleaned in by_norm:
            return by_norm[cleaned]
        for norm_name, pl in by_norm.items():
            if cleaned in norm_name or norm_name in cleaned:
                return pl
        matches = difflib.get_close_matches(cleaned, list(by_norm.keys()), n=1, cutoff=0.6)
        if matches:
            return by_norm[matches[0]]
        return None

    def _search_artists(self, query: str, count: int = 10) -> tuple[list[dict], list[Song]]:
        data = self._request(
            "search3",
            {
                "query": query,
                "artistCount": count,
                "albumCount": 0,
                "songCount": 30,
            },
        )
        result = data.get("searchResult3", {})
        return result.get("artist") or [], self._parse_songs(result.get("song"))

    def _get_songs_for_artist_id(self, artist_id: str, max_albums: int = 25) -> list[Song]:
        data = self._request("getArtist", {"id": artist_id})
        artist_obj = data.get("artist", {})
        albums = artist_obj.get("album") or []
        songs_by_id: dict[str, Song] = {}
        for album in albums[:max_albums]:
            album_id = str(album.get("id", "")).strip()
            if not album_id:
                continue
            album_data = self._request("getAlbum", {"id": album_id})
            raw_songs = album_data.get("album", {}).get("song") or []
            for song in self._parse_songs(raw_songs):
                songs_by_id.setdefault(song.song_id, song)
        return list(songs_by_id.values())

    def search_artist_songs(self, query: str) -> tuple[str, list[Song]] | None:
        """Find the best matching artist/band and return all their songs shuffled.

        Uses ``search3`` with token fallback for German/English spelling drift,
        then fetches the artist's full track list via ``getArtist``/``getAlbum``.
        """
        query_norm = _normalize_search_text(query)
        if not query_norm:
            return None

        artists, song_hits = self._search_artists(query, count=10)

        # Fallback: search significant tokens if direct artist search had no hits
        if not artists:
            tokens = [
                tok
                for tok in query_norm.split()
                if len(tok) >= 3 and tok not in _SEARCH_STOPWORDS
            ]
            tokens.sort(key=len, reverse=True)
            seen_ids: set[str] = set()
            fallback_queries: list[str] = []
            for tok in tokens[:3]:
                fallback_queries.append(tok)
                if len(tok) >= 6:
                    fallback_queries.append(tok[:5])
            for q in dict.fromkeys(fallback_queries):
                more_artists, more_songs = self._search_artists(q, count=10)
                for art in more_artists:
                    aid = str(art.get("id", ""))
                    if aid and aid not in seen_ids:
                        seen_ids.add(aid)
                        artists.append(art)
                song_hits.extend(more_songs)

        def _artist_score(name: str) -> float:
            norm_name = _normalize_search_text(name)
            score = difflib.SequenceMatcher(None, query_norm, norm_name).ratio()
            if query_norm == norm_name:
                score += 0.3
            elif query_norm in norm_name or norm_name in query_norm:
                score += 0.15
            return score

        if artists:
            best_artist = max(
                artists,
                key=lambda a: _artist_score(str(a.get("name", ""))),
            )
            best_name = str(best_artist.get("name", "")).strip()
            best_id = str(best_artist.get("id", "")).strip()
            if best_id and _artist_score(best_name) >= 0.55:
                songs = self._get_songs_for_artist_id(best_id)
                # Also include collab/feature tracks from search hits matching this artist
                songs_by_id = {s.song_id: s for s in songs}
                norm_best = _normalize_search_text(best_name)
                for s in song_hits:
                    if norm_best and norm_best in _normalize_search_text(s.artist):
                        songs_by_id.setdefault(s.song_id, s)
                result_songs = list(songs_by_id.values())
                if result_songs:
                    random.shuffle(result_songs)
                    return best_name, result_songs

        # Secondary fallback: filter song hits directly by artist name similarity
        matching_songs: dict[str, Song] = {}
        best_artist_label = ""
        best_label_score = 0.0
        for s in song_hits:
            sc = _artist_score(s.artist)
            if sc >= 0.6:
                matching_songs.setdefault(s.song_id, s)
                if sc > best_label_score:
                    best_label_score = sc
                    best_artist_label = s.artist
        if matching_songs:
            result_songs = list(matching_songs.values())
            random.shuffle(result_songs)
            return best_artist_label, result_songs

        return None

    def search_strong_artist_songs(self, query: str) -> tuple[str, list[Song]] | None:
        """Return shuffled artist songs only when ``query`` strongly matches an artist name
        and does not exactly match a song title (used by ``PlaySongIntent`` so saying
        e.g. "spiele Pet Shop Boys" plays all tracks of the band).
        """
        query_norm = _normalize_search_text(query)
        if not query_norm:
            return None

        artists, song_hits = self._search_artists(query, count=10)
        if not artists:
            return None

        # If a song title matches the query directly, let single-song playback win
        for song in song_hits:
            if _normalize_search_text(song.title) == query_norm:
                return None

        def _strict_ratio(name: str) -> float:
            return difflib.SequenceMatcher(
                None, query_norm, _normalize_search_text(name)
            ).ratio()

        best_artist = max(artists, key=lambda a: _strict_ratio(str(a.get("name", ""))))
        best_name = str(best_artist.get("name", "")).strip()
        best_id = str(best_artist.get("id", "")).strip()
        if not best_id or _strict_ratio(best_name) < 0.85:
            return None

        songs = self._get_songs_for_artist_id(best_id)
        songs_by_id = {s.song_id: s for s in songs}
        norm_best = _normalize_search_text(best_name)
        for song in song_hits:
            if norm_best and norm_best in _normalize_search_text(song.artist):
                songs_by_id.setdefault(song.song_id, song)
        result_songs = list(songs_by_id.values())
        if len(result_songs) < 2:
            return None
        random.shuffle(result_songs)
        return best_name, result_songs

    def build_stream_url(self, song_id: str) -> str:
        """Build a public HTTPS stream URL for Alexa AudioPlayer.

        Note: The returned URL contains Subsonic auth parameters and MUST NOT
        be written to logs.
        """
        params = self._auth_params(include_json=False)
        params["id"] = song_id
        return f"{self._config.navidrome_public_url}/rest/stream?{urlencode(params)}"

    def build_cover_art_url(self, cover_art_id: str, size: int = 600) -> str:
        """Build a public HTTPS cover art URL for Echo Show / Alexa app display.

        Note: The returned URL contains Subsonic auth parameters and MUST NOT
        be written to logs.
        """
        params = self._auth_params(include_json=False)
        params["id"] = cover_art_id
        params["size"] = str(size)
        return f"{self._config.navidrome_public_url}/rest/getCoverArt?{urlencode(params)}"

    def get_now_playing(self) -> dict | None:
        """Return the currently playing track reported to Navidrome, if any."""
        data = self._request("getNowPlaying")
        entries = data.get("nowPlaying", {}).get("entry") or []
        if not entries:
            return None
        entry = entries[0]
        position_ms = entry.get("positionMs")
        if position_ms is not None:
            position_sec = max(0, int(position_ms) // 1000)
        else:
            position_sec = max(0, int(entry.get("minutesAgo", 0)) * 60)
        return {
            "songId": str(entry.get("id") or ""),
            "title": str(entry.get("title") or "Unbekannter Titel"),
            "artist": str(entry.get("artist") or "Unbekannter Künstler"),
            "genre": str(entry.get("genre") or ""),
            "year": entry.get("year") or None,
            "bitRate": entry.get("bitRate") or None,
            "duration": int(entry.get("duration") or 0),
            "positionSec": position_sec,
            "coverArt": str(entry.get("coverArt") or ""),
            "state": str(entry.get("state") or "playing"),
        }

    def get_recently_played_songs(self, limit: int = 20) -> list[dict]:
        """Fetch recently played songs for the Alexa Navidrome user via Subsonic API."""
        data = self._request("getAlbumList2", {"type": "recent", "size": 20})
        albums = data.get("albumList2", {}).get("album") or []
        played_songs: dict[str, dict] = {}
        for album in albums[:15]:
            album_id = str(album.get("id") or "").strip()
            if not album_id:
                continue
            album_data = self._request("getAlbum", {"id": album_id})
            for raw in album_data.get("album", {}).get("song") or []:
                played = str(raw.get("played") or "").strip()
                song_id = str(raw.get("id") or "").strip()
                if not played or not song_id:
                    continue
                played_songs[song_id] = {
                    "songId": song_id,
                    "title": str(raw.get("title") or "Unbekannter Titel"),
                    "artist": str(raw.get("artist") or "Unbekannter Künstler"),
                    "genre": str(raw.get("genre") or ""),
                    "coverArt": str(raw.get("coverArt") or ""),
                    "played": played,
                    "playCount": int(raw.get("playCount") or 0),
                }
        sorted_songs = sorted(
            played_songs.values(),
            key=lambda item: item["played"],
            reverse=True,
        )
        return sorted_songs[:limit]

    def fetch_cover_art_bytes(self, cover_art_id: str, size: int = 300, timeout: float | None = None) -> tuple[bytes, str]:
        """Fetch cover art bytes internally from Navidrome without exposing auth tokens."""
        params = self._auth_params(include_json=False)
        params["id"] = cover_art_id
        params["size"] = str(size)
        url = f"{self._config.navidrome_internal_url}/rest/getCoverArt"
        try:
            response = self._session.get(url, params=params, timeout=timeout or self._timeout)
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "image/jpeg")
            return response.content, content_type
        except requests.RequestException as exc:
            logger.warning("Cover art fetch failed for id=%s: %s", cover_art_id, type(exc).__name__)
            raise SubsonicError("Failed to fetch cover art") from exc

    def get_genre_cards(self, genres: list[str]) -> dict[str, dict[str, str]]:
        """Return {genre: {cover_url, bg, fg}} fast for all genres without downloading images."""
        now = time.monotonic()
        with self._genre_lock:
            if self._cached_genre_cards and now < self._genre_cards_expires_at:
                return dict(self._cached_genre_cards)

        cover_ids: dict[str, str] = {}
        try:
            for song in self.get_random_songs(size=250):
                if song.genre and song.cover_art and song.genre not in cover_ids:
                    cover_ids[song.genre] = song.cover_art
        except SubsonicError:
            pass

        missing = [g for g in genres if g not in cover_ids]
        if missing:
            def _fetch_one(g: str) -> tuple[str, str]:
                try:
                    songs = self.get_random_songs(size=1, genre=g)
                    if songs and songs[0].cover_art:
                        return g, songs[0].cover_art
                except SubsonicError:
                    pass
                return g, ""

            with ThreadPoolExecutor(max_workers=12) as pool:
                for g, cid in pool.map(_fetch_one, missing):
                    if cid:
                        cover_ids[g] = cid

        cards: dict[str, dict[str, str]] = {}
        for g in genres:
            cid = cover_ids.get(g, "")
            cards[g] = {
                "cover_url": self.build_cover_art_url(cid, size=200) if cid else "",
                "bg": "transparent",
                "fg": "#ffffff",
            }

        with self._genre_lock:
            self._cached_genre_cards = dict(cards)
            self._genre_cards_expires_at = time.monotonic() + self._genre_cache_ttl

        return cards
