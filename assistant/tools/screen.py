"""Screenshot capture via mss. Used for GUI-path perception (vision model input)."""

from __future__ import annotations

from pathlib import Path


def screenshot(save_path: str | Path, monitor: int = 1) -> dict:
    """Capture one monitor to a PNG file. Returns path and dimensions.

    The agent passes the saved image to the vision model rather than keeping
    raw pixels in memory.
    """
    import mss
    import mss.tools

    save_path = Path(save_path)
    save_path.parent.mkdir(parents=True, exist_ok=True)
    with mss.mss() as sct:
        mon = sct.monitors[monitor]
        img = sct.grab(mon)
        mss.tools.to_png(img.rgb, img.size, output=str(save_path))
        return {"path": str(save_path), "width": img.size.width, "height": img.size.height}
