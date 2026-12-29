"""Platform interface shared by all adapters.

Every adapter states its capabilities explicitly. Capabilities that a platform
does not officially allow are always False and raise ActionNotSupported.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class PlatformError(Exception):
    pass


class NotConfigured(PlatformError):
    pass


class ActionNotSupported(PlatformError):
    pass


class RateLimited(PlatformError):
    pass


@dataclass
class Capabilities:
    platform: str
    discovery: bool = False            # find creators by keyword
    profile_lookup: bool = False       # read public professional profile data
    read_inbox: bool = False           # read own authorized inbox
    read_messages: bool = False        # read own conversation history
    reply_in_window: bool = False      # reply to a user-initiated conversation
    initiate_conversation: bool = False  # cold DM via official API
    automated_replies: bool = False    # send prepared replies without a human
    requires: str = ""
    notes: str = ""
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return dict(self.__dict__)


class PlatformAdapter(ABC):
    """Base class. All methods return plain dicts so results are JSON-serializable."""

    name: str = "base"

    def capabilities(self) -> Capabilities:
        raise NotImplementedError

    # --- Discovery and research ------------------------------------------
    def search_creators(self, query: str, limit: int = 10) -> list[dict]:
        raise ActionNotSupported(f"{self.name}: creator search is not supported")

    def get_profile(self, username: str) -> dict:
        raise ActionNotSupported(f"{self.name}: profile lookup is not supported")

    # --- Inbox and conversation history ----------------------------------
    def list_conversations(self) -> list[dict]:
        raise ActionNotSupported(f"{self.name}: inbox access is not supported")

    def get_messages(self, conversation_id: str) -> list[dict]:
        raise ActionNotSupported(f"{self.name}: message history is not supported")

    # --- Messaging ---------------------------------------------------------
    def send_message(self, recipient: dict, body: str, reply_to_external_id: str | None = None) -> dict:
        raise ActionNotSupported(f"{self.name}: sending is not supported")
