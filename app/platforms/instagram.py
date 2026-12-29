"""Instagram official API adapter (Instagram Platform / Messaging API).

Officially supported by Meta:
  * Business Discovery: read public data of other Business/Creator accounts
    (no keyword search; lookup is per username).
  * Messaging API: read the connected professional account's own conversations
    and reply inside the customer-service window (24h, or 7 days with the
    human-agent tag). The person must start the conversation. Cold DMs are not
    allowed through the API.

Requires: an Instagram professional (Business or Creator) account linked to a
Meta app, and a long-lived access token with instagram_basic,
instagram_manage_messages and pages_manage_metadata (or Instagram Login
scopes instagram_business_basic + instagram_business_manage_messages).
"""

from __future__ import annotations

import os

import httpx

from app.platforms.base import (
    ActionNotSupported, Capabilities, NotConfigured, PlatformAdapter, PlatformError, RateLimited,
)

GRAPH_BASE = "https://graph.facebook.com"


class InstagramAdapter(PlatformAdapter):
    name = "instagram"

    def __init__(self, access_token: str | None = None, account_id: str | None = None,
                 version: str | None = None, timeout: float = 20.0):
        self._token = access_token or os.environ.get("INSTAGRAM_ACCESS_TOKEN")
        self._account_id = account_id or os.environ.get("INSTAGRAM_BUSINESS_ACCOUNT_ID")
        self._version = version or os.environ.get("INSTAGRAM_GRAPH_VERSION", "v23.0")
        self._timeout = timeout

    def capabilities(self) -> Capabilities:
        return Capabilities(
            platform="instagram",
            discovery=False,
            profile_lookup=True,
            read_inbox=True,
            read_messages=True,
            reply_in_window=True,
            initiate_conversation=False,
            automated_replies=True,
            requires="Instagram Business or Creator account + Meta app + access token",
            notes=(
                "Profile lookup is by exact username (Business Discovery). There is no keyword "
                "creator search. DMs can only be answered after the person messages you. "
                "Automated browser access to Instagram is not permitted by Meta terms."
            ),
        )

    def _check(self) -> None:
        if not self._token or not self._account_id:
            raise NotConfigured(
                "Instagram is not connected. Set INSTAGRAM_ACCESS_TOKEN and INSTAGRAM_BUSINESS_ACCOUNT_ID."
            )

    def _get(self, path: str, params: dict) -> dict:
        self._check()
        params = {**params, "access_token": self._token}
        try:
            resp = httpx.get(f"{GRAPH_BASE}/{self._version}/{path}", params=params, timeout=self._timeout)
        except httpx.HTTPError as exc:
            raise PlatformError(f"Instagram request failed: {exc.__class__.__name__}") from exc
        return self._handle(resp)

    def _post(self, path: str, data: dict) -> dict:
        self._check()
        data = {**data, "access_token": self._token}
        try:
            resp = httpx.post(f"{GRAPH_BASE}/{self._version}/{path}", data=data, timeout=self._timeout)
        except httpx.HTTPError as exc:
            raise PlatformError(f"Instagram request failed: {exc.__class__.__name__}") from exc
        return self._handle(resp)

    @staticmethod
    def _handle(resp: httpx.Response) -> dict:
        try:
            payload = resp.json()
        except ValueError:
            payload = {}
        if resp.status_code == 429:
            raise RateLimited("Instagram rate limit reached")
        if resp.status_code >= 400:
            err = payload.get("error", {}) if isinstance(payload, dict) else {}
            raise PlatformError(f"Instagram API error {resp.status_code}: {err.get('message', 'unknown')}")
        return payload

    def search_creators(self, query: str, limit: int = 10) -> list[dict]:
        # The API has no keyword search. We treat the query as a username when it
        # looks like one; otherwise report that discovery needs seed usernames.
        if query and " " not in query.strip() and query.strip().startswith("@"):
            return [self.get_profile(query)]
        raise ActionNotSupported(
            "Instagram API has no keyword creator search. Use exact @usernames as discovery seeds."
        )

    def get_profile(self, username: str) -> dict:
        username = username.strip().lstrip("@")
        payload = self._get(
            self._account_id,
            {"fields": f"business_discovery.username({username}){{username,name,biography,followers_count,"
                       f"media_count,website,media.limit(6){{caption,like_count,comments_count,timestamp}}}}"},
        )
        data = payload.get("business_discovery")
        if not data:
            raise PlatformError(f"Instagram profile not available (must be a Business/Creator account): {username}")
        media = data.get("media", {}).get("data", [])
        return {
            "platform": "instagram",
            "username": data.get("username", username).lower(),
            "display_name": data.get("name") or data.get("username"),
            "profile_url": f"https://www.instagram.com/{data.get('username', username)}/",
            "follower_count": data.get("followers_count"),
            "bio": data.get("biography", ""),
            "profile_json": {
                "source": "instagram_business_discovery",
                "website": data.get("website"),
                "media_count": data.get("media_count"),
                "recent_captions": [m.get("caption") for m in media if m.get("caption")],
            },
        }

    def list_conversations(self) -> list[dict]:
        payload = self._get(
            f"{self._account_id}/conversations",
            {"platform": "instagram", "fields": "participants,updated_time", "limit": 50},
        )
        out = []
        for conv in payload.get("data", []):
            participants = [p for p in conv.get("participants", {}).get("data", []) if p.get("id") != self._account_id]
            if not participants:
                continue
            out.append({
                "conversation_id": conv["id"],
                "participant_id": participants[0].get("id"),
                "username": participants[0].get("username"),
                "updated_time": conv.get("updated_time"),
            })
        return out

    def get_messages(self, conversation_id: str) -> list[dict]:
        payload = self._get(
            f"{conversation_id}/messages",
            {"fields": "id,created_time,from,to,message", "limit": 50},
        )
        out = []
        for msg in payload.get("data", []):
            sender = msg.get("from", {}) or {}
            out.append({
                "external_id": msg.get("id"),
                "from_id": sender.get("id"),
                "username": sender.get("username"),
                "body": msg.get("message", ""),
                "created_time": msg.get("created_time"),
                "direction": "out" if sender.get("id") == self._account_id else "in",
            })
        return out

    def send_message(self, recipient: dict, body: str, reply_to_external_id: str | None = None) -> dict:
        """Send a text reply. Only valid inside an existing, user-initiated conversation window."""
        recipient_id = recipient.get("participant_id") or recipient.get("recipient_id")
        if not recipient_id:
            raise ActionNotSupported("Instagram replies require an existing conversation participant id.")
        payload = self._post(
            f"{self._account_id}/messages",
            {"recipient": f'{{"id":"{recipient_id}"}}', "message": f'{{"text":"{body}"}}'},
        )
        return {"external_id": payload.get("message_id"), "recipient_id": recipient_id}
