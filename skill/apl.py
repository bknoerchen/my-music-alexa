"""Echo Show / Echo Spot APL document builder for My Music genre selection."""

from __future__ import annotations

from typing import Any

from ask_sdk_core.handler_input import HandlerInput


def supports_apl(handler_input: HandlerInput) -> bool:
    """Return True if the requesting Alexa device supports Alexa.Presentation.APL."""
    try:
        supported = handler_input.request_envelope.context.system.device.supported_interfaces
        return getattr(supported, "alexa_presentation_apl", None) is not None
    except AttributeError:
        return False


def _make_tile(
    label: str,
    image_url: str,
    bg: str,
    fg: str,
    event_args: list[str],
    height_dp: str,
    font_dp: str = "14dp",
) -> dict[str, Any]:
    """Build a square white-bordered tile with full-bleed cover and compact bottom pill."""
    cover_item: dict[str, Any]
    if image_url:
        cover_item = {
            "type": "Image",
            "source": image_url,
            "width": "100%",
            "height": "100%",
            "scale": "best-fill",
            "borderRadius": "18dp",
        }
    else:
        cover_item = {
            "type": "Text",
            "text": "🎵",
            "fontSize": "40dp",
            "color": fg,
            "textAlign": "center",
            "textAlignVertical": "center",
            "width": "100%",
            "height": "100%",
        }

    pill = {
        "type": "Container",
        "position": "absolute",
        "bottom": "10dp",
        "left": "4dp",
        "right": "4dp",
        "alignItems": "center",
        "justifyContent": "center",
        "items": [
            {
                "type": "Frame",
                "backgroundColor": "rgba(17, 76, 111, 0.80)",
                "borderColor": "#ffffff",
                "borderWidth": "2dp",
                "borderRadius": "16dp",
                "paddingLeft": "16dp",
                "paddingRight": "16dp",
                "paddingTop": "5dp",
                "paddingBottom": "5dp",
                "item": {
                    "type": "Text",
                    "text": label,
                    "color": "#ffffff",
                    "fontSize": font_dp,
                    "fontWeight": "700",
                    "textAlign": "center",
                    "maxLines": 1,
                },
            }
        ],
    }

    return {
        "type": "TouchWrapper",
        "width": "1dp",
        "grow": 1,
        "shrink": 1,
        "height": height_dp,
        "onPress": [
            {
                "type": "SendEvent",
                "arguments": event_args,
            }
        ],
        "item": {
            "type": "Frame",
            "width": "100%",
            "height": "100%",
            "backgroundColor": bg,
            "borderColor": "#ffffff",
            "borderWidth": "1dp",
            "borderRadius": "20dp",
            "paddingTop": "2dp",
            "paddingLeft": "2dp",
            "paddingRight": "2dp",
            "paddingBottom": "2dp",
            "item": {
                "type": "Container",
                "width": "100%",
                "height": "100%",
                "items": [cover_item, pill],
            },
        },
    }


def _chunk_rows(tiles: list[dict[str, Any]], cols: int, gap_dp: str = "8dp") -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for i in range(0, len(tiles), cols):
        raw_items = list(tiles[i : i + cols])
        while len(raw_items) < cols:
            raw_items.append(
                {
                    "type": "Container",
                    "width": "1dp",
                    "grow": 1,
                    "shrink": 1,
                }
            )
        row_items = [
            {**item, "spacing": gap_dp} if idx > 0 else item
            for idx, item in enumerate(raw_items)
        ]
        row: dict[str, Any] = {
            "type": "Container",
            "direction": "row",
            "width": "100%",
            "items": row_items,
        }
        if rows:
            row["spacing"] = gap_dp
        rows.append(row)
    return rows


def build_genre_menu_apl(
    ordered_genres: list[str],
    cards: dict[str, dict[str, str]],
    shuffle_url: str,
    bg_url: str = "",
    display_name: str = "My Music",
) -> dict[str, Any]:
    """Build a 4x2 square genre tile grid (Echo Show) and 2x2 square grid (Echo Spot) on #45728b."""
    entries: list[tuple[str, str, str, str, list[str]]] = [
        ("Alles zufällig", shuffle_url, "transparent", "#ffffff", ["play_random"])
    ]
    for g in ordered_genres:
        info = cards.get(g) or {}
        entries.append(
            (
                g,
                info.get("cover_url", ""),
                "transparent",
                info.get("fg", "#ffffff"),
                ["play_genre", g],
            )
        )

    wide_tiles = [
        _make_tile(lbl, img, bg, fg, args, height_dp="44vh", font_dp="24dp")
        for lbl, img, bg, fg, args in entries
    ]
    round_tiles = [
        _make_tile(lbl, img, bg, fg, args, height_dp="126dp", font_dp="16dp")
        for lbl, img, bg, fg, args in entries
    ]

    wide_rows = _chunk_rows(wide_tiles, cols=4, gap_dp="8dp")
    round_rows = _chunk_rows(round_tiles, cols=2, gap_dp="6dp")

    def _with_bg(content: dict[str, Any]) -> dict[str, Any]:
        layers: list[dict[str, Any]] = []
        if bg_url:
            layers.append(
                {
                    "type": "Image",
                    "source": bg_url,
                    "position": "absolute",
                    "top": "0dp",
                    "left": "0dp",
                    "width": "100%",
                    "height": "100%",
                    "scale": "best-fill",
                }
            )
        layers.append(content)
        return {
            "type": "Container",
            "width": "100%",
            "height": "100%",
            "items": layers,
        }

    return {
        "type": "APL",
        "version": "2023.3",
        "mainTemplate": {
            "items": [
                {
                    "when": "${viewport.shape == 'round'}",
                    "type": "Frame",
                    "width": "100vw",
                    "height": "100vh",
                    "backgroundColor": "#45728b",
                    "item": _with_bg(
                        {
                            "type": "Container",
                            "width": "100%",
                            "height": "100%",
                            "direction": "column",
                            "alignItems": "center",
                            "justifyContent": "center",
                            "paddingTop": "48dp",
                            "paddingBottom": "48dp",
                            "items": [
                                {
                                    "type": "ScrollView",
                                    "width": "276dp",
                                    "grow": 1,
                                    "item": {
                                        "type": "Container",
                                        "width": "100%",
                                        "direction": "column",
                                        "items": round_rows,
                                    },
                                }
                            ],
                        }
                    ),
                },
                {
                    "when": "${viewport.shape != 'round'}",
                    "type": "Frame",
                    "width": "100vw",
                    "height": "100vh",
                    "backgroundColor": "#45728b",
                    "item": _with_bg(
                        {
                            "type": "Container",
                            "width": "100%",
                            "height": "100%",
                            "paddingLeft": "4dp",
                            "paddingRight": "4dp",
                            "paddingTop": "4dp",
                            "paddingBottom": "4dp",
                            "direction": "column",
                            "items": [
                                {
                                    "type": "ScrollView",
                                    "width": "100%",
                                    "grow": 1,
                                    "item": {
                                        "type": "Container",
                                        "width": "100%",
                                        "direction": "column",
                                        "items": wide_rows,
                                    },
                                }
                            ],
                        }
                    ),
                },
            ]
        },
    }
