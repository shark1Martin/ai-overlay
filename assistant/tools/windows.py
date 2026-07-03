"""Top-level window management via pygetwindow."""

from __future__ import annotations


def list_windows() -> list[dict]:
    import pygetwindow as gw

    out = []
    for w in gw.getAllWindows():
        if w.title.strip():
            out.append(
                {
                    "title": w.title,
                    "left": w.left,
                    "top": w.top,
                    "width": w.width,
                    "height": w.height,
                    "is_active": w.isActive,
                    "is_minimized": w.isMinimized,
                }
            )
    return out


def focus_window(title_substring: str) -> dict:
    import pygetwindow as gw

    matches = [w for w in gw.getAllWindows() if title_substring.lower() in w.title.lower()]
    if not matches:
        raise ValueError(f"No window title contains {title_substring!r}")
    w = matches[0]
    if w.isMinimized:
        w.restore()
    w.activate()
    return {"focused": w.title}


def resize_window(title_substring: str, width: int, height: int) -> dict:
    import pygetwindow as gw

    matches = [w for w in gw.getAllWindows() if title_substring.lower() in w.title.lower()]
    if not matches:
        raise ValueError(f"No window title contains {title_substring!r}")
    w = matches[0]
    w.resizeTo(width, height)
    return {"resized": w.title, "width": width, "height": height}
