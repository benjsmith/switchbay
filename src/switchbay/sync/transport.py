"""Backend-agnostic thread sync.

A transport connects, pushes append-only events, catches a client up
from a sequence number, moves attachment ciphertext, and manages
membership. The server assigns the sequence. The transport does not
run tools and does not see plaintext: message bodies and attachment
bytes are ciphertext before they reach ``push_event`` or
``upload_attachment``.

``e2ee`` is the self-hosted server in :mod:`switchbay.syncserver`.
``teams`` and ``slack`` are reserved names for later adapters. Register
one with :func:`switchbay.sync.registry.register` and the rail keeps
the same calls.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable

EventHandler = Callable[[dict[str, Any]], Awaitable[None]]


class SyncTransport(ABC):
    """Append-only sync for one backend."""

    backend: str

    @abstractmethod
    async def connect(self) -> None:
        """Open the session. Idempotent."""

    @abstractmethod
    async def close(self) -> None:
        """Close sockets and HTTP sessions."""

    @abstractmethod
    async def health(self) -> dict[str, Any]:
        """Backend status. Must not include message contents."""

    @abstractmethod
    async def subscribe(self, thread_id: str, handler: EventHandler) -> None:
        """Live events for ``thread_id``. ``handler`` is called per frame."""

    @abstractmethod
    async def unsubscribe(self, thread_id: str) -> None:
        """Stop live events for ``thread_id``."""

    @abstractmethod
    async def push_event(self, thread_id: str, event: dict[str, Any]) -> dict[str, Any]:
        """Append one ciphertext event. The result carries the server sequence."""

    @abstractmethod
    async def fetch_since(self, thread_id: str, seq: int) -> list[dict[str, Any]]:
        """Ciphertext events with sequence greater than ``seq``, in order."""

    @abstractmethod
    async def upload_attachment(
        self, thread_id: str, blob_id: str, ciphertext: bytes, *, plain_size: int,
    ) -> None:
        """Store one encrypted blob. ``plain_size`` is the clear byte count."""

    @abstractmethod
    async def download_attachment(self, thread_id: str, blob_id: str) -> bytes:
        """Return the encrypted blob bytes."""

    @abstractmethod
    async def create_thread(
        self,
        thread_id: str,
        *,
        epoch: int,
        wraps: dict[str, str],
        sign_pub: str,
        kx_pub: str,
        display_name: str,
    ) -> dict[str, Any]:
        """Create a thread. The caller becomes the owner."""

    @abstractmethod
    async def register_invite(
        self, thread_id: str, token: str, wrap: str | None,
    ) -> dict[str, Any]:
        """Register a one-time invite. ``wrap`` is the current key for a locked recipient."""

    @abstractmethod
    async def join(self, token: str, *, sign_pub: str, kx_pub: str, display_name: str) -> dict[str, Any]:
        """Consume an invite and join as this device."""

    @abstractmethod
    async def list_members(self, thread_id: str) -> list[dict[str, Any]]:
        """Membership, including revoked rows."""

    @abstractmethod
    async def set_role(self, thread_id: str, member_id: str, role: str) -> dict[str, Any]:
        """Change a member's role. Owner only."""

    @abstractmethod
    async def remove_member(
        self,
        thread_id: str,
        member_id: str,
        *,
        epoch: int,
        wraps: dict[str, str],
    ) -> dict[str, Any]:
        """Revoke a member, drop their sessions, and store the rotated key wraps."""

    @abstractmethod
    async def put_wraps(self, thread_id: str, epoch: int, wraps: dict[str, str]) -> dict[str, Any]:
        """Store key wraps for one epoch. Owner only. Idempotent."""

    @abstractmethod
    async def get_wraps(self, thread_id: str) -> list[dict[str, Any]]:
        """Wraps addressed to the caller, oldest epoch first."""

    @abstractmethod
    async def audit(self, thread_id: str, since: int = 0) -> list[dict[str, Any]]:
        """Server audit rows with id greater than ``since``."""

    @abstractmethod
    async def register_directory(
        self, *, display_name: str, handle: str, sign_pub: str, kx_pub: str,
    ) -> dict[str, Any]:
        """Publish this member's directory card."""

    @abstractmethod
    async def directory(self, query: str = "") -> list[dict[str, Any]]:
        """Search colleagues by name or handle."""

    @abstractmethod
    async def add_member(
        self,
        thread_id: str,
        *,
        member_id: str,
        role: str,
        wrap: str,
        epoch: int,
        sign_pub: str,
        kx_pub: str,
        display_name: str,
    ) -> dict[str, Any]:
        """Add a directory member and store the wrapped thread key."""

    @abstractmethod
    async def memberships(self) -> list[dict[str, Any]]:
        """Threads this member currently belongs to."""

    @abstractmethod
    async def presence(
        self, thread_id: str, *, state: str, agent_name: str = "",
    ) -> dict[str, Any]:
        """Heartbeat online, active, or agent-running state."""

    @abstractmethod
    async def list_presence(self, thread_id: str) -> list[dict[str, Any]]:
        """Current presence for members of ``thread_id``."""


# Names a policy file may list. Only ``e2ee`` has an adapter today.
KNOWN_BACKENDS = ("e2ee", "teams", "slack")

# What a transport is allowed to do. Tool execution is deliberately absent:
# a guest never gets a remote tool call. Tools run on the editor's machine
# under that machine's own permissions, and only the resulting message
# (or an explicitly shared trace) is pushed through the transport.
TRANSPORT_METHODS = (
    "connect",
    "close",
    "health",
    "subscribe",
    "unsubscribe",
    "push_event",
    "fetch_since",
    "upload_attachment",
    "download_attachment",
    "create_thread",
    "register_invite",
    "join",
    "list_members",
    "set_role",
    "remove_member",
    "put_wraps",
    "get_wraps",
    "audit",
    "register_directory",
    "directory",
    "add_member",
    "memberships",
    "presence",
    "list_presence",
)
