"""Permitted, owner-operated browser assistance (Playwright).

Scope and limits:
  * Disabled by default (settings: browser_enabled = false).
  * Opens public profile URLs without logging in and reads Open Graph metadata.
  * Never logs in, never sends messages, never bypasses CAPTCHAs, login walls,
    rate limits or other platform security controls.
  * Stops and reports when a page asks for login or shows a challenge.
  * Both Instagram and TikTok terms prohibit automated access and messaging
    without written permission, so this module is not used for DMs or bulk
    collection. Use official APIs for messaging.
"""

from __future__ import annotations

from app.platforms.base import ActionNotSupported, ActionNotSupported as _AS, PlatformError

PUBLIC_PROFILE_URLS = {
    "instagram": "https://www.instagram.com/{username}/",
    "tiktok": "https://www.tiktok.com/@{username}",
}


class BrowserAssist:
    def __init__(self, enabled: bool = False, timeout_ms: int = 20000):
        self.enabled = enabled
        self.timeout_ms = timeout_ms

    def _require(self) -> None:
        if not self.enabled:
            raise ActionNotSupported("Browser assistance is disabled. Enable it in Settings only if you accept the platform terms risk.")

    def fetch_public_profile_metadata(self, platform: str, username: str) -> dict:
        """Read public meta tags from a profile page. No login, no interaction."""
        self._require()
        if platform not in PUBLIC_PROFILE_URLS:
            raise ActionNotSupported(f"Browser assist does not support platform: {platform}")
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise PlatformError("Playwright is not installed. Run: pip install playwright && playwright install chromium") from exc
        url = PUBLIC_PROFILE_URLS[platform].format(username=username)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page(user_agent="Mozilla/5.0 (compatible; NetworkingAssistant/1.0; owner-operated)")
                page.goto(url, timeout=self.timeout_ms, wait_until="domcontentloaded")
                if page.locator("input[name='password'], input[name='username']").count() > 0:
                    raise PlatformError("Login wall reached. Browser assist stops here and does not sign in.")
                if page.locator("iframe[src*='captcha'], #captcha").count() > 0:
                    raise PlatformError("CAPTCHA challenge reached. Browser assist stops here and does not bypass it.")
                meta = page.evaluate(
                    """() => {
                        const g = (p) => (document.querySelector(`meta[property='${p}']`) || {}).content || '';
                        const n = (p) => (document.querySelector(`meta[name='${p}']`) || {}).content || '';
                        return {title: document.title, og_title: g('og:title'), og_description: g('og:description'),
                                description: n('description')};
                    }"""
                )
            finally:
                browser.close()
        return {"platform": platform, "username": username, "url": url, "meta": meta, "source": "public_page"}

    def send_message(self, *args, **kwargs) -> dict:
        raise ActionNotSupported(
            "Browser automation must not send messages. Platform terms prohibit automated messaging outside official APIs."
        )
