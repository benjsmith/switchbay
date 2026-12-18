"""Errors the sync client and the sync server share."""

from __future__ import annotations


class SyncError(Exception):
    """A sync call failed and will not succeed by retrying unchanged."""

    def __init__(self, message: str, *, code: str = "sync_error", status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


class SyncOffline(SyncError):
    """The server could not be reached. The event stays in the local queue."""

    def __init__(self, message: str = "disconnected from the sync server"):
        super().__init__(message, code="offline", status=503)


class SyncDenied(SyncError):
    """The server refused the member. Reconnect will not help."""

    def __init__(self, message: str, *, code: str = "denied", status: int = 403):
        super().__init__(message, code=code, status=status)


class SharingDisabled(SyncError):
    """Sharing is off until a server or an enterprise backend is configured."""

    def __init__(self, message: str, *, code: str = "sharing_disabled"):
        super().__init__(message, code=code, status=403)


class PolicyLocked(SyncError):
    """Enterprise policy fixed the backend or the server URL."""

    def __init__(self, message: str):
        super().__init__(message, code="policy_locked", status=403)
