"""GUI control of OTHER applications (last-resort path).

Prefers pywinauto / UI Automation (locate controls by name and role) over raw
pixel coordinates. pyautogui is the fallback for typing and coordinate clicks
when no accessible control is found.

Never used for credentials: the agent's system prompt and the hard-stop list
forbid typing passwords, and `type_text` refuses obviously secret-looking input.
"""

from __future__ import annotations

SECRET_MARKERS = ("password", "passwd", "secret", "api_key", "apikey", "token")


def click_control(window_title: str, control_name: str, control_type: str | None = None) -> dict:
    """Locate a control by name/role via UI Automation and invoke/click it."""
    from pywinauto import Application

    app = Application(backend="uia").connect(title_re=f".*{window_title}.*", timeout=10)
    window = app.top_window()
    kwargs: dict = {"title_re": f".*{control_name}.*"}
    if control_type:
        kwargs["control_type"] = control_type
    control = window.child_window(**kwargs)
    control.wait("ready", timeout=10)
    try:
        control.invoke()  # semantic action when the control supports it
        method = "invoke"
    except Exception:
        control.click_input()
        method = "click_input"
    return {"clicked": control_name, "window": window_title, "method": method}


def type_text(text: str, interval: float = 0.02) -> dict:
    """Type text into the currently focused control (pyautogui)."""
    lowered = text.lower()
    for marker in SECRET_MARKERS:
        if marker in lowered:
            raise PermissionError(
                "Refused to type text that looks like a credential. "
                "The assistant never enters passwords or secrets."
            )
    import pyautogui

    pyautogui.write(text, interval=interval)
    return {"typed_chars": len(text)}


def press_keys(*keys: str) -> dict:
    """Press a key combo, e.g. press_keys('ctrl', 's')."""
    import pyautogui

    pyautogui.hotkey(*keys)
    return {"pressed": list(keys)}


def click_at(x: int, y: int, button: str = "left") -> dict:
    """Raw coordinate click — only when no accessible control exists."""
    import pyautogui

    pyautogui.click(x=x, y=y, button=button)
    return {"clicked_at": [x, y], "button": button}


def scroll(amount: int) -> dict:
    """Positive scrolls up, negative down."""
    import pyautogui

    pyautogui.scroll(amount)
    return {"scrolled": amount}
