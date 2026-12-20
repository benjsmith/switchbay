"""Shared-thread sync.

Every shared thread is an append-only event log. The rail and the
HTTP API talk to a :class:`SyncTransport`. This version ships the
self-hosted end-to-end encrypted transport. A Microsoft Teams or Slack
adapter can register on the same interface later.
"""

from .transport import SyncTransport

__all__ = ["SyncTransport"]
