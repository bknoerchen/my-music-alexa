"""Flask + Alexa Skills Kit webservice endpoint for My Music."""

from __future__ import annotations

import logging
import os
import random
import threading
from typing import Callable

from ask_sdk_core.dispatch_components import (
    AbstractExceptionHandler,
    AbstractRequestHandler,
)
from ask_sdk_core.handler_input import HandlerInput
from ask_sdk_core.skill_builder import SkillBuilder
from ask_sdk_core.utils import (
    get_simple_slot_values,
    get_slot_value_v2,
    is_intent_name,
    is_request_type,
)
from ask_sdk_model import Response
from ask_sdk_model.interfaces.alexa.presentation.apl import RenderDocumentDirective
from ask_sdk_model.interfaces.audioplayer import (
    AudioItem,
    AudioItemMetadata,
    PlayBehavior,
    PlayDirective,
    StopDirective,
    Stream,
)
from ask_sdk_model.interfaces.display import Image, ImageInstance
from ask_sdk_webservice_support.webservice_handler import WebserviceSkillHandler
from flask import Flask, Response as FlaskResponse, jsonify, request

from apl import build_genre_menu_apl, supports_apl
from config import ConfigError, UserConfig, get_user_config
from genre_stats import record_genre_play, sort_genres_by_usage
from genres import load_genre_aliases, match_genre
from queue_manager import QueueManager, QueueMode, parse_token
from status_page import render_dashboard_html
from subsonic import Song, SubsonicClient, SubsonicError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

RANDOM_QUEUE_SIZE = 50


def _get_slot_text(handler_input: HandlerInput, slot_name: str) -> str:
    slot_value = get_slot_value_v2(handler_input, slot_name)
    if slot_value is not None:
        simple_values = get_simple_slot_values(slot_value)
        if simple_values and simple_values[0].value:
            return simple_values[0].value.strip()
    try:
        slots = handler_input.request_envelope.request.intent.slots or {}
        slot = slots.get(slot_name)
        if slot and slot.value:
            return str(slot.value).strip()
    except AttributeError:
        pass
    return ""


def _get_device_id(handler_input: HandlerInput) -> str | None:
    try:
        return handler_input.request_envelope.context.system.device.device_id
    except AttributeError:
        return None


def _get_user_id(handler_input: HandlerInput) -> str | None:
    try:
        return handler_input.request_envelope.context.system.user.user_id
    except AttributeError:
        return None


def _build_play_directive(
    client: SubsonicClient,
    song: Song,
    token: str,
    play_behavior: PlayBehavior = PlayBehavior.REPLACE_ALL,
    offset_in_milliseconds: int = 0,
    expected_previous_token: str | None = None,
) -> PlayDirective:
    stream = Stream(
        token=token,
        url=client.build_stream_url(song.song_id),
        offset_in_milliseconds=max(0, int(offset_in_milliseconds or 0)),
        expected_previous_token=expected_previous_token,
    )
    art = None
    if song.cover_art:
        cover_url = client.build_cover_art_url(song.cover_art, size=600)
        art = Image(
            content_description=f"{song.artist} - {song.title}",
            sources=[ImageInstance(url=cover_url)],
        )
    metadata = AudioItemMetadata(
        title=song.title,
        subtitle=song.artist,
        art=art,
    )
    return PlayDirective(
        play_behavior=play_behavior,
        audio_item=AudioItem(stream=stream, metadata=metadata),
    )


def _client_factory(config_provider: Callable[[str | None], UserConfig]):
    """Cache SubsonicClient per UserConfig so the 10-minute genre cache persists."""
    clients: dict[tuple[str, str, str], SubsonicClient] = {}

    def get_client(user_id: str | None = None) -> SubsonicClient:
        cfg = config_provider(user_id)
        cache_key = (cfg.navidrome_internal_url, cfg.navidrome_public_url, cfg.navidrome_user)
        client = clients.get(cache_key)
        if client is None:
            client = SubsonicClient(cfg)
            clients[cache_key] = client
        return client

    return get_client


def build_skill(
    config_provider: Callable[[str | None], UserConfig] = get_user_config,
    queue_manager: QueueManager | None = None,
    skill_id: str | None = None,
    display_name: str = "My Music",
    genre_aliases: dict[str, str] | None = None,
):
    """Assemble the Alexa Skill with all request and exception handlers."""
    qm = queue_manager or QueueManager()
    get_client = _client_factory(config_provider)
    active_aliases = genre_aliases if genre_aliases is not None else load_genre_aliases()

    def make_refill_fn(client: SubsonicClient):
        def refill(mode: QueueMode, genre: str | None) -> list[Song]:
            if mode == "genre" and genre:
                return client.get_random_songs(size=RANDOM_QUEUE_SIZE, genre=genre)
            if mode == "all":
                return client.get_random_songs(size=RANDOM_QUEUE_SIZE)
            return []

        return refill

    def _start_genre_playback(handler_input: HandlerInput, client: SubsonicClient, genre_name: str, uid: str | None) -> Response:
        try:
            songs = client.get_random_songs(size=RANDOM_QUEUE_SIZE, genre=genre_name)
        except SubsonicError:
            return (
                handler_input.response_builder.speak(
                    "Beim Laden der Lieder vom Musikserver ist ein Fehler aufgetreten."
                )
                .set_should_end_session(True)
                .response
            )
        if not songs:
            return (
                handler_input.response_builder.speak(
                    f"Im Genre {genre_name} habe ich keine Lieder gefunden."
                )
                .ask("Welches andere Genre soll ich abspielen?")
                .response
            )
        record_genre_play(uid, genre_name)
        device_id = _get_device_id(handler_input)
        first_song, token = qm.start_queue(device_id, songs, mode="genre", genre=genre_name)
        logger.info(
            "Playing genre=%r count=%d first_id=%s first_title=%r",
            genre_name,
            len(songs),
            first_song.song_id,
            first_song.title,
        )
        return (
            handler_input.response_builder.speak(
                f"Ich spiele zufällige Lieder aus {genre_name}."
            )
            .add_directive(_build_play_directive(client, first_song, token))
            .set_should_end_session(True)
            .response
        )

    def _start_random_playback(handler_input: HandlerInput, client: SubsonicClient) -> Response:
        try:
            songs = client.get_random_songs(size=RANDOM_QUEUE_SIZE)
        except SubsonicError:
            return (
                handler_input.response_builder.speak(
                    "Der Musikserver ist gerade nicht erreichbar. Bitte versuche es später noch einmal."
                )
                .set_should_end_session(True)
                .response
            )
        if not songs:
            return (
                handler_input.response_builder.speak(
                    "In deiner Musiksammlung wurden keine Lieder gefunden."
                )
                .set_should_end_session(True)
                .response
            )
        device_id = _get_device_id(handler_input)
        first_song, token = qm.start_queue(device_id, songs, mode="all")
        logger.info(
            "Playing all random count=%d first_id=%s first_title=%r",
            len(songs),
            first_song.song_id,
            first_song.title,
        )
        return (
            handler_input.response_builder.speak(
                "Ich spiele zufällige Lieder aus deiner Musiksammlung."
            )
            .add_directive(_build_play_directive(client, first_song, token))
            .set_should_end_session(True)
            .response
        )

    class LaunchRequestHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_request_type("LaunchRequest")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            speech = (
                f"Willkommen bei {display_name}! "
                "Du kannst zum Beispiel sagen: Spiele ein Lied, "
                "spiele das Genre Rock, spiele eine Playlist, "
                "frage welche Playlists es gibt, oder spiele alles zufällig."
            )
            reprompt = "Welches Lied, welches Genre oder welche Playlist soll ich abspielen?"
            rb = handler_input.response_builder.speak(speech).ask(reprompt)
            if supports_apl(handler_input):
                uid = _get_user_id(handler_input)
                try:
                    client = get_client(uid)
                    genres = client.get_genres()
                    ordered = sort_genres_by_usage(uid, genres)
                    cards = client.get_genre_cards(ordered)
                    static_base = os.environ.get("PUBLIC_STATIC_URL", "https://barney-music.duckdns.org/static").rstrip("/")
                    doc = build_genre_menu_apl(
                        ordered_genres=ordered,
                        cards=cards,
                        shuffle_url=f"{static_base}/shuffle.png",
                        bg_url=f"{static_base}/bg.jpg",
                        display_name=display_name,
                    )
                    rb.add_directive(RenderDocumentDirective(token="my-music-genres", document=doc))
                except (ConfigError, SubsonicError):
                    logger.warning("Could not load APL genre cards on launch")
            return rb.response

    class PlaySongIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("PlaySongIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            query = _get_slot_text(handler_input, "song")
            if not query:
                return (
                    handler_input.response_builder.speak(
                        "Welches Lied soll ich abspielen?"
                    )
                    .ask("Sag zum Beispiel: Spiele Bohemian Rhapsody.")
                    .response
                )

            client = get_client(_get_user_id(handler_input))
            try:
                # 1. If the spoken phrase is an exact genre or alias (e.g. "spiele Achtziger",
                #    "spiele Synthiepop", "spiele Rock"), play a shuffled genre queue.
                available_genres = client.get_genres()
                matched_genre = match_genre(
                    query,
                    available_genres,
                    exact_only=True,
                    aliases=active_aliases,
                )
                if matched_genre:
                    genre_songs = client.get_random_songs(
                        size=RANDOM_QUEUE_SIZE, genre=matched_genre
                    )
                    if genre_songs:
                        device_id = _get_device_id(handler_input)
                        first_song, token = qm.start_queue(
                            device_id, genre_songs, mode="genre", genre=matched_genre
                        )
                        logger.info(
                            "Playing genre (via PlaySongIntent) genre=%r count=%d first_id=%s first_title=%r",
                            matched_genre,
                            len(genre_songs),
                            first_song.song_id,
                            first_song.title,
                        )
                        return (
                            handler_input.response_builder.speak(
                                f"Ich spiele zufällige Lieder aus {matched_genre}."
                            )
                            .add_directive(_build_play_directive(client, first_song, token))
                            .set_should_end_session(True)
                            .response
                        )

                # 2. If the spoken phrase is clearly a band/artist name with multiple
                #    tracks (e.g. "spiele Pet Shop Boys"), play all their songs shuffled.
                artist_match = client.search_strong_artist_songs(query)
            except SubsonicError:
                return (
                    handler_input.response_builder.speak(
                        "Der Musikserver ist gerade nicht erreichbar. Bitte versuche es später noch einmal."
                    )
                    .set_should_end_session(True)
                    .response
                )

            if artist_match:
                artist_name, artist_songs = artist_match
                device_id = _get_device_id(handler_input)
                first_song, token = qm.start_queue(
                    device_id, artist_songs, mode="artist"
                )
                logger.info(
                    "Playing artist (via PlaySongIntent) artist=%r count=%d first_id=%s first_title=%r",
                    artist_name,
                    len(artist_songs),
                    first_song.song_id,
                    first_song.title,
                )
                return (
                    handler_input.response_builder.speak(
                        f"Ich spiele zufällige Lieder von {artist_name}."
                    )
                    .add_directive(_build_play_directive(client, first_song, token))
                    .set_should_end_session(True)
                    .response
                )

            try:
                song = client.search_song_fuzzy(query)
            except SubsonicError:
                return (
                    handler_input.response_builder.speak(
                        "Der Musikserver ist gerade nicht erreichbar. Bitte versuche es später noch einmal."
                    )
                    .set_should_end_session(True)
                    .response
                )

            if not song:
                logger.info("Unmatched song query=%r", query)
                return (
                    handler_input.response_builder.speak(
                        f"Ich habe {query} nicht gefunden."
                    )
                    .ask("Möchtest du nach einem anderen Lied suchen?")
                    .response
                )

            device_id = _get_device_id(handler_input)
            started_song, token = qm.start_queue(device_id, [song], mode="single")
            logger.info(
                "Playing single song id=%s title=%r", started_song.song_id, started_song.title
            )
            return (
                handler_input.response_builder.speak(
                    f"Ich spiele {started_song.title} von {started_song.artist}."
                )
                .add_directive(_build_play_directive(client, started_song, token))
                .set_should_end_session(True)
                .response
            )

    class PlayGenreIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("PlayGenreIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            spoken = _get_slot_text(handler_input, "genre")
            if not spoken:
                return (
                    handler_input.response_builder.speak(
                        "Welches Genre soll ich abspielen?"
                    )
                    .ask("Sag zum Beispiel: Spiele das Genre Rock.")
                    .response
                )

            client = get_client(_get_user_id(handler_input))
            try:
                available_genres = client.get_genres()
            except SubsonicError:
                return (
                    handler_input.response_builder.speak(
                        "Der Musikserver ist gerade nicht erreichbar. Bitte versuche es später noch einmal."
                    )
                    .set_should_end_session(True)
                    .response
                )

            matched = match_genre(spoken, available_genres, aliases=active_aliases)
            if not matched:
                logger.info("Unmatched genre spoken=%r", spoken)
                sample = ""
                if available_genres:
                    picks = random.sample(
                        available_genres, min(4, len(available_genres))
                    )
                    sample = f" Verfügbar sind zum Beispiel {', '.join(picks)}."
                return (
                    handler_input.response_builder.speak(
                        f"Das Genre {spoken} gibt es nicht.{sample}"
                    )
                    .ask("Welches Genre möchtest du stattdessen hören?")
                    .response
                )

            uid = _get_user_id(handler_input)
            return _start_genre_playback(handler_input, client, matched, uid)

    class PlayArtistIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("PlayArtistIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            spoken = _get_slot_text(handler_input, "artist")
            if not spoken:
                return (
                    handler_input.response_builder.speak(
                        "Von welchem Künstler oder welcher Band soll ich Musik abspielen?"
                    )
                    .ask("Sag zum Beispiel: Spiele Lieder von Queen.")
                    .response
                )

            client = get_client(_get_user_id(handler_input))
            try:
                match = client.search_artist_songs(spoken)
            except SubsonicError:
                return (
                    handler_input.response_builder.speak(
                        "Der Musikserver ist gerade nicht erreichbar. Bitte versuche es später noch einmal."
                    )
                    .set_should_end_session(True)
                    .response
                )

            if not match:
                logger.info("Unmatched artist spoken=%r", spoken)
                return (
                    handler_input.response_builder.speak(
                        f"Ich habe keine Lieder von {spoken} gefunden."
                    )
                    .ask("Nach welchem anderen Künstler soll ich suchen?")
                    .response
                )

            artist_name, songs = match
            device_id = _get_device_id(handler_input)
            first_song, token = qm.start_queue(device_id, songs, mode="artist")
            logger.info(
                "Playing artist=%r count=%d first_id=%s first_title=%r",
                artist_name,
                len(songs),
                first_song.song_id,
                first_song.title,
            )
            if len(songs) == 1:
                speech = f"Ich spiele {first_song.title} von {first_song.artist}."
            else:
                speech = f"Ich spiele zufällige Lieder von {artist_name}."
            return (
                handler_input.response_builder.speak(speech)
                .add_directive(_build_play_directive(client, first_song, token))
                .set_should_end_session(True)
                .response
            )

    class PlayAllIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("PlayAllIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            client = get_client(_get_user_id(handler_input))
            return _start_random_playback(handler_input, client)

    class PauseAndStopIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return (
                is_intent_name("AMAZON.PauseIntent")(handler_input)
                or is_intent_name("AMAZON.StopIntent")(handler_input)
                or is_intent_name("AMAZON.CancelIntent")(handler_input)
                or is_request_type("PlaybackController.PauseCommandIssued")(handler_input)
            )

        def handle(self, handler_input: HandlerInput) -> Response:
            return (
                handler_input.response_builder.add_directive(StopDirective())
                .set_should_end_session(True)
                .response
            )

    class ResumeIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return (
                is_intent_name("AMAZON.ResumeIntent")(handler_input)
                or is_request_type("PlaybackController.PlayCommandIssued")(handler_input)
            )

        def handle(self, handler_input: HandlerInput) -> Response:
            audio_player = getattr(
                handler_input.request_envelope.context, "audio_player", None
            )
            offset_ms = getattr(audio_player, "offset_in_milliseconds", 0) or 0
            context_token = getattr(audio_player, "token", None)

            device_id = _get_device_id(handler_input)
            current = qm.get_current(device_id, context_token)
            if not current:
                if is_request_type("PlaybackController.PlayCommandIssued")(handler_input):
                    return handler_input.response_builder.response
                return (
                    handler_input.response_builder.speak(
                        "Es läuft gerade keine Warteschlange. Sag zum Beispiel: Spiele alles zufällig."
                    )
                    .ask("Was soll ich abspielen?")
                    .response
                )

            song, token = current
            client = get_client(_get_user_id(handler_input))
            duration_ms = (getattr(song, "duration", 0) or 0) * 1000
            if duration_ms > 0 and (duration_ms - offset_ms) < 15000:
                nxt = qm.advance(device_id, context_token)
                if nxt:
                    next_song, next_token = nxt
                    logger.info(
                        "Resuming near end of song id=%s (remaining=%dms); advancing to id=%s title=%r",
                        song.song_id,
                        duration_ms - offset_ms,
                        next_song.song_id,
                        next_song.title,
                    )
                    return (
                        handler_input.response_builder.add_directive(
                            _build_play_directive(
                                client,
                                next_song,
                                next_token,
                                offset_in_milliseconds=0,
                            )
                        )
                        .set_should_end_session(True)
                        .response
                    )
            logger.info(
                "Resuming song id=%s title=%r offset_ms=%d",
                song.song_id,
                song.title,
                offset_ms,
            )
            return (
                handler_input.response_builder.add_directive(
                    _build_play_directive(
                        client,
                        song,
                        token,
                        offset_in_milliseconds=offset_ms,
                    )
                )
                .set_should_end_session(True)
                .response
            )

    class NextIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return (
                is_intent_name("AMAZON.NextIntent")(handler_input)
                or is_request_type("PlaybackController.NextCommandIssued")(handler_input)
            )

        def handle(self, handler_input: HandlerInput) -> Response:
            is_controller = is_request_type("PlaybackController.NextCommandIssued")(
                handler_input
            )
            client = get_client(_get_user_id(handler_input))
            device_id = _get_device_id(handler_input)

            try:
                next_item = qm.advance_next(device_id, make_refill_fn(client))
            except SubsonicError:
                if is_controller:
                    return handler_input.response_builder.response
                return (
                    handler_input.response_builder.speak(
                        "Der Musikserver ist gerade nicht erreichbar."
                    )
                    .set_should_end_session(True)
                    .response
                )

            if not next_item:
                if is_controller:
                    return handler_input.response_builder.response
                return (
                    handler_input.response_builder.speak(
                        "Es gibt kein nächstes Lied in der Warteschlange."
                    )
                    .set_should_end_session(True)
                    .response
                )

            song, token = next_item
            logger.info("Skipping to next song id=%s title=%r", song.song_id, song.title)
            return (
                handler_input.response_builder.add_directive(
                    _build_play_directive(client, song, token)
                )
                .set_should_end_session(True)
                .response
            )

    class PreviousIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return (
                is_intent_name("AMAZON.PreviousIntent")(handler_input)
                or is_request_type("PlaybackController.PreviousCommandIssued")(
                    handler_input
                )
            )

        def handle(self, handler_input: HandlerInput) -> Response:
            is_controller = is_request_type("PlaybackController.PreviousCommandIssued")(
                handler_input
            )
            device_id = _get_device_id(handler_input)
            prev_item = qm.go_previous(device_id)
            if not prev_item:
                if is_controller:
                    return handler_input.response_builder.response
                return (
                    handler_input.response_builder.speak(
                        "Du bist bereits am Anfang der Warteschlange."
                    )
                    .set_should_end_session(True)
                    .response
                )

            song, token = prev_item
            client = get_client(_get_user_id(handler_input))
            logger.info("Skipping to previous song id=%s title=%r", song.song_id, song.title)
            return (
                handler_input.response_builder.add_directive(
                    _build_play_directive(client, song, token)
                )
                .set_should_end_session(True)
                .response
            )

    class HelpIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("AMAZON.HelpIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            logger.info("FallbackIntent triggered")
            speech = (
                "Du kannst sagen: Spiele ein Lied, zum Beispiel spiele Thunderstruck. "
                "Oder: Spiele Lieder von Queen, spiele das Genre Rock, spiele die Playlist Party, "
                "frage welche Playlists es gibt, oder spiele alles zufällig. "
                "Während der Wiedergabe funktionieren Pause, Weiter, Nächstes, Vorheriges und Stop."
            )
            return (
                handler_input.response_builder.speak(speech)
                .ask("Was soll ich abspielen?")
                .response
            )

    class FallbackIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("AMAZON.FallbackIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            logger.info("FallbackIntent triggered")
            speech = (
                "Das habe ich nicht verstanden. "
                "Sag zum Beispiel: Spiele das Genre Rock, oder spiele alles zufällig."
            )
            return (
                handler_input.response_builder.speak(speech)
                .ask("Was soll ich abspielen?")
                .response
            )

    class PlaybackStartedHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_request_type("AudioPlayer.PlaybackStarted")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            token = getattr(handler_input.request_envelope.request, "token", None)
            device_id = _get_device_id(handler_input)
            logger.info("AudioPlayer.PlaybackStarted token=%s", token)
            qm.sync_started(device_id, token)
            parsed = parse_token(token)
            if parsed:
                _, _, song_id = parsed
                try:
                    client = get_client(_get_user_id(handler_input))
                    client.scrobble(song_id, submission=False)
                except SubsonicError:
                    logger.warning("Now-playing scrobble failed for song_id=%s", song_id)
            return handler_input.response_builder.response

    class PlaybackFinishedHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_request_type("AudioPlayer.PlaybackFinished")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            token = getattr(handler_input.request_envelope.request, "token", None)
            logger.info("AudioPlayer.PlaybackFinished token=%s", token)
            parsed = parse_token(token)
            if parsed:
                _, _, song_id = parsed
                try:
                    client = get_client(_get_user_id(handler_input))
                    client.scrobble(song_id, submission=True)
                except SubsonicError:
                    logger.warning("Finished scrobble failed for song_id=%s", song_id)
            return handler_input.response_builder.response

    class PlaybackNearlyFinishedHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_request_type("AudioPlayer.PlaybackNearlyFinished")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            current_token = getattr(
                handler_input.request_envelope.request, "token", None
            )
            if not current_token:
                ap = getattr(handler_input.request_envelope.context, "audio_player", None)
                current_token = getattr(ap, "token", None)
            client = get_client(_get_user_id(handler_input))
            device_id = _get_device_id(handler_input)
            logger.info("AudioPlayer.PlaybackNearlyFinished token=%s", current_token)
            try:
                enqueued = qm.prepare_enqueue_next(
                    device_id, current_token, make_refill_fn(client)
                )
            except SubsonicError:
                logger.warning("Failed to refill queue during PlaybackNearlyFinished")
                return handler_input.response_builder.response

            if not enqueued:
                logger.info(
                    "PlaybackNearlyFinished: nothing to enqueue for token=%s",
                    current_token,
                )
                return handler_input.response_builder.response

            next_song, next_token, expected_prev = enqueued
            logger.info(
                "Enqueuing next song id=%s title=%r",
                next_song.song_id,
                next_song.title,
            )
            return handler_input.response_builder.add_directive(
                _build_play_directive(
                    client,
                    next_song,
                    next_token,
                    play_behavior=PlayBehavior.ENQUEUE,
                    expected_previous_token=expected_prev,
                )
            ).response

    class PlaybackFailedHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_request_type("AudioPlayer.PlaybackFailed")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            req = handler_input.request_envelope.request
            error = getattr(req, "error", None)
            err_type = getattr(error, "type", "unknown")
            err_msg = getattr(error, "message", "")
            token = getattr(req, "token", "")
            logger.error(
                "AudioPlayer PlaybackFailed token=%s type=%s message=%s",
                token,
                err_type,
                err_msg,
            )
            return handler_input.response_builder.response

    class EmptyAudioAndSessionHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return (
                is_request_type("AudioPlayer.PlaybackStopped")(handler_input)
                or is_request_type("SessionEndedRequest")(handler_input)
                or is_request_type("System.ExceptionEncountered")(handler_input)
            )

        def handle(self, handler_input: HandlerInput) -> Response:
            req_type = getattr(handler_input.request_envelope.request, "object_type", "unknown")
            if is_request_type("System.ExceptionEncountered")(handler_input):
                req = handler_input.request_envelope.request
                err = getattr(req, "error", None)
                logger.error(
                    "System.ExceptionEncountered type=%s message=%s",
                    getattr(err, "type", "unknown"),
                    getattr(err, "message", ""),
                )
            else:
                logger.info("Handled lifecycle event type=%s", req_type)
            return handler_input.response_builder.response

    class GlobalExceptionHandler(AbstractExceptionHandler):
        def can_handle(self, handler_input: HandlerInput, exception: Exception) -> bool:
            return True

        def handle(self, handler_input: HandlerInput, exception: Exception) -> Response:
            logger.error(
                "Unhandled skill exception (%s): %s",
                type(exception).__name__,
                str(exception),
            )
            req_type = getattr(handler_input.request_envelope.request, "object_type", "")
            if req_type.startswith("AudioPlayer.") or req_type.startswith("System."):
                return handler_input.response_builder.response
            return (
                handler_input.response_builder.speak(
                    "Entschuldigung, es ist ein Fehler beim Zugriff auf deinen Musikserver aufgetreten."
                )
                .set_should_end_session(True)
                .response
            )

    class SuggestGenresIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("SuggestGenresIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            client = get_client(_get_user_id(handler_input))
            genres = [g for g in client.get_genres() if isinstance(g, str) and g]
            if not genres:
                return (
                    handler_input.response_builder.speak(
                        "Ich konnte gerade keine Genres in Navidrome finden."
                    )
                    .ask("Was soll ich abspielen?")
                    .response
                )
            sample = random.sample(genres, min(3, len(genres)))
            if len(sample) == 1:
                spoken = sample[0]
            else:
                spoken = f"{', '.join(sample[:-1])} oder {sample[-1]}"
            return (
                handler_input.response_builder.speak(
                    f"Wie wäre es mit {spoken}? Sag einfach, was ich spielen soll."
                )
                .ask("Welches Genre soll ich spielen?")
                .response
            )

    class SuggestPlaylistsIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("SuggestPlaylistsIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            client = get_client(_get_user_id(handler_input))
            try:
                playlists = client.get_playlists()
            except SubsonicError:
                return (
                    handler_input.response_builder.speak(
                        "Beim Laden der Playlists vom Musikserver ist ein Fehler aufgetreten."
                    )
                    .set_should_end_session(True)
                    .response
                )
            if not playlists:
                return (
                    handler_input.response_builder.speak(
                        "Du hast aktuell noch keine Playlists in Navidrome."
                    )
                    .ask("Was soll ich abspielen?")
                    .response
                )
            names = [str(p["name"]) for p in playlists[:6]]
            if len(names) == 1:
                spoken = names[0]
            else:
                spoken = f"{', '.join(names[:-1])} und {names[-1]}"
            total = len(playlists)
            prefix = f"Du hast {total} Playlists: " if total <= 6 else f"Du hast {total} Playlists, zum Beispiel "
            return (
                handler_input.response_builder.speak(
                    f"{prefix}{spoken}. Welche soll ich abspielen?"
                )
                .ask("Welche Playlist soll ich spielen?")
                .response
            )

    class PlayPlaylistIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("PlayPlaylistIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            raw_query = _get_slot_text(handler_input, "playlist")
            if not raw_query:
                return (
                    handler_input.response_builder.speak(
                        "Welche Playlist soll ich abspielen?"
                    )
                    .ask("Sag zum Beispiel: Spiele Playlist Party.")
                    .response
                )
            shuffled = False
            query = raw_query.strip()
            for suffix in ("zufällig", "random", "gemischt"):
                if query.casefold().endswith(suffix):
                    query = query[: -len(suffix)].strip()
                    shuffled = True
                    break
            client = get_client(_get_user_id(handler_input))
            try:
                pl = client.find_playlist(query)
                if not pl:
                    return (
                        handler_input.response_builder.speak(
                            f"Ich habe keine Playlist namens {query} gefunden."
                        )
                        .ask("Welche andere Playlist soll ich abspielen?")
                        .response
                    )
                songs = client.get_playlist_songs(str(pl["id"]))
            except SubsonicError:
                return (
                    handler_input.response_builder.speak(
                        "Beim Laden der Playlist vom Musikserver ist ein Fehler aufgetreten."
                    )
                    .set_should_end_session(True)
                    .response
                )
            if not songs:
                return (
                    handler_input.response_builder.speak(
                        f"Die Playlist {pl['name']} ist leer."
                    )
                    .ask("Was soll ich stattdessen abspielen?")
                    .response
                )
            if shuffled:
                random.shuffle(songs)
            device_id = _get_device_id(handler_input)
            first_song, token = qm.start_queue(device_id, songs, mode="playlist")
            logger.info(
                "Playing playlist=%r shuffled=%s count=%d first_id=%s",
                pl["name"],
                shuffled,
                len(songs),
                first_song.song_id,
            )
            adj = "zufällig" if shuffled else ""
            speech = (
                f"Ich spiele die Playlist {pl['name']} {adj}.".replace("  ", " ").replace(" .", ".")
            )
            return (
                handler_input.response_builder.speak(speech)
                .add_directive(_build_play_directive(client, first_song, token))
                .set_should_end_session(True)
                .response
            )

    class CurrentSongIntentHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_intent_name("CurrentSongIntent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            audio_player = getattr(
                handler_input.request_envelope.context, "audio_player", None
            )
            context_token = getattr(audio_player, "token", None)
            device_id = _get_device_id(handler_input)
            current = qm.get_current(device_id, context_token)
            if not current:
                return (
                    handler_input.response_builder.speak(
                        "Es läuft gerade kein Lied."
                    )
                    .ask("Was soll ich abspielen?")
                    .response
                )
            song, _ = current
            year_part = f" aus dem Jahr {song.year}" if getattr(song, "year", None) else ""
            return (
                handler_input.response_builder.speak(
                    f"Das ist {song.title} von {song.artist}{year_part}."
                )
                .set_should_end_session(True)
                .response
            )

    class AplUserEventHandler(AbstractRequestHandler):
        def can_handle(self, handler_input: HandlerInput) -> bool:
            return is_request_type("Alexa.Presentation.APL.UserEvent")(handler_input)

        def handle(self, handler_input: HandlerInput) -> Response:
            args = list(getattr(handler_input.request_envelope.request, "arguments", None) or [])
            action = str(args[0]) if args else ""
            uid = _get_user_id(handler_input)
            client = get_client(uid)
            if action == "play_random":
                return _start_random_playback(handler_input, client)
            if action == "play_genre" and len(args) >= 2:
                return _start_genre_playback(handler_input, client, str(args[1]), uid)
            return (
                handler_input.response_builder.speak("Welches Genre soll ich spielen?")
                .ask("Welches Genre soll ich abspielen?")
                .response
            )

    sb = SkillBuilder()
    sb.add_request_handler(LaunchRequestHandler())
    sb.add_request_handler(AplUserEventHandler())
    sb.add_request_handler(PlaySongIntentHandler())
    sb.add_request_handler(PlayGenreIntentHandler())
    sb.add_request_handler(PlayArtistIntentHandler())
    sb.add_request_handler(PlayAllIntentHandler())
    sb.add_request_handler(SuggestGenresIntentHandler())
    sb.add_request_handler(SuggestPlaylistsIntentHandler())
    sb.add_request_handler(PlayPlaylistIntentHandler())
    sb.add_request_handler(CurrentSongIntentHandler())
    sb.add_request_handler(PauseAndStopIntentHandler())
    sb.add_request_handler(ResumeIntentHandler())
    sb.add_request_handler(NextIntentHandler())
    sb.add_request_handler(PreviousIntentHandler())
    sb.add_request_handler(HelpIntentHandler())
    sb.add_request_handler(FallbackIntentHandler())
    sb.add_request_handler(PlaybackStartedHandler())
    sb.add_request_handler(PlaybackFinishedHandler())
    sb.add_request_handler(PlaybackNearlyFinishedHandler())
    sb.add_request_handler(PlaybackFailedHandler())
    sb.add_request_handler(EmptyAudioAndSessionHandler())
    sb.add_exception_handler(GlobalExceptionHandler())

    if skill_id:
        sb.skill_id = skill_id

    return sb.create()


def create_app(
    config_provider: Callable[[str | None], UserConfig] = get_user_config,
    verify_signature: bool = True,
    verify_timestamp: bool = True,
    run_startup_ping: bool = True,
) -> Flask:
    """Create and configure the Flask WSGI application."""
    flask_app = Flask(__name__, static_folder="static", static_url_path="/static")

    skill_id: str | None = None
    display_name = "My Music"
    genre_aliases = load_genre_aliases()
    try:
        startup_cfg = config_provider(None)
        skill_id = startup_cfg.skill_id
        display_name = startup_cfg.skill_display_name
        genre_aliases = load_genre_aliases(startup_cfg.genre_aliases_file)
        if run_startup_ping:
            try:
                SubsonicClient(startup_cfg).ping()
                logger.info("Navidrome startup ping succeeded")
            except SubsonicError:
                logger.warning("Navidrome startup ping failed (will retry on requests)")
    except ConfigError as exc:
        logger.warning("Startup configuration incomplete: %s", exc)

    qm = QueueManager()
    get_client = _client_factory(config_provider)
    if run_startup_ping:
        def _warmup() -> None:
            try:
                c = get_client(None)
                genres = c.get_genres()
                c.get_genre_cards(sort_genres_by_usage(None, genres))
            except (ConfigError, SubsonicError):
                pass

        threading.Thread(target=_warmup, daemon=True).start()
    skill = build_skill(
        config_provider=config_provider,
        queue_manager=qm,
        skill_id=skill_id,
        display_name=display_name,
        genre_aliases=genre_aliases,
    )
    webservice_handler = WebserviceSkillHandler(
        skill=skill,
        verify_signature=verify_signature,
        verify_timestamp=verify_timestamp,
    )

    @flask_app.route("/alexa", methods=["POST"])
    def alexa_endpoint():
        raw_body = request.get_data(as_text=True)
        headers = dict(request.headers)
        try:
            response_payload = webservice_handler.verify_request_and_dispatch(
                http_request_headers=headers,
                http_request_body=raw_body,
            )
        except Exception as exc:
            # VerificationException (invalid signature / timestamp / skill_id) -> HTTP 400
            logger.warning("Rejected Alexa request: %s", type(exc).__name__)
            return jsonify({"error": "Invalid Alexa request"}), 400
        return jsonify(response_payload)

    @flask_app.route("/status", methods=["GET"])
    @flask_app.route("/status/", methods=["GET"])
    def status_dashboard():
        return FlaskResponse(
            render_dashboard_html(display_name=display_name, base_path="/status"),
            mimetype="text/html",
        )

    @flask_app.route("/barney", methods=["GET"])
    @flask_app.route("/barney/", methods=["GET"])
    def barney_dashboard():
        return FlaskResponse(
            render_dashboard_html(display_name=display_name, base_path="/barney"),
            mimetype="text/html",
        )

    @flask_app.route("/status/api/status", methods=["GET"])
    @flask_app.route("/barney/api/status", methods=["GET"])
    def barney_status():
        queue_snap = qm.get_status_snapshot(up_next_limit=10)
        now_playing = None
        recently_played: list[dict] = []
        try:
            client = get_client(None)
            now_playing = client.get_now_playing()
            recently_played = client.get_recently_played_songs(limit=20)
        except (ConfigError, SubsonicError):
            logger.warning("Status page could not query Navidrome")
        return jsonify(
            {
                "nowPlaying": now_playing,
                "queue": {
                    "mode": queue_snap["mode"],
                    "genre": queue_snap["genre"],
                },
                "upNext": queue_snap["upNext"],
                "recentlyPlayed": recently_played,
            }
        )

    @flask_app.route("/status/cover/<path:cover_id>", methods=["GET"])
    @flask_app.route("/barney/cover/<path:cover_id>", methods=["GET"])
    def barney_cover(cover_id: str):
        try:
            client = get_client(None)
            data, content_type = client.fetch_cover_art_bytes(cover_id, size=300)
        except (ConfigError, SubsonicError):
            return jsonify({"error": "Cover not found"}), 404
        resp = FlaskResponse(data, mimetype=content_type)
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @flask_app.route("/health", methods=["GET"])
    def health():
        return jsonify({"status": "ok"})

    return flask_app


app = create_app()
