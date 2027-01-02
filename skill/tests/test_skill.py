"""Unit and integration tests for the Alexa Navidrome music skill."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

SKILL_DIR = Path(__file__).resolve().parents[1]
if str(SKILL_DIR) not in sys.path:
    sys.path.insert(0, str(SKILL_DIR))

from app import create_app
from config import ConfigError, UserConfig, get_user_config
from genres import load_genre_aliases, match_genre, normalize_genre_text
from queue_manager import QueueManager, parse_token
from subsonic import Song, SubsonicClient, SubsonicError

GENERIC_GENRES = [
    "50's",
    "60's",
    "70's",
    "70's Pop",
    "80's",
    "90's",
    "2000's",
    "2010's",
    "2020's",
    "Alternative",
    "Alternative Rock",
    "Brit Pop",
    "Classical",
    "D'n'B",
    "Deutsche Liedermacher",
    "Deutschpunk",
    "Deutschrap",
    "Disco",
    "Easy",
    "Electro",
    "Folk",
    "Funk",
    "Hard-Rock",
    "Hip Hop",
    "Indie Pop",
    "Indie Rock",
    "Jazz",
    "Metal",
    "NDW",
    "Pop",
    "Punk",
    "R&B",
    "Reggae",
    "Rock",
    "Singer Songwriter",
    "Soundtrack",
    "Synthpop",
    "Weltmusik",
]

TEST_CONFIG = UserConfig(
    navidrome_internal_url="http://127.0.0.1:4533/navidrome",
    navidrome_public_url="https://music.example.com/navidrome",
    navidrome_user="alexa",
    navidrome_password="super-secret-password",
    skill_id="amzn1.ask.skill.test-1234",
    skill_display_name="Test Jukebox",
)


def _alexa_envelope(
    request_payload: dict,
    skill_id: str = TEST_CONFIG.skill_id,
    device_id: str = "device-1",
    audio_player: dict | None = None,
) -> dict:
    context: dict = {
        "System": {
            "application": {"applicationId": skill_id},
            "user": {"userId": "amzn1.ask.account.TEST"},
            "device": {"deviceId": device_id},
        }
    }
    if audio_player is not None:
        context["AudioPlayer"] = audio_player
    return {
        "version": "1.0",
        "session": {
            "new": True,
            "sessionId": "amzn1.echo-api.session.test",
            "application": {"applicationId": skill_id},
            "user": {"userId": "amzn1.ask.account.TEST"},
        },
        "context": context,
        "request": request_payload,
    }


def test_get_user_config_reads_env(monkeypatch):
    monkeypatch.setenv("NAVIDROME_INTERNAL_URL", "http://127.0.0.1:4533/navidrome/")
    monkeypatch.setenv("NAVIDROME_PUBLIC_URL", "https://example.org/navidrome/")
    monkeypatch.setenv("NAVIDROME_USER", "alexa")
    monkeypatch.setenv("NAVIDROME_PASSWORD", "pw")
    monkeypatch.setenv("SKILL_ID", "amzn1.ask.skill.abc")
    monkeypatch.setenv("SKILL_DISPLAY_NAME", "Custom Radio")
    monkeypatch.setenv("GENRE_ALIASES_FILE", "/etc/custom-genres.json")

    cfg = get_user_config("user-1")
    assert cfg.navidrome_internal_url == "http://127.0.0.1:4533/navidrome"
    assert cfg.navidrome_public_url == "https://example.org/navidrome"
    assert cfg.navidrome_user == "alexa"
    assert cfg.navidrome_password == "pw"
    assert cfg.skill_id == "amzn1.ask.skill.abc"
    assert cfg.skill_display_name == "Custom Radio"
    assert cfg.genre_aliases_file == "/etc/custom-genres.json"


def test_get_user_config_missing_raises(monkeypatch):
    monkeypatch.delenv("SKILL_ID", raising=False)
    with pytest.raises(ConfigError):
        get_user_config()


@pytest.mark.parametrize(
    "spoken,expected",
    [
        ("Rock", "Rock"),
        ("rock", "Rock"),
        ("Jazz", "Jazz"),
        ("Soundtrack", "Soundtrack"),
        ("Hip-Hop", "Hip Hop"),
        ("Hip Hop", "Hip Hop"),
        ("HipHop", "Hip Hop"),
        ("Achtziger", "80's"),
        ("80er", "80's"),
        ("80", "80's"),
        ("Neunziger", "90's"),
        ("2000er", "2000's"),
        ("Drum and Bass", "D'n'B"),
        ("DnB", "D'n'B"),
        ("DMB", "D'n'B"),
        ("Heavy Metal", "Metal"),
        ("R&B", "R&B"),
        ("Britischer Pop", "Brit Pop"),
        ("Neue Deutsche Welle", "NDW"),
        ("N D W", "NDW"),
        ("Hard Rock", "Hard-Rock"),
        ("Deutsch Rap", "Deutschrap"),
        ("Elektro", "Electro"),
        ("Reggie", "Reggae"),
        ("Songwriter", "Singer Songwriter"),
        ("Synthiepop", "Synthpop"),
        ("Rock Musik", "Rock"),
    ],
)
def test_genre_matching_generic(spoken, expected):
    assert match_genre(spoken, GENERIC_GENRES) == expected


def test_custom_genre_aliases_file(tmp_path):
    aliases_file = tmp_path / "genres.json"
    aliases_file.write_text(
        json.dumps(
            {
                "80 sind": "80's Synth",
                "Metal": "Metall",
                "Kommerz Elektro": "Comercial Electro",
                "Filmmusik": "OST",
            }
        ),
        encoding="utf-8",
    )
    aliases = load_genre_aliases(str(aliases_file))
    custom_library = ["80's Synth", "Metall", "Comercial Electro", "OST", "Rock"]

    assert match_genre("80 sind", custom_library, aliases=aliases) == "80's Synth"
    assert match_genre("Metal", custom_library, aliases=aliases) == "Metall"
    assert match_genre("Kommerz Elektro", custom_library, aliases=aliases) == "Comercial Electro"
    assert match_genre("Filmmusik", custom_library, aliases=aliases) == "OST"
    # Default aliases still work alongside custom ones
    assert match_genre("Rock Musik", custom_library, aliases=aliases) == "Rock"


def test_genre_matching_unknown():
    assert match_genre("Klingonische Oper", GENERIC_GENRES) is None
    assert normalize_genre_text("80's Synth") == "80s synth"


def test_queue_manager_single_and_refill_and_isolation():
    qm = QueueManager()
    s1 = Song("id1", "Track 1", "Artist 1")
    s2 = Song("id2", "Track 2", "Artist 2")
    s3 = Song("id3", "Track 3", "Artist 3")

    # Single-song queue does not refill
    song, tok1 = qm.start_queue("dev-a", [s1], mode="single")
    assert song == s1
    assert parse_token(tok1)[2] == "id1"
    assert qm.prepare_enqueue_next("dev-a", tok1, lambda m, g: [s2]) is None
    assert qm.advance_next("dev-a", lambda m, g: [s2]) is None

    # Genre queue on another device stays isolated and refills at end
    song_b, tok_b0 = qm.start_queue("dev-b", [s1, s2], mode="genre", genre="Rock")
    assert song_b == s1
    enq1 = qm.prepare_enqueue_next("dev-b", tok_b0, lambda m, g: [s3])
    assert enq1 is not None
    next_song, tok_b1, expected_prev = enq1
    assert next_song == s2
    assert expected_prev == tok_b0

    # Duplicate PlaybackNearlyFinished should not enqueue twice
    assert qm.prepare_enqueue_next("dev-b", tok_b0, lambda m, g: [s3]) is None

    # PlaybackStarted moves current index forward
    qm.sync_started("dev-b", tok_b1)
    assert qm.get_current("dev-b")[0] == s2

    # Reaching end triggers refill
    enq2 = qm.prepare_enqueue_next("dev-b", tok_b1, lambda m, g: [s3])
    assert enq2 is not None
    assert enq2[0] == s3
    assert enq2[2] == tok_b1

    # Previous works and respects start boundary
    prev_item = qm.go_previous("dev-b")
    assert prev_item is not None and prev_item[0] == s1
    assert qm.go_previous("dev-b") is None

    # dev-a still untouched
    assert qm.get_current("dev-a")[0] == s1


def test_subsonic_stream_url_and_fuzzy_search():
    client = SubsonicClient(TEST_CONFIG)
    url1 = client.build_stream_url("song-42")
    url2 = client.build_stream_url("song-42")
    assert url1.startswith("https://music.example.com/navidrome/rest/stream?")
    assert "id=song-42" in url1
    assert "f=json" not in url1
    assert url1 != url2  # fresh salt every call

    cover_url = client.build_cover_art_url("mf-42", size=600)
    assert cover_url.startswith("https://music.example.com/navidrome/rest/getCoverArt?")
    assert "id=mf-42" in cover_url
    assert "size=600" in cover_url
    assert "f=json" not in cover_url

    # Simulate direct search miss followed by token fallback hit
    with patch.object(
        client,
        "search_songs",
        side_effect=lambda q, count=10: (
            [Song("s99", "Bohemian Rhapsody", "Queen")]
            if q.lower().startswith("rhaps")
            else []
        ),
    ):
        found = client.search_song_fuzzy("Bohemien Rhapsodie")
        assert found is not None
        assert found.song_id == "s99"


def test_alexa_endpoints_end_to_end():
    flask_app = create_app(
        config_provider=lambda _u=None: TEST_CONFIG,
        verify_signature=False,
        verify_timestamp=False,
        run_startup_ping=False,
    )
    test_client = flask_app.test_client()

    # 1. LaunchRequest uses configured SKILL_DISPLAY_NAME
    resp = test_client.post(
        "/alexa",
        data=json.dumps(
            _alexa_envelope({"type": "LaunchRequest", "requestId": "req-1"})
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert "Test Jukebox" in body["response"]["outputSpeech"]["ssml"]
    assert body["response"]["shouldEndSession"] is False

    # 2. PlaySongIntent hit + cover art metadata
    fake_song = Song("id-77", "Thunderstruck", "AC/DC", "Hard-Rock", cover_art="mf-77")
    with (
        patch.object(SubsonicClient, "get_genres", return_value=GENERIC_GENRES),
        patch.object(SubsonicClient, "search_strong_artist_songs", return_value=None),
        patch.object(SubsonicClient, "search_song_fuzzy", return_value=fake_song),
    ):
        resp = test_client.post(
            "/alexa",
            data=json.dumps(
                _alexa_envelope(
                    {
                        "type": "IntentRequest",
                        "requestId": "req-2",
                        "intent": {
                            "name": "PlaySongIntent",
                            "slots": {
                                "song": {"name": "song", "value": "Thunderstruck"}
                            },
                        },
                    }
                )
            ),
            content_type="application/json",
        )
    assert resp.status_code == 200
    body = resp.get_json()
    assert "Thunderstruck" in body["response"]["outputSpeech"]["ssml"]
    directive = body["response"]["directives"][0]
    assert directive["type"] == "AudioPlayer.Play"
    assert directive["playBehavior"] == "REPLACE_ALL"
    assert "https://music.example.com/navidrome/rest/stream?" in directive["audioItem"]["stream"]["url"]
    art_sources = directive["audioItem"]["metadata"]["art"]["sources"]
    assert art_sources[0]["url"].startswith(
        "https://music.example.com/navidrome/rest/getCoverArt?"
    )

    # 3. PlayGenreIntent + PlaybackNearlyFinished ENQUEUE (cross-device fallback)
    songs = [
        Song("g1", "Song One", "Band A", "80's"),
        Song("g2", "Song Two", "Band B", "80's"),
    ]
    with (
        patch.object(SubsonicClient, "get_genres", return_value=GENERIC_GENRES),
        patch.object(SubsonicClient, "get_random_songs", return_value=songs),
    ):
        resp = test_client.post(
            "/alexa",
            data=json.dumps(
                _alexa_envelope(
                    {
                        "type": "IntentRequest",
                        "requestId": "req-3",
                        "intent": {
                            "name": "PlayGenreIntent",
                            "slots": {
                                "genre": {"name": "genre", "value": "Achtziger"}
                            },
                        },
                    }
                )
            ),
            content_type="application/json",
        )
    assert resp.status_code == 200
    body = resp.get_json()
    assert "80's" in body["response"]["outputSpeech"]["ssml"]
    first_token = body["response"]["directives"][0]["audioItem"]["stream"]["token"]

    resp = test_client.post(
        "/alexa",
        data=json.dumps(
            _alexa_envelope(
                {
                    "type": "AudioPlayer.PlaybackNearlyFinished",
                    "requestId": "req-4",
                    "token": first_token,
                },
                device_id="different-speaker-device",
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    body = resp.get_json()
    enq_dir = body["response"]["directives"][0]
    assert enq_dir["playBehavior"] == "ENQUEUE"
    assert enq_dir["audioItem"]["stream"]["expectedPreviousToken"] == first_token

    # 4. Pause & Resume with offset
    resp = test_client.post(
        "/alexa",
        data=json.dumps(
            _alexa_envelope(
                {
                    "type": "IntentRequest",
                    "requestId": "req-5",
                    "intent": {"name": "AMAZON.PauseIntent"},
                }
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.get_json()["response"]["directives"][0]["type"] == "AudioPlayer.Stop"

    resp = test_client.post(
        "/alexa",
        data=json.dumps(
            _alexa_envelope(
                {
                    "type": "IntentRequest",
                    "requestId": "req-6",
                    "intent": {"name": "AMAZON.ResumeIntent"},
                },
                audio_player={"token": first_token, "offsetInMilliseconds": 42000},
            )
        ),
        content_type="application/json",
    )
    assert resp.status_code == 200
    res_dir = resp.get_json()["response"]["directives"][0]
    assert res_dir["audioItem"]["stream"]["offsetInMilliseconds"] == 42000

    # 5. PlayArtistIntent hit & miss
    artist_songs = [
        Song("a1", "We Will Rock You", "Queen", "Rock"),
        Song("a2", "Bohemian Rhapsody", "Queen", "Rock"),
    ]
    with patch.object(
        SubsonicClient,
        "search_artist_songs",
        return_value=("Queen", artist_songs),
    ):
        resp = test_client.post(
            "/alexa",
            data=json.dumps(
                _alexa_envelope(
                    {
                        "type": "IntentRequest",
                        "requestId": "req-artist-1",
                        "intent": {
                            "name": "PlayArtistIntent",
                            "slots": {
                                "artist": {"name": "artist", "value": "Queen"}
                            },
                        },
                    }
                )
            ),
            content_type="application/json",
        )
    assert resp.status_code == 200
    body = resp.get_json()
    assert "Queen" in body["response"]["outputSpeech"]["ssml"]
    assert body["response"]["directives"][0]["playBehavior"] == "REPLACE_ALL"

    with patch.object(SubsonicClient, "search_artist_songs", return_value=None):
        resp = test_client.post(
            "/alexa",
            data=json.dumps(
                _alexa_envelope(
                    {
                        "type": "IntentRequest",
                        "requestId": "req-artist-2",
                        "intent": {
                            "name": "PlayArtistIntent",
                            "slots": {
                                "artist": {"name": "artist", "value": "Unbekannt XYZ"}
                            },
                        },
                    }
                )
            ),
            content_type="application/json",
        )
    assert resp.status_code == 200
    assert "keine Lieder" in resp.get_json()["response"]["outputSpeech"]["ssml"]
    assert resp.get_json()["response"]["shouldEndSession"] is False

    # 5b. PlaySongIntent auto-detects band name & exact genre/alias
    psb_songs = [
        Song("p1", "It's A Sin", "Pet Shop Boys", "Synthpop"),
        Song("p2", "Go West", "Pet Shop Boys", "90's"),
    ]
    with (
        patch.object(SubsonicClient, "get_genres", return_value=GENERIC_GENRES),
        patch.object(
            SubsonicClient,
            "search_strong_artist_songs",
            return_value=("Pet Shop Boys", psb_songs),
        ),
    ):
        resp = test_client.post(
            "/alexa",
            data=json.dumps(
                _alexa_envelope(
                    {
                        "type": "IntentRequest",
                        "requestId": "req-psb",
                        "intent": {
                            "name": "PlaySongIntent",
                            "slots": {
                                "song": {"name": "song", "value": "Pet Shop Boys"}
                            },
                        },
                    }
                )
            ),
            content_type="application/json",
        )
    assert resp.status_code == 200
    body = resp.get_json()
    assert "Pet Shop Boys" in body["response"]["outputSpeech"]["ssml"]
    psb_token = body["response"]["directives"][0]["audioItem"]["stream"]["token"]

    with (
        patch.object(SubsonicClient, "get_genres", return_value=GENERIC_GENRES),
        patch.object(SubsonicClient, "get_random_songs", return_value=psb_songs),
    ):
        resp = test_client.post(
            "/alexa",
            data=json.dumps(
                _alexa_envelope(
                    {
                        "type": "IntentRequest",
                        "requestId": "req-synth",
                        "intent": {
                            "name": "PlaySongIntent",
                            "slots": {
                                "song": {"name": "song", "value": "Synthiepop"}
                            },
                        },
                    }
                )
            ),
            content_type="application/json",
        )
    assert resp.status_code == 200
    assert "Synthpop" in resp.get_json()["response"]["outputSpeech"]["ssml"]

    # 5c. PlaybackStarted & PlaybackFinished scrobble to Navidrome
    with patch.object(SubsonicClient, "scrobble") as mock_scrobble:
        resp = test_client.post(
            "/alexa",
            data=json.dumps(
                _alexa_envelope(
                    {
                        "type": "AudioPlayer.PlaybackStarted",
                        "requestId": "req-started",
                        "token": psb_token,
                    }
                )
            ),
            content_type="application/json",
        )
        assert resp.status_code == 200
        mock_scrobble.assert_called_once_with("p1", submission=False)

    with patch.object(SubsonicClient, "scrobble") as mock_scrobble:
        resp = test_client.post(
            "/alexa",
            data=json.dumps(
                _alexa_envelope(
                    {
                        "type": "AudioPlayer.PlaybackFinished",
                        "requestId": "req-finished",
                        "token": psb_token,
                    }
                )
            ),
            content_type="application/json",
        )
        assert resp.status_code == 200
        mock_scrobble.assert_called_once_with("p1", submission=True)

    # 6. Navidrome down returns spoken German error instead of 500
    with patch.object(SubsonicClient, "get_random_songs", side_effect=SubsonicError("down")):
        resp = test_client.post(
            "/alexa",
            data=json.dumps(
                _alexa_envelope(
                    {
                        "type": "IntentRequest",
                        "requestId": "req-7",
                        "intent": {"name": "PlayAllIntent"},
                    }
                )
            ),
            content_type="application/json",
        )
    assert resp.status_code == 200
    assert "nicht erreichbar" in resp.get_json()["response"]["outputSpeech"]["ssml"]

    # 7. LAN-only /status and /barney dashboards, status JSON, and cover proxy
    for route in ("/status", "/barney"):
        html_resp = test_client.get(route)
        assert html_resp.status_code == 200
        assert b"Test Jukebox" in html_resp.data

    with (
        patch.object(
            SubsonicClient,
            "get_now_playing",
            return_value={
                "songId": "p1",
                "title": "It's A Sin",
                "artist": "Pet Shop Boys",
                "genre": "Synthpop",
                "duration": 299,
                "positionSec": 60,
                "coverArt": "mf-p1",
            },
        ),
        patch.object(
            SubsonicClient,
            "get_recently_played_songs",
            return_value=[
                {
                    "songId": "p2",
                    "title": "Go West",
                    "artist": "Pet Shop Boys",
                    "genre": "90's",
                    "coverArt": "mf-p2",
                    "played": "2026-12-21T08:00:00Z",
                    "playCount": 1,
                }
            ],
        ),
    ):
        st_resp = test_client.get("/status/api/status")
    assert st_resp.status_code == 200
    st_json = st_resp.get_json()
    assert st_json["nowPlaying"]["title"] == "It's A Sin"
    assert len(st_json["recentlyPlayed"]) == 1
    assert "super-secret-password" not in st_resp.get_data(as_text=True)

    with patch.object(
        SubsonicClient,
        "fetch_cover_art_bytes",
        return_value=(b"\xff\xd8\xff", "image/jpeg"),
    ):
        cov_resp = test_client.get("/status/cover/mf-p1")
    assert cov_resp.status_code == 200
    assert cov_resp.mimetype == "image/jpeg"


def test_signature_and_skill_id_rejection():
    strict_app = create_app(
        config_provider=lambda _u=None: TEST_CONFIG,
        verify_signature=True,
        verify_timestamp=True,
        run_startup_ping=False,
    )
    client = strict_app.test_client()
    resp = client.post(
        "/alexa",
        data=json.dumps(_alexa_envelope({"type": "LaunchRequest", "requestId": "r1"})),
        content_type="application/json",
    )
    assert resp.status_code == 400

    # Wrong skill_id is rejected even when signature verification is disabled
    app_id_only = create_app(
        config_provider=lambda _u=None: TEST_CONFIG,
        verify_signature=False,
        verify_timestamp=False,
        run_startup_ping=False,
    )
    resp2 = app_id_only.test_client().post(
        "/alexa",
        data=json.dumps(
            _alexa_envelope(
                {"type": "LaunchRequest", "requestId": "r2"},
                skill_id="amzn1.ask.skill.wrong-id",
            )
        ),
        content_type="application/json",
    )
    assert resp2.status_code == 400


def test_apl_genre_tiles_and_usage_sorting(tmp_path, monkeypatch):
    monkeypatch.setenv("GENRE_STATS_PATH", str(tmp_path / "genre_stats.json"))
    flask_app = create_app(
        config_provider=lambda _u=None: TEST_CONFIG,
        verify_signature=False,
        verify_timestamp=False,
        run_startup_ping=False,
    )
    tc = flask_app.test_client()

    # Static shuffle image is served
    shuf = tc.get("/static/shuffle.png")
    assert shuf.status_code == 200
    assert shuf.mimetype == "image/png"

    # Play "90's" twice so it sorts ahead of "80's" and "Rock"
    sample_songs = [Song(song_id="s1", title="Song 1", artist="Artist", genre="90's", cover_art="c1")]
    for i in range(2):
        with (
            patch.object(SubsonicClient, "get_genres", return_value=["80's", "90's", "Rock"]),
            patch.object(SubsonicClient, "get_random_songs", return_value=sample_songs),
        ):
            r = tc.post(
                "/alexa",
                data=json.dumps(
                    _alexa_envelope(
                        {
                            "type": "IntentRequest",
                            "requestId": f"g-{i}",
                            "intent": {"name": "PlayGenreIntent", "slots": {"genre": {"name": "genre", "value": "90's"}}},
                        }
                    )
                ),
                content_type="application/json",
            )
            assert r.status_code == 200

    # Launch with APL supported returns 4x2 tile grid with "Alles zufällig" first, then "90's"
    launch_env = _alexa_envelope({"type": "LaunchRequest", "requestId": "launch-apl"})
    launch_env["context"]["System"]["device"].setdefault("supportedInterfaces", {})["Alexa.Presentation.APL"] = {}
    cards = {
        "90's": {"cover_url": "https://music.example.com/c1", "bg": "#fafafa", "fg": "#0f172a"},
        "80's": {"cover_url": "", "bg": "#1e293b", "fg": "#ffffff"},
        "Rock": {"cover_url": "", "bg": "#1e293b", "fg": "#ffffff"},
    }
    with (
        patch.object(SubsonicClient, "get_genres", return_value=["80's", "90's", "Rock"]),
        patch.object(SubsonicClient, "get_genre_cards", return_value=cards),
    ):
        resp = tc.post("/alexa", data=json.dumps(launch_env), content_type="application/json")
    assert resp.status_code == 200
    directives = resp.get_json()["response"]["directives"]
    assert directives[0]["type"] == "Alexa.Presentation.APL.RenderDocument"
    doc_str = json.dumps(directives[0]["document"])
    assert "#45728b" in doc_str
    assert "Alles zuf\\u00e4llig" in doc_str
    assert doc_str.index("90's") < doc_str.index("80's")

    # Touching a genre tile triggers AudioPlayer.Play
    touch_env = _alexa_envelope(
        {
            "type": "Alexa.Presentation.APL.UserEvent",
            "requestId": "touch-1",
            "arguments": ["play_genre", "Rock"],
        }
    )
    with patch.object(SubsonicClient, "get_random_songs", return_value=sample_songs):
        tresp = tc.post("/alexa", data=json.dumps(touch_env), content_type="application/json")
    assert tresp.status_code == 200
    assert tresp.get_json()["response"]["directives"][0]["type"] == "AudioPlayer.Play"


def test_playlist_intents(monkeypatch):
    flask_app = create_app(
        config_provider=lambda _u=None: TEST_CONFIG,
        verify_signature=False,
        verify_timestamp=False,
        run_startup_ping=False,
    )
    tc = flask_app.test_client()
    playlists = [
        {"id": "pl-1", "name": "Party", "songCount": 2},
        {"id": "pl-2", "name": "Workout", "songCount": 5},
    ]
    sample_songs = [
        Song(song_id="s1", title="Song One", artist="Artist A"),
        Song(song_id="s2", title="Song Two", artist="Artist B"),
    ]

    suggest_env = _alexa_envelope(
        {
            "type": "IntentRequest",
            "requestId": "req-pl-suggest",
            "intent": {"name": "SuggestPlaylistsIntent", "slots": {}},
        }
    )
    with patch.object(SubsonicClient, "get_playlists", return_value=playlists):
        resp = tc.post("/alexa", data=json.dumps(suggest_env), content_type="application/json")
    assert resp.status_code == 200
    speech = resp.get_json()["response"]["outputSpeech"]["ssml"]
    assert "Party" in speech and "Workout" in speech

    play_env = _alexa_envelope(
        {
            "type": "IntentRequest",
            "requestId": "req-pl-play",
            "intent": {
                "name": "PlayPlaylistIntent",
                "slots": {"playlist": {"name": "playlist", "value": "Party zufällig"}},
            },
        }
    )
    with (
        patch.object(SubsonicClient, "get_playlists", return_value=playlists),
        patch.object(SubsonicClient, "get_playlist_songs", return_value=sample_songs),
    ):
        presp = tc.post("/alexa", data=json.dumps(play_env), content_type="application/json")
    assert presp.status_code == 200
    pjson = presp.get_json()["response"]
    assert "Party" in pjson["outputSpeech"]["ssml"]
    assert pjson["directives"][0]["type"] == "AudioPlayer.Play"
