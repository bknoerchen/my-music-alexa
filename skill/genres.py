"""Genre matching utilities with configurable German/English aliases and fuzzy fallback."""

from __future__ import annotations

import difflib
import json
import logging
import pathlib
import re
import unicodedata

logger = logging.getLogger(__name__)


# Generic German/English aliases suitable for any music library.
# Library-specific folder spellings can be added via GENRE_ALIASES_FILE (JSON)
# without modifying code. Targets are always resolved against the live genre
# list returned by Navidrome so unavailable genres are never fabricated.
DEFAULT_GENRE_ALIASES: dict[str, str] = {
    # Decades (German & English spoken variants)
    "50": "50s",
    "50er": "50s",
    "50er jahre": "50s",
    "fuenfzig": "50s",
    "fuenfziger": "50s",
    "fuenfziger jahre": "50s",
    "fifties": "50s",
    "60": "60s",
    "60er": "60s",
    "60er jahre": "60s",
    "sechzig": "60s",
    "sechziger": "60s",
    "sechziger jahre": "60s",
    "sixties": "60s",
    "70": "70s",
    "70er": "70s",
    "70er jahre": "70s",
    "siebzig": "70s",
    "siebziger": "70s",
    "siebziger jahre": "70s",
    "seventies": "70s",
    "70 pop": "70s pop",
    "70er pop": "70s pop",
    "siebziger pop": "70s pop",
    "80": "80s",
    "80er": "80s",
    "80er jahre": "80s",
    "achtzig": "80s",
    "achtziger": "80s",
    "achtziger jahre": "80s",
    "eighties": "80s",
    "90": "90s",
    "90er": "90s",
    "90er jahre": "90s",
    "neunzig": "90s",
    "neunziger": "90s",
    "neunziger jahre": "90s",
    "nineties": "90s",
    "2000": "2000s",
    "2000er": "2000s",
    "2000er jahre": "2000s",
    "zweitausend": "2000s",
    "zweitausender": "2000s",
    "zweitausender jahre": "2000s",
    "2010": "2010s",
    "2010er": "2010s",
    "2010er jahre": "2010s",
    "zweitausendzehn": "2010s",
    "zweitausendzehner": "2010s",
    "2020": "2020s",
    "2020er": "2020s",
    "2020er jahre": "2020s",
    "zweitausendzwanzig": "2020s",
    "zweitausendzwanziger": "2020s",
    # Common genre spelling & German Alexa ASR pronunciation variants
    "dnb": "dnb",
    "d n b": "dnb",
    "d and b": "dnb",
    "d und b": "dnb",
    "dmb": "dnb",
    "drum and bass": "dnb",
    "drum n bass": "dnb",
    "drum bass": "dnb",
    "drumbass": "dnb",
    "rnb": "rnb",
    "r b": "rnb",
    "r n b": "rnb",
    "r and b": "rnb",
    "r und b": "rnb",
    "ar en bi": "rnb",
    "hip hop": "hip hop",
    "hiphop": "hip hop",
    "rap": "hip hop",
    "deutsch rap": "deutschrap",
    "deutscher rap": "deutschrap",
    "deutsch hip hop": "deutschrap",
    "deutsch punk": "deutschpunk",
    "deutscher punk": "deutschpunk",
    "elektro": "electro",
    "electronic": "electro",
    "elektronisch": "electro",
    "elektronische": "electro",
    "synthpop": "synthpop",
    "synth pop": "synthpop",
    "synthiepop": "synthpop",
    "synthie pop": "synthpop",
    "hardrock": "hard rock",
    "hart rock": "hard rock",
    "indierock": "indie rock",
    "indy rock": "indie rock",
    "indi rock": "indie rock",
    "indiepop": "indie pop",
    "indy pop": "indie pop",
    "indi pop": "indie pop",
    "britpop": "brit pop",
    "britischer pop": "brit pop",
    "heavy metal": "metal",
    "punkrock": "punk",
    "punk rock": "punk",
    "n d w": "ndw",
    "neue deutsche welle": "ndw",
    "reggie": "reggae",
    "raggae": "reggae",
    "disko": "disco",
    "fank": "funk",
    "volk": "folk",
    "songwriter": "singer songwriter",
    "singer und songwriter": "singer songwriter",
    "world": "weltmusik",
    "world music": "weltmusik",
    "liedermacher": "deutsche liedermacher",
    "easy listening": "easy",
    "chillout": "chill",
}

# Backwards-compatible alias name for callers/tests
GENRE_ALIASES = DEFAULT_GENRE_ALIASES

_UMLAUT_MAP = str.maketrans(
    {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
    }
)


def normalize_genre_text(text: str) -> str:
    """Normalize a genre string for resilient comparison.

    Lowercases text, expands German umlauts, strips apostrophes so ``80's`` and
    ``D'n'B`` collapse cleanly, and replaces punctuation/separators with single
    spaces.
    """
    cleaned = text.strip().lower().translate(_UMLAUT_MAP)
    cleaned = unicodedata.normalize("NFKD", cleaned)
    cleaned = "".join(ch for ch in cleaned if not unicodedata.combining(ch))
    # Remove apostrophes completely so "80's" -> "80s" and "d'n'b" -> "dnb"
    cleaned = re.sub(r"['’`]", "", cleaned)
    # Replace ampersands, hyphens, slashes, and other punctuation with spaces
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned)
    return " ".join(cleaned.split())


def load_genre_aliases(file_path: str | None = None) -> dict[str, str]:
    """Build the active genre alias map by merging defaults with an optional JSON file.

    The JSON file maps spoken phrases to target genre names, e.g.:
    ``{"80 sind": "80's Synth", "Metal": "Metall"}``
    Keys and values are normalized automatically.
    """
    merged = dict(DEFAULT_GENRE_ALIASES)
    if not file_path:
        return merged

    path = pathlib.Path(file_path)
    if not path.is_file():
        logger.warning("Configured GENRE_ALIASES_FILE not found: %s", file_path)
        return merged

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Failed to load GENRE_ALIASES_FILE '%s': %s", file_path, exc)
        return merged

    if not isinstance(raw, dict):
        logger.warning("GENRE_ALIASES_FILE '%s' must contain a JSON object", file_path)
        return merged

    added = 0
    for spoken_key, target_val in raw.items():
        if not isinstance(spoken_key, str) or not isinstance(target_val, str):
            continue
        norm_k = normalize_genre_text(spoken_key)
        norm_v = normalize_genre_text(target_val)
        if norm_k and norm_v:
            merged[norm_k] = norm_v
            added += 1

    logger.info("Loaded %d custom genre aliases from %s", added, file_path)
    return merged


def match_genre(
    spoken: str,
    available_genres: list[str],
    cutoff: float = 0.6,
    exact_only: bool = False,
    aliases: dict[str, str] | None = None,
) -> str | None:
    """Match a spoken genre name against the live list of Navidrome genres.

    When ``exact_only=True`` (used as a smart check inside ``PlaySongIntent``),
    only exact normalized genre names and exact alias keys match so song titles
    are never hijacked by fuzzy matching.
    """
    if not spoken or not available_genres:
        return None

    alias_map = aliases if aliases is not None else DEFAULT_GENRE_ALIASES

    norm_spoken = normalize_genre_text(spoken)
    if not norm_spoken:
        return None

    # Strip trailing filler words Alexa might include in the genre slot
    for suffix in (" musik", " music", " genre", " richtung", " bereich"):
        if norm_spoken.endswith(suffix) and len(norm_spoken) > len(suffix):
            norm_spoken = norm_spoken[: -len(suffix)].strip()

    # Build lookup tables over live genres
    norm_to_real: dict[str, str] = {}
    compact_to_real: dict[str, str] = {}
    for genre in available_genres:
        norm = normalize_genre_text(genre)
        if not norm:
            continue
        norm_to_real.setdefault(norm, genre)
        compact_to_real.setdefault(norm.replace(" ", ""), genre)

    # 1. Direct normalized or spaceless match
    if norm_spoken in norm_to_real:
        return norm_to_real[norm_spoken]
    compact_spoken = norm_spoken.replace(" ", "")
    if compact_spoken in compact_to_real:
        return compact_to_real[compact_spoken]

    # 2. Exact alias match
    alias_target = alias_map.get(norm_spoken)
    if alias_target:
        if alias_target in norm_to_real:
            return norm_to_real[alias_target]
        if alias_target.replace(" ", "") in compact_to_real:
            return compact_to_real[alias_target.replace(" ", "")]

    if exact_only:
        return None

    # 3. High-confidence fuzzy match against alias keys
    alias_matches = difflib.get_close_matches(
        norm_spoken,
        list(alias_map.keys()),
        n=1,
        cutoff=0.8,
    )
    if alias_matches:
        target = alias_map[alias_matches[0]]
        if target in norm_to_real:
            return norm_to_real[target]
        if target.replace(" ", "") in compact_to_real:
            return compact_to_real[target.replace(" ", "")]

    # 4. Fuzzy match directly against normalized Navidrome genres
    direct_matches = difflib.get_close_matches(
        norm_spoken,
        list(norm_to_real.keys()),
        n=1,
        cutoff=cutoff,
    )
    if direct_matches:
        return norm_to_real[direct_matches[0]]

    compact_matches = difflib.get_close_matches(
        compact_spoken,
        list(compact_to_real.keys()),
        n=1,
        cutoff=max(cutoff, 0.65),
    )
    if compact_matches:
        return compact_to_real[compact_matches[0]]

    return None
