"""OS-level media control and now-playing lookup.

Media keys are handled by Windows' System Media Transport Controls (SMTC),
which routes them to whichever app currently holds the active media session
-- NOT to whatever window happens to have keyboard focus. So there is no
need to find a player's window, focus it, or fake a keypress into it before
controlling playback: pyautogui's media key names already map to the real
OS-level virtual key codes, and SMTC also exposes what's actually playing so
the result can be verified directly instead of asking the user to check.
"""

from __future__ import annotations

import asyncio

import pyautogui

_KEY_MAP = {
    "play_pause": "playpause",
    "next": "nexttrack",
    "previous": "prevtrack",
    "volume_up": "volumeup",
    "volume_down": "volumedown",
    "mute": "volumemute",
}

_STATUS_NAMES = {0: "closed", 1: "opened", 2: "changing", 3: "stopped", 4: "playing", 5: "paused"}


def press(action: str) -> dict:
    """Press a global OS media key. Works regardless of which window (if any)
    has focus. action is one of: play_pause, next, previous, volume_up,
    volume_down, mute."""
    key = _KEY_MAP.get(action)
    if key is None:
        raise ValueError(f"Unknown media action {action!r}. Use one of: {', '.join(_KEY_MAP)}")
    pyautogui.press(key)
    return {"pressed": action}


async def _now_playing_async() -> dict:
    from winsdk.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Manager,
    )

    mgr = await Manager.request_async()
    session = mgr.get_current_session()
    if session is None:
        return {"app": None, "title": None, "artist": None, "status": "none"}

    info = await session.try_get_media_properties_async()
    playback = session.get_playback_info()
    return {
        "app": session.source_app_user_model_id,
        "title": info.title,
        "artist": info.artist,
        "status": _STATUS_NAMES.get(int(playback.playback_status), "unknown"),
    }


def now_playing() -> dict:
    """Return {app, title, artist, status} for whatever holds the OS's active
    media session (Spotify, a browser tab, etc.), or all-None if nothing is."""
    return asyncio.run(_now_playing_async())
