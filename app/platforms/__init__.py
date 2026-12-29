"""Platform manager: selects simulated or official adapters from settings."""

from __future__ import annotations

from app.db import Database
from app.platforms.base import (
    ActionNotSupported, Capabilities, NotConfigured, PlatformAdapter, PlatformError, RateLimited,
)
from app.platforms.browser import BrowserAssist
from app.platforms.instagram import InstagramAdapter
from app.platforms.mock import MockAdapter
from app.platforms.tiktok import TikTokAdapter

ADAPTERS = {"instagram": InstagramAdapter, "tiktok": TikTokAdapter}


class PlatformManager:
    """Gives access to platform adapters. Mock mode never touches the network."""

    def __init__(self, db: Database):
        self.db = db
        self._mocks: dict[str, MockAdapter] = {}

    def mode(self) -> str:
        from app.store import get_setting

        return str(get_setting(self.db, "platform_mode", "mock"))

    def adapter(self, platform: str) -> PlatformAdapter:
        platform = platform.lower()
        if self.mode() == "mock":
            if platform not in self._mocks:
                self._mocks[platform] = MockAdapter(platform)
            return self._mocks[platform]
        cls = ADAPTERS.get(platform)
        if cls is None:
            raise ActionNotSupported(f"Unknown platform: {platform}")
        creds = self._stored_credentials(platform)
        if creds:
            return cls(access_token=creds.get("access_token"), account_id=creds.get("account_id"))
        return cls()

    def _stored_credentials(self, platform: str) -> dict | None:
        """Decrypt API credentials saved from the dashboard, if any."""
        import json

        from app import config
        from app.security import decrypt_value

        row = self.db.query_one(
            "SELECT credentials_enc FROM platform_accounts WHERE platform=? AND credentials_enc IS NOT NULL "
            "ORDER BY updated_at DESC LIMIT 1", (platform,))
        if not row:
            return None
        plain = decrypt_value(config.get_secret_key(), row["credentials_enc"])
        if not plain:
            return None
        try:
            data = json.loads(plain)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def browser(self) -> BrowserAssist:
        from app.store import get_setting

        return BrowserAssist(enabled=bool(get_setting(self.db, "browser_enabled", False)))

    def capabilities(self) -> dict[str, dict]:
        out = {}
        for platform in ("instagram", "tiktok"):
            try:
                out[platform] = self.adapter(platform).capabilities().as_dict()
            except Exception as exc:  # pragma: no cover - defensive
                out[platform] = {"platform": platform, "error": str(exc)}
        return out

    def status(self) -> list[dict]:
        """Summary rows for the dashboard: mode, adapter and capability flags."""
        from app.store import get_setting, list_platform_accounts

        mode = self.mode()
        connected = {(a["platform"], a["username"]): a for a in list_platform_accounts(self.db)}
        rows = []
        for platform in ("instagram", "tiktok"):
            adapter = self.adapter(platform)
            caps = adapter.capabilities()
            if mode == "mock":
                state = "simulated"
            else:
                try:
                    if platform == "instagram":
                        adapter._check()  # type: ignore[attr-defined]
                    else:
                        adapter._check()  # type: ignore[attr-defined]
                    state = "connected"
                except NotConfigured:
                    state = "needs credentials"
            rows.append({
                "platform": platform,
                "state": state,
                "mode": mode,
                "capabilities": caps.as_dict(),
                "accounts": [a for (p, _), a in connected.items() if p == platform],
                "browser_enabled": bool(get_setting(self.db, "browser_enabled", False)),
            })
        return rows
