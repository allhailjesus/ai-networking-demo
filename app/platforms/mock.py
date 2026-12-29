"""Simulated platform used for development and tests. Makes no network calls."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.platforms.base import Capabilities, PlatformAdapter


def _load_catalog() -> dict:
    path = Path(__file__).resolve().parent / "mock_catalog.json"
    return json.loads(path.read_text(encoding="utf-8"))


class MockAdapter(PlatformAdapter):
    def __init__(self, platform: str):
        self.name = platform
        self._catalog = _load_catalog().get(platform, [])
        self._sent: list[dict] = []

    def capabilities(self) -> Capabilities:
        return Capabilities(
            platform=self.name,
            discovery=True,
            profile_lookup=True,
            read_inbox=True,
            read_messages=True,
            reply_in_window=True,
            initiate_conversation=True,
            automated_replies=True,
            requires="simulation only",
            notes="Simulated platform. No real accounts or messages are used.",
        )

    def _row(self, item: dict) -> dict:
        username = item["username"].lower()
        return {
            "platform": self.name,
            "username": username,
            "display_name": item["display_name"],
            "profile_url": f"https://example.{self.name}.invalid/{username}",
            "follower_count": item.get("follower_count", 0),
            "bio": item.get("bio", ""),
            "role": item.get("role"),
            "company": item.get("company"),
            "profile_json": {
                "simulated": True,
                "region": item.get("region"),
                "post_topics": item.get("topics", []),
                "recent_captions": item.get("captions", []),
            },
        }

    def search_creators(self, query: str, limit: int = 10) -> list[dict]:
        words = [w for w in query.lower().split() if len(w) > 2]
        scored = []
        for item in self._catalog:
            hay = " ".join(
                [item["username"], item["display_name"], item.get("bio", ""), item.get("role", ""),
                 " ".join(item.get("topics", []))]
            ).lower()
            score = sum(1 for w in words if w in hay)
            if not words or score > 0:
                scored.append((score, item))
        scored.sort(key=lambda pair: (-pair[0], pair[1]["username"]))
        return [self._row(item) for _, item in scored[:limit]]

    def get_profile(self, username: str) -> dict:
        for item in self._catalog:
            if item["username"].lower() == username.lower().lstrip("@"):
                return self._row(item)
        raise KeyError(f"Unknown simulated profile: {username}")

    def list_conversations(self) -> list[dict]:
        return []

    def get_messages(self, conversation_id: str) -> list[dict]:
        return []

    def send_message(self, recipient: dict, body: str, reply_to_external_id: str | None = None) -> dict:
        external_id = "mock-" + hashlib.sha256(
            f"{recipient.get('username')}|{body}|{reply_to_external_id}".encode()
        ).hexdigest()[:16]
        record = {
            "platform": self.name,
            "to": recipient.get("username"),
            "body": body,
            "reply_to": reply_to_external_id,
            "external_id": external_id,
        }
        self._sent.append(record)
        return record

    @property
    def sent(self) -> list[dict]:
        return list(self._sent)
