"""Which sync backends are built in.

Importing :mod:`switchbay.sync.e2ee` registers the self-hosted
transport. A later Teams or Slack module calls :func:`register` with
the same :class:`~switchbay.sync.transport.SyncTransport` methods.
"""

from __future__ import annotations

from typing import Any, Callable

from .errors import SyncError
from .transport import KNOWN_BACKENDS, SyncTransport

Builder = Callable[..., SyncTransport]

_builders: dict[str, Builder] = {}


def register(name: str, builder: Builder) -> None:
    if name not in KNOWN_BACKENDS:
        raise SyncError(f"unknown sync backend {name}")
    _builders[name] = builder


def available() -> tuple[str, ...]:
    return tuple(name for name in KNOWN_BACKENDS if name in _builders)


def build(name: str, **kwargs: Any) -> SyncTransport:
    if name not in KNOWN_BACKENDS:
        raise SyncError(f"unknown sync backend {name}")
    builder = _builders.get(name)
    if builder is None:
        raise SyncError(f"{name} sync is not available in this version")
    return builder(**kwargs)
