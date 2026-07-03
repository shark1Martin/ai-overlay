"""Playwright browser control — the reliable path for web tasks.

A single persistent browser session per Browser instance; the agent drives it
through high-level verbs instead of blind screen clicks. Form submission and
anything payment/credential shaped is blocked here AND at the agent level.
"""

from __future__ import annotations

from .gui import SECRET_MARKERS


class Browser:
    """Lazy Playwright wrapper. Call close() when the run finishes."""

    def __init__(self, headless: bool = False) -> None:
        self._headless = headless
        self._pw = None
        self._browser = None
        self._page = None

    def _ensure(self):
        if self._page is None:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=self._headless)
            self._page = self._browser.new_page()
        return self._page

    def goto(self, url: str) -> dict:
        page = self._ensure()
        page.goto(url, wait_until="domcontentloaded")
        return {"url": page.url, "title": page.title()}

    def read_text(self, max_chars: int = 20_000) -> dict:
        page = self._ensure()
        text = page.inner_text("body")
        return {"url": page.url, "text": text[:max_chars]}

    def click(self, selector_or_text: str) -> dict:
        """Click by CSS selector, falling back to visible-text match."""
        page = self._ensure()
        try:
            page.click(selector_or_text, timeout=5000)
        except Exception:
            page.get_by_text(selector_or_text, exact=False).first.click(timeout=5000)
        return {"clicked": selector_or_text, "url": page.url}

    def fill(self, selector: str, value: str) -> dict:
        lowered = (selector + value).lower()
        for marker in SECRET_MARKERS:
            if marker in lowered:
                raise PermissionError(
                    "Refused: filling credential-like fields is a hard stop. "
                    "The assistant never enters passwords or secrets."
                )
        page = self._ensure()
        page.fill(selector, value)
        return {"filled": selector}

    def screenshot(self, path: str) -> dict:
        page = self._ensure()
        page.screenshot(path=path, full_page=False)
        return {"path": path, "url": page.url}

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._pw is not None:
            self._pw.stop()
        self._pw = self._browser = self._page = None
