from __future__ import annotations

import logging


class BrowserRenderer:
    def __init__(self, logger: logging.Logger, enabled: bool, timeout_ms: int = 15000):
        self.logger = logger
        self.enabled = enabled
        self.timeout_ms = timeout_ms

    def render_html(self, url: str, wait_selector: str | None = None) -> str | None:
        if not self.enabled:
            return None

        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            self.logger.warning("Playwright fallback requested but unavailable: %s", exc)
            return None

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page()
                page.goto(url, wait_until="networkidle", timeout=self.timeout_ms)
                if wait_selector:
                    page.wait_for_selector(wait_selector, timeout=self.timeout_ms)
                html = page.content()
                browser.close()
                return html
        except Exception as exc:
            self.logger.warning("Playwright fallback failed for %s: %s", url, exc)
            return None
