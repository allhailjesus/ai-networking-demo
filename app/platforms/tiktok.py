"""TikTok official Business API adapter (Business Messaging).

Officially supported by TikTok (API for Business):
  * Business Messaging: receive inbound DMs by webhook, list conversations,
    read the latest messages, and reply. The person must start the conversation;
    unsolicited initiation is prohibited. Eligible accounts: Advanced Access or
    Verified Business Accounts (not available to accounts registered in the
    EEA, Switzerland or the UK). Messaging limits apply (for example up to 10
    messages in the first 48 hours for non-mutual followers).

Not available for a personal account:
  * Keyword creator discovery (TikTok One Creator Marketplace only).
  * Public profile research on other users (Research API is academic-only).
  * Cold DMs through automation.

Requires: TikTok Business account with messaging access, app with Business
Messaging scope, and a business access token.
"""

from __future__ import annotations

import os

import httpx

from app.platforms.base import (
    ActionNotSupported, Capabilities, NotConfigured, PlatformAdapter, PlatformError, RateLimited,
)

BASE = "https://business-api.tiktok.com/open_api"


class TikTokAdapter(PlatformAdapter):
    name = "tiktok"

    def __init__(self, access_token: str | None = None, account_id: str | None = None,
                 version: str | None = None, timeout: float = 20.0):
        self._token = access_token or os.environ.get("TIKTOK_BUSINESS_ACCESS_TOKEN")
        self._account_id = account_id or os.environ.get("TIKTOK_BUSINESS_ACCOUNT_ID")
        self._version = version or os.environ.get("TIKTOK_API_VERSION", "v1.3")
        self._timeout = timeout

    def capabilities(self) -> Capabilities:
        return Capabilities(
            platform="tiktok",
            discovery=False,
            profile_lookup=False,
            read_inbox=True,
            read_messages=True,
            reply_in_window=True,
            initiate_conversation=False,
            automated_replies=True,
            requires="TikTok Business account (Advanced Access or Verified Business) + Business Messaging API approval",
            notes=(
                "No public creator search or profile research API for personal accounts. "
                "Replies only, inside an existing conversation. Automated browser access to "
                "TikTok is not permitted by TikTok terms."
            ),
        )

    def _check(self) -> None:
        if not self._token or not self._account_id:
            raise NotConfigured(
                "TikTok is not connected. Set TIKTOK_BUSINESS_ACCESS_TOKEN and TIKTOK_BUSINESS_ACCOUNT_ID."
            )

    def _call(self, path: str, method: str = "GET", params: dict | None = None, json_body: dict | None = None) -> dict:
        self._check()
        url = f"{BASE}/{self._version}/{path}"
        headers = {"Access-Token": self._token}
        try:
            if method == "GET":
                resp = httpx.get(url, params=params or {}, headers=headers, timeout=self._timeout)
            else:
                resp = httpx.post(url, params=params or {}, json=json_body or {}, headers=headers, timeout=self._timeout)
        except httpx.HTTPError as exc:
            raise PlatformError(f"TikTok request failed: {exc.__class__.__name__}") from exc
        try:
            payload = resp.json()
        except ValueError:
            payload = {}
        if resp.status_code == 429 or payload.get("code") == 40100:
            raise RateLimited("TikTok rate limit reached")
        if resp.status_code >= 400 or payload.get("code") not in (0, None):
            raise PlatformError(f"TikTok API error {payload.get('code', resp.status_code)}: {payload.get('message', 'unknown')}")
        return payload.get("data", {}) or {}

    def search_creators(self, query: str, limit: int = 10) -> list[dict]:
        raise ActionNotSupported(
            "TikTok has no creator search API for personal accounts. Use TikTok One (business) or manual seeds."
        )

    def get_profile(self, username: str) -> dict:
        raise ActionNotSupported("TikTok has no public profile lookup API for personal accounts.")

    def list_conversations(self) -> list[dict]:
        data = self._call("business/message/conversation/list/", params={"business_id": self._account_id})
        return [
            {
                "conversation_id": c.get("conversation_id"),
                "participant_id": c.get("participant_id") or c.get("user_id"),
                "username": c.get("username") or c.get("display_name"),
                "updated_time": c.get("update_time"),
            }
            for c in data.get("conversations", []) or []
        ]

    def get_messages(self, conversation_id: str) -> list[dict]:
        data = self._call(
            "business/message/message/list/",
            params={"business_id": self._account_id, "conversation_id": conversation_id},
        )
        out = []
        for m in data.get("messages", []) or []:
            out.append({
                "external_id": m.get("message_id"),
                "from_id": m.get("sender_id"),
                "username": m.get("sender_name"),
                "body": m.get("text", ""),
                "created_time": m.get("create_time"),
                "direction": "out" if m.get("sender_id") == self._account_id else "in",
            })
        return out

    def send_message(self, recipient: dict, body: str, reply_to_external_id: str | None = None) -> dict:
        conversation_id = recipient.get("conversation_id")
        if not conversation_id:
            raise ActionNotSupported("TikTok replies require an existing conversation id.")
        data = self._call(
            "business/message/send/",
            method="POST",
            json_body={
                "business_id": self._account_id,
                "conversation_id": conversation_id,
                "message_type": "TEXT",
                "text": body,
            },
        )
        return {"external_id": data.get("message_id"), "conversation_id": conversation_id}
