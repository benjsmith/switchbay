"""Sync-server storage.

SQLite is the default. A ``postgres://`` or ``postgresql://`` URL uses
psycopg when that package is installed. The schema is the same: threads,
members, ciphertext events, key wraps, invites, blobs, and the audit log.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from switchbay.sync.errors import SyncError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY,
    created_at DOUBLE PRECISION NOT NULL,
    creator_id TEXT NOT NULL,
    current_epoch INTEGER NOT NULL,
    current_seq INTEGER NOT NULL,
    relay_mode TEXT NOT NULL DEFAULT 'active',
    relay_generation INTEGER NOT NULL DEFAULT 1,
    relay_url TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS members (
    thread_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    role TEXT NOT NULL,
    sign_pub BLOB NOT NULL,
    kx_pub BLOB NOT NULL,
    kind TEXT NOT NULL,
    editor_id TEXT,
    display_name TEXT,
    status TEXT NOT NULL,
    oidc_sub TEXT,
    PRIMARY KEY (thread_id, member_id)
);
CREATE TABLE IF NOT EXISTS events (
    thread_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    client_id TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    sender_kind TEXT NOT NULL,
    editor_id TEXT,
    key_epoch INTEGER NOT NULL,
    nonce BLOB NOT NULL,
    ciphertext BLOB NOT NULL,
    signature BLOB NOT NULL,
    agent_cert TEXT,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (thread_id, seq),
    UNIQUE (thread_id, client_id)
);
CREATE TABLE IF NOT EXISTS wraps (
    thread_id TEXT NOT NULL,
    epoch INTEGER NOT NULL,
    member_id TEXT NOT NULL,
    wrap BLOB NOT NULL,
    PRIMARY KEY (thread_id, epoch, member_id)
);
CREATE TABLE IF NOT EXISTS invites (
    token_hash TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    jti TEXT NOT NULL,
    role TEXT NOT NULL,
    exp DOUBLE PRECISION NOT NULL,
    recipient_id TEXT,
    inviter_id TEXT NOT NULL,
    wrap BLOB,
    epoch INTEGER,
    used_at DOUBLE PRECISION
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY,
    thread_id TEXT NOT NULL,
    at DOUBLE PRECISION NOT NULL,
    action TEXT NOT NULL,
    actor_id TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS blobs (
    thread_id TEXT NOT NULL,
    blob_id TEXT NOT NULL,
    size INTEGER NOT NULL,
    plain_size INTEGER NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (thread_id, blob_id)
);
CREATE TABLE IF NOT EXISTS directory (
    member_id TEXT PRIMARY KEY,
    oidc_sub TEXT,
    display_name TEXT,
    handle TEXT,
    sign_pub BLOB NOT NULL,
    kx_pub BLOB NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS presence (
    thread_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    state TEXT NOT NULL,
    agent_name TEXT,
    updated_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (thread_id, member_id)
);
CREATE TABLE IF NOT EXISTS standbys (
    thread_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    url TEXT NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (thread_id, member_id)
);
CREATE TABLE IF NOT EXISTS host_requests (
    thread_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    asker_id TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (thread_id, request_id)
);
CREATE TABLE IF NOT EXISTS member_addrs (
    thread_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    url TEXT NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (thread_id, member_id)
);
CREATE TABLE IF NOT EXISTS host_caps (
    thread_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    capable INTEGER NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (thread_id, member_id)
);
CREATE TABLE IF NOT EXISTS host_accepts (
    thread_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    member_id TEXT NOT NULL,
    url TEXT NOT NULL,
    accepted_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (thread_id, request_id, member_id)
);
"""


class ServerStore:
    def __init__(self, conn: Any, dialect: str):
        self._conn = conn
        self.dialect = dialect
        self._lock = threading.Lock()
        self._init()

    def _q(self, sql: str) -> str:
        if self.dialect == "postgres":
            return sql.replace("?", "%s")
        return sql

    def _exec(self, sql: str, args: tuple = ()):
        if self.dialect == "sqlite":
            return self._conn.execute(self._q(sql), args)
        cur = self._conn.cursor()
        cur.execute(self._q(sql), args)
        return cur

    def _one(self, sql: str, args: tuple = ()):
        cur = self._exec(sql, args)
        row = cur.fetchone()
        return _as_dict(row)

    def _all(self, sql: str, args: tuple = ()):
        cur = self._exec(sql, args)
        return [_as_dict(row) for row in cur.fetchall()]

    def _begin(self) -> None:
        if self.dialect == "sqlite":
            self._conn.execute("BEGIN IMMEDIATE")

    def _commit(self) -> None:
        self._conn.commit()

    def _rollback(self) -> None:
        self._conn.rollback()

    def _init(self) -> None:
        schema = _SCHEMA.replace("BLOB", "BYTEA") if self.dialect == "postgres" else _SCHEMA
        statements = [part.strip() for part in schema.split(";") if part.strip()]
        with self._lock:
            for statement in statements:
                self._exec(statement)
            self._ensure_relay_columns()
            if self.dialect == "postgres":
                self._commit()

    def _ensure_relay_columns(self) -> None:
        """Add relay columns to databases created before this change."""
        if self.dialect == "sqlite":
            cols = {
                row[1]
                for row in self._conn.execute("PRAGMA table_info(threads)")
            }
        else:
            rows = self._all(
                """
                SELECT column_name FROM information_schema.columns
                WHERE table_name = 'threads'
                """
            )
            cols = {str(row.get("column_name") or "") for row in rows}
        if "relay_mode" not in cols:
            self._exec("ALTER TABLE threads ADD COLUMN relay_mode TEXT NOT NULL DEFAULT 'active'")
        if "relay_generation" not in cols:
            self._exec(
                "ALTER TABLE threads ADD COLUMN relay_generation INTEGER NOT NULL DEFAULT 1"
            )
        if "relay_url" not in cols:
            self._exec("ALTER TABLE threads ADD COLUMN relay_url TEXT NOT NULL DEFAULT ''")

    def _audit(self, thread_id: str, action: str, actor_id: str, detail: str = "") -> None:
        row = self._one("SELECT COALESCE(MAX(id), 0) + 1 AS n FROM audit")
        self._exec(
            """
            INSERT INTO audit (id, thread_id, at, action, actor_id, detail)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (int(row["n"]), thread_id, time.time(), action, actor_id, detail),
        )

    def create_thread(
        self,
        *,
        thread_id: str,
        owner_id: str,
        sign_pub: bytes,
        kx_pub: bytes,
        display_name: str,
        epoch: int,
        wraps: dict[str, bytes],
        oidc_sub: str | None = None,
    ) -> None:
        with self._lock:
            try:
                self._begin()
                if self._one("SELECT id FROM threads WHERE id = ?", (thread_id,)):
                    raise SyncError("thread already exists", code="exists", status=409)
                now = time.time()
                self._exec(
                    """
                    INSERT INTO threads (id, created_at, creator_id, current_epoch, current_seq)
                    VALUES (?, ?, ?, ?, 0)
                    """,
                    (thread_id, now, owner_id, int(epoch)),
                )
                self._exec(
                    """
                    INSERT INTO members (
                        thread_id, member_id, role, sign_pub, kx_pub, kind,
                        editor_id, display_name, status, oidc_sub
                    ) VALUES (?, ?, 'owner', ?, ?, 'person', NULL, ?, 'active', ?)
                    """,
                    (thread_id, owner_id, sign_pub, kx_pub, display_name, oidc_sub),
                )
                for member_id, wrap in wraps.items():
                    self._exec(
                        """
                        INSERT INTO wraps (thread_id, epoch, member_id, wrap)
                        VALUES (?, ?, ?, ?)
                        """,
                        (thread_id, int(epoch), member_id, wrap),
                    )
                self._audit(thread_id, "join", owner_id, "owner")
                self._commit()
            except Exception:
                self._rollback()
                raise

    def register_invite(
        self,
        *,
        token_hash: str,
        thread_id: str,
        jti: str,
        role: str,
        exp: float,
        recipient_id: str,
        inviter_id: str,
        wrap: bytes | None,
    ) -> None:
        with self._lock:
            try:
                self._begin()
                inviter = self._active(thread_id, inviter_id)
                if inviter is None or inviter["role"] != "owner":
                    raise SyncError("only an owner can invite", code="forbidden", status=403)
                if self._one("SELECT token_hash FROM invites WHERE token_hash = ?", (token_hash,)):
                    raise SyncError("invite already registered", code="exists", status=409)
                thread = self._one("SELECT current_epoch FROM threads WHERE id = ?", (thread_id,))
                if thread is None:
                    raise SyncError("thread not found", code="not_found", status=404)
                # The wrap, when present, is of the key epoch current at invite time.
                self._exec(
                    """
                    INSERT INTO invites (
                        token_hash, thread_id, jti, role, exp, recipient_id,
                        inviter_id, wrap, epoch, used_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                    """,
                    (
                        token_hash, thread_id, jti, role, float(exp), recipient_id,
                        inviter_id, wrap, int(thread["current_epoch"]),
                    ),
                )
                self._commit()
            except Exception:
                self._rollback()
                raise

    def consume_invite(
        self,
        *,
        token_hash: str,
        member_id: str,
        sign_pub: bytes,
        kx_pub: bytes,
        display_name: str,
        now: float | None = None,
        oidc_sub: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._begin()
                invite = self._one("SELECT * FROM invites WHERE token_hash = ?", (token_hash,))
                if invite is None:
                    raise SyncError("invite is not registered", code="invite_unknown", status=404)
                if invite["used_at"] is not None:
                    raise SyncError("invite was already used", code="invite_used", status=409)
                current = time.time() if now is None else now
                if current > float(invite["exp"]):
                    raise SyncError("invite link has expired", code="invite_expired", status=410)
                recipient = str(invite["recipient_id"] or "")
                if recipient and recipient != member_id:
                    raise SyncError("invite is locked to a different recipient", code="invite_locked", status=403)
                thread = self._one("SELECT * FROM threads WHERE id = ?", (invite["thread_id"],))
                if thread is None:
                    raise SyncError("thread not found", code="not_found", status=404)
                existing = self._one(
                    "SELECT status FROM members WHERE thread_id = ? AND member_id = ?",
                    (invite["thread_id"], member_id),
                )
                if existing and existing["status"] == "revoked":
                    raise SyncError("this member was removed", code="revoked", status=403)
                if existing is None:
                    self._exec(
                        """
                        INSERT INTO members (
                            thread_id, member_id, role, sign_pub, kx_pub, kind,
                            editor_id, display_name, status, oidc_sub
                        ) VALUES (?, ?, ?, ?, ?, 'person', NULL, ?, 'active', ?)
                        """,
                        (
                            invite["thread_id"], member_id, invite["role"], sign_pub, kx_pub,
                            display_name, oidc_sub,
                        ),
                    )
                invite_epoch = invite.get("epoch")
                if (
                    invite["wrap"]
                    and invite_epoch is not None
                    and int(invite_epoch) == int(thread["current_epoch"])
                ):
                    self._exec(
                        """
                        INSERT INTO wraps (thread_id, epoch, member_id, wrap)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(thread_id, epoch, member_id) DO UPDATE SET wrap=excluded.wrap
                        """,
                        (invite["thread_id"], int(invite_epoch), member_id, invite["wrap"]),
                    )
                self._exec(
                    "UPDATE invites SET used_at = ? WHERE token_hash = ?",
                    (current, token_hash),
                )
                self._audit(invite["thread_id"], "join", member_id, str(invite["role"]))
                self._commit()
                return {
                    "thread_id": invite["thread_id"],
                    "role": invite["role"],
                    "epoch": int(thread["current_epoch"]),
                }
            except Exception:
                self._rollback()
                raise

    def append_event(
        self,
        *,
        thread_id: str,
        actor_id: str,
        client_id: str,
        sender_id: str,
        sender_kind: str,
        editor_id: str | None,
        key_epoch: int,
        nonce: bytes,
        ciphertext: bytes,
        signature: bytes,
        agent_cert: str,
    ) -> dict[str, Any]:
        with self._lock:
            try:
                self._begin()
                thread_mode = self._one(
                    "SELECT relay_mode FROM threads WHERE id = ?",
                    (thread_id,),
                )
                if thread_mode is not None and str(thread_mode.get("relay_mode") or "active") != "active":
                    raise SyncError(
                        "this replica does not assign message order",
                        code="not_relay",
                        status=409,
                    )
                actor = self._active(thread_id, actor_id)
                if actor is None:
                    revoked = self._one(
                        "SELECT status FROM members WHERE thread_id = ? AND member_id = ?",
                        (thread_id, actor_id),
                    )
                    if revoked and revoked["status"] == "revoked":
                        raise SyncError("this member was removed", code="revoked", status=403)
                    raise SyncError("not a member of this thread", code="forbidden", status=403)
                if actor["role"] not in ("owner", "editor"):
                    raise SyncError("viewers cannot post", code="read_only", status=403)
                existing = self._one(
                    "SELECT * FROM events WHERE thread_id = ? AND client_id = ?",
                    (thread_id, client_id),
                )
                if existing is not None:
                    self._commit()
                    existing["created"] = False
                    return existing
                thread = self._one(
                    "SELECT current_seq, current_epoch, relay_mode FROM threads WHERE id = ?",
                    (thread_id,),
                )
                if thread is None:
                    raise SyncError("thread not found", code="not_found", status=404)
                if str(thread.get("relay_mode") or "active") != "active":
                    raise SyncError(
                        "this replica does not assign message order",
                        code="not_relay",
                        status=409,
                    )
                if self.dialect == "postgres":
                    self._exec("SELECT current_seq FROM threads WHERE id = ? FOR UPDATE", (thread_id,))
                    thread = self._one(
                        "SELECT current_seq, current_epoch, relay_mode FROM threads WHERE id = ?",
                        (thread_id,),
                    )
                    if str(thread.get("relay_mode") or "active") != "active":
                        raise SyncError(
                            "this replica does not assign message order",
                            code="not_relay",
                            status=409,
                        )
                seq = int(thread["current_seq"]) + 1
                now = time.time()
                self._exec(
                    "UPDATE threads SET current_seq = ? WHERE id = ?",
                    (seq, thread_id),
                )
                self._exec(
                    """
                    INSERT INTO events (
                        thread_id, seq, client_id, sender_id, sender_kind, editor_id,
                        key_epoch, nonce, ciphertext, signature, agent_cert, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        thread_id, seq, client_id, sender_id, sender_kind, editor_id,
                        int(key_epoch), nonce, ciphertext, signature, agent_cert, now,
                    ),
                )
                self._commit()
                return {
                    "thread_id": thread_id,
                    "seq": seq,
                    "client_id": client_id,
                    "sender_id": sender_id,
                    "sender_kind": sender_kind,
                    "editor_id": editor_id,
                    "key_epoch": int(key_epoch),
                    "nonce": nonce,
                    "ciphertext": ciphertext,
                    "signature": signature,
                    "agent_cert": agent_cert,
                    "created_at": now,
                    "created": True,
                }
            except Exception:
                self._rollback()
                raise

    def events_since(self, thread_id: str, member_id: str, since: int, limit: int = 500) -> list[dict[str, Any]]:
        with self._lock:
            self._require_reader(thread_id, member_id)
            return self._all(
                """
                SELECT * FROM events
                WHERE thread_id = ? AND seq > ?
                ORDER BY seq ASC
                LIMIT ?
                """,
                (thread_id, int(since), int(limit)),
            )

    def members(self, thread_id: str, member_id: str) -> list[dict[str, Any]]:
        with self._lock:
            self._require_reader(thread_id, member_id)
            return self._all(
                "SELECT * FROM members WHERE thread_id = ? ORDER BY display_name, member_id",
                (thread_id,),
            )

    def set_role(self, thread_id: str, actor_id: str, member_id: str, role: str) -> None:
        if role not in ("owner", "editor", "viewer"):
            raise SyncError("unknown role")
        with self._lock:
            try:
                self._begin()
                actor = self._active(thread_id, actor_id)
                if actor is None or actor["role"] != "owner":
                    raise SyncError("only an owner can change roles", code="forbidden", status=403)
                target = self._active(thread_id, member_id)
                if target is None:
                    raise SyncError("member not found", code="not_found", status=404)
                if target["role"] == "owner" and role != "owner":
                    owners = self._all(
                        """
                        SELECT member_id FROM members
                        WHERE thread_id = ? AND role = 'owner' AND status = 'active'
                        """,
                        (thread_id,),
                    )
                    if len(owners) <= 1:
                        raise SyncError("the thread would have no owner")
                self._exec(
                    "UPDATE members SET role = ? WHERE thread_id = ? AND member_id = ?",
                    (role, thread_id, member_id),
                )
                self._audit(thread_id, "role", actor_id, f"{member_id} {role}")
                self._commit()
            except Exception:
                self._rollback()
                raise

    def remove_member(
        self,
        *,
        thread_id: str,
        actor_id: str,
        member_id: str,
        epoch: int,
        wraps: dict[str, bytes],
    ) -> None:
        with self._lock:
            try:
                self._begin()
                actor = self._active(thread_id, actor_id)
                if actor is None or actor["role"] != "owner":
                    raise SyncError("only an owner can remove a member", code="forbidden", status=403)
                if member_id == actor_id:
                    raise SyncError("an owner cannot remove themselves this way")
                target = self._active(thread_id, member_id)
                if target is None:
                    raise SyncError("member not found", code="not_found", status=404)
                self._exec(
                    "UPDATE members SET status = 'revoked' WHERE thread_id = ? AND member_id = ?",
                    (thread_id, member_id),
                )
                remaining = self._all(
                    """
                    SELECT member_id, role, kind FROM members
                    WHERE thread_id = ? AND status = 'active'
                    """,
                    (thread_id,),
                )
                if not any(row["role"] == "owner" for row in remaining):
                    raise SyncError("the thread would have no owner")
                people = {row["member_id"] for row in remaining if row["kind"] == "person"}
                if set(wraps) != people:
                    raise SyncError("key wraps must cover every remaining member")
                thread = self._one("SELECT current_epoch FROM threads WHERE id = ?", (thread_id,))
                if int(epoch) <= int(thread["current_epoch"]):
                    raise SyncError("replacement key epoch must increase")
                self._exec(
                    "UPDATE threads SET current_epoch = ? WHERE id = ?",
                    (int(epoch), thread_id),
                )
                for mid, wrap in wraps.items():
                    self._exec(
                        """
                        INSERT INTO wraps (thread_id, epoch, member_id, wrap)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(thread_id, epoch, member_id)
                        DO UPDATE SET wrap = excluded.wrap
                        """,
                        (thread_id, int(epoch), mid, wrap),
                    )
                self._audit(thread_id, "remove", actor_id, member_id)
                self._audit(thread_id, "rotate", actor_id, str(int(epoch)))
                self._commit()
            except Exception:
                self._rollback()
                raise

    def put_wraps(self, thread_id: str, actor_id: str, epoch: int, wraps: dict[str, bytes]) -> None:
        with self._lock:
            try:
                self._begin()
                actor = self._active(thread_id, actor_id)
                if actor is None or actor["role"] != "owner":
                    raise SyncError("only an owner can publish keys", code="forbidden", status=403)
                thread = self._one("SELECT current_epoch FROM threads WHERE id = ?", (thread_id,))
                if thread is None:
                    raise SyncError("thread not found", code="not_found", status=404)
                if int(epoch) != int(thread["current_epoch"]):
                    raise SyncError("wraps must use the current key epoch")
                active = {
                    row["member_id"]
                    for row in self._all(
                        """
                        SELECT member_id FROM members
                        WHERE thread_id = ? AND status = 'active' AND kind = 'person'
                        """,
                        (thread_id,),
                    )
                }
                unknown = set(wraps) - active
                if unknown:
                    raise SyncError("wrap addressed to a member who is not active")
                for mid, wrap in wraps.items():
                    self._exec(
                        """
                        INSERT INTO wraps (thread_id, epoch, member_id, wrap)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(thread_id, epoch, member_id)
                        DO UPDATE SET wrap = excluded.wrap
                        """,
                        (thread_id, int(epoch), mid, wrap),
                    )
                self._commit()
            except Exception:
                self._rollback()
                raise

    def wraps_for(self, thread_id: str, member_id: str) -> list[dict[str, Any]]:
        with self._lock:
            self._require_reader(thread_id, member_id)
            return self._all(
                """
                SELECT epoch, wrap FROM wraps
                WHERE thread_id = ? AND member_id = ?
                ORDER BY epoch ASC
                """,
                (thread_id, member_id),
            )

    def audit_rows(self, thread_id: str, member_id: str, since: int) -> list[dict[str, Any]]:
        with self._lock:
            self._require_reader(thread_id, member_id)
            return self._all(
                """
                SELECT * FROM audit
                WHERE thread_id = ? AND id > ?
                ORDER BY id ASC
                """,
                (thread_id, int(since)),
            )

    def member_row(self, thread_id: str, member_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._one(
                "SELECT * FROM members WHERE thread_id = ? AND member_id = ?",
                (thread_id, member_id),
            )

    def active_member(self, thread_id: str, member_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._active(thread_id, member_id)

    def record_blob(self, thread_id: str, member_id: str, blob_id: str, size: int, plain_size: int) -> None:
        with self._lock:
            try:
                self._begin()
                actor = self._active(thread_id, member_id)
                if actor is None or actor["role"] not in ("owner", "editor"):
                    raise SyncError("viewers cannot upload", code="read_only", status=403)
                self._exec(
                    """
                    INSERT INTO blobs (thread_id, blob_id, size, plain_size, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(thread_id, blob_id) DO UPDATE SET
                        size=excluded.size,
                        plain_size=excluded.plain_size
                    """,
                    (thread_id, blob_id, int(size), int(plain_size), time.time()),
                )
                self._commit()
            except Exception:
                self._rollback()
                raise

    def blob_visible(self, thread_id: str, member_id: str, blob_id: str) -> bool:
        with self._lock:
            self._require_reader(thread_id, member_id)
            row = self._one(
                "SELECT blob_id FROM blobs WHERE thread_id = ? AND blob_id = ?",
                (thread_id, blob_id),
            )
            return row is not None

    def pop_expired(self, now: float, retention_seconds: float | None) -> list[tuple[str, str]]:
        if not retention_seconds or retention_seconds <= 0:
            return []
        cutoff = now - retention_seconds
        with self._lock:
            try:
                self._begin()
                rows = self._all(
                    "SELECT thread_id, blob_id FROM blobs WHERE created_at < ?",
                    (cutoff,),
                )
                self._exec("DELETE FROM blobs WHERE created_at < ?", (cutoff,))
                self._commit()
            except Exception:
                self._rollback()
                raise
        return [(row["thread_id"], row["blob_id"]) for row in rows]

    def upsert_directory(
        self,
        *,
        member_id: str,
        oidc_sub: str | None,
        display_name: str,
        handle: str,
        sign_pub: bytes,
        kx_pub: bytes,
    ) -> None:
        with self._lock:
            self._exec(
                """
                INSERT INTO directory (
                    member_id, oidc_sub, display_name, handle, sign_pub, kx_pub, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(member_id) DO UPDATE SET
                    oidc_sub=excluded.oidc_sub,
                    display_name=excluded.display_name,
                    handle=excluded.handle,
                    sign_pub=excluded.sign_pub,
                    kx_pub=excluded.kx_pub,
                    updated_at=excluded.updated_at
                """,
                (member_id, oidc_sub, display_name, handle, sign_pub, kx_pub, time.time()),
            )
            if self.dialect == "postgres":
                self._commit()

    def search_directory(self, query: str = "") -> list[dict[str, Any]]:
        needle = f"%{(query or '').strip().lower()}%"
        with self._lock:
            if query.strip():
                return self._all(
                    """
                    SELECT member_id, oidc_sub, display_name, handle, sign_pub, kx_pub, updated_at
                    FROM directory
                    WHERE lower(display_name) LIKE ? OR lower(handle) LIKE ? OR lower(member_id) LIKE ?
                    ORDER BY display_name, member_id
                    LIMIT 50
                    """,
                    (needle, needle, needle),
                )
            return self._all(
                """
                SELECT member_id, oidc_sub, display_name, handle, sign_pub, kx_pub, updated_at
                FROM directory
                ORDER BY display_name, member_id
                LIMIT 50
                """
            )

    def directory_row(self, member_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._one("SELECT * FROM directory WHERE member_id = ?", (member_id,))

    def add_member(
        self,
        *,
        thread_id: str,
        actor_id: str,
        member_id: str,
        role: str,
        sign_pub: bytes,
        kx_pub: bytes,
        display_name: str,
        wrap: bytes,
        epoch: int,
        oidc_sub: str | None = None,
    ) -> dict[str, Any]:
        if role not in ("owner", "editor", "viewer"):
            raise SyncError("unknown role")
        with self._lock:
            try:
                self._begin()
                actor = self._active(thread_id, actor_id)
                if actor is None or actor["role"] != "owner":
                    raise SyncError("only an owner can add a member", code="forbidden", status=403)
                thread = self._one("SELECT * FROM threads WHERE id = ?", (thread_id,))
                if thread is None:
                    raise SyncError("thread not found", code="not_found", status=404)
                if int(epoch) != int(thread["current_epoch"]):
                    raise SyncError("key epoch does not match the thread")
                existing = self._one(
                    "SELECT status FROM members WHERE thread_id = ? AND member_id = ?",
                    (thread_id, member_id),
                )
                if existing and existing["status"] == "active":
                    raise SyncError("already a member", code="exists", status=409)
                if existing is None:
                    self._exec(
                        """
                        INSERT INTO members (
                            thread_id, member_id, role, sign_pub, kx_pub, kind,
                            editor_id, display_name, status, oidc_sub
                        ) VALUES (?, ?, ?, ?, ?, 'person', NULL, ?, 'active', ?)
                        """,
                        (thread_id, member_id, role, sign_pub, kx_pub, display_name, oidc_sub),
                    )
                else:
                    self._exec(
                        """
                        UPDATE members SET role = ?, sign_pub = ?, kx_pub = ?,
                            display_name = ?, status = 'active', oidc_sub = ?
                        WHERE thread_id = ? AND member_id = ?
                        """,
                        (role, sign_pub, kx_pub, display_name, oidc_sub, thread_id, member_id),
                    )
                self._exec(
                    """
                    INSERT INTO wraps (thread_id, epoch, member_id, wrap)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(thread_id, epoch, member_id) DO UPDATE SET wrap=excluded.wrap
                    """,
                    (thread_id, int(epoch), member_id, wrap),
                )
                self._audit(thread_id, "add", actor_id, member_id)
                self._commit()
            except Exception:
                self._rollback()
                raise
        return {"thread_id": thread_id, "member_id": member_id, "role": role, "epoch": int(epoch)}

    def memberships(self, member_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return self._all(
                """
                SELECT m.thread_id, m.role, t.current_epoch AS epoch
                FROM members m
                JOIN threads t ON t.id = m.thread_id
                WHERE m.member_id = ? AND m.status = 'active'
                ORDER BY m.thread_id
                """,
                (member_id,),
            )

    def put_presence(
        self, thread_id: str, member_id: str, *, state: str, agent_name: str = "",
    ) -> None:
        if state not in ("online", "active", "agent_running"):
            raise SyncError("unknown presence state")
        with self._lock:
            self._require_reader(thread_id, member_id)
            self._exec(
                """
                INSERT INTO presence (thread_id, member_id, state, agent_name, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(thread_id, member_id) DO UPDATE SET
                    state=excluded.state,
                    agent_name=excluded.agent_name,
                    updated_at=excluded.updated_at
                """,
                (thread_id, member_id, state, agent_name, time.time()),
            )
            if self.dialect == "postgres":
                self._commit()

    def list_presence(self, thread_id: str, member_id: str, *, ttl: float = 20.0) -> list[dict[str, Any]]:
        with self._lock:
            self._require_reader(thread_id, member_id)
            cutoff = time.time() - ttl
            return self._all(
                """
                SELECT member_id, state, agent_name, updated_at
                FROM presence
                WHERE thread_id = ? AND updated_at >= ?
                ORDER BY member_id
                """,
                (thread_id, cutoff),
            )

    def relay_view(self, thread_id: str, member_id: str) -> dict[str, Any]:
        with self._lock:
            self._require_reader(thread_id, member_id)
            thread = self._one(
                """
                SELECT current_seq, current_epoch, relay_mode, relay_generation, relay_url
                FROM threads WHERE id = ?
                """,
                (thread_id,),
            )
            if thread is None:
                raise SyncError("thread not found", code="not_found", status=404)
            standbys = self._all(
                "SELECT member_id, url, updated_at FROM standbys WHERE thread_id = ? ORDER BY member_id",
                (thread_id,),
            )
            member_addrs = self._all(
                "SELECT member_id, url FROM member_addrs WHERE thread_id = ? ORDER BY member_id",
                (thread_id,),
            )
            host_caps = self._all(
                "SELECT member_id, capable FROM host_caps WHERE thread_id = ? ORDER BY member_id",
                (thread_id,),
            )
            members = self._all(
                """
                SELECT member_id, role, status FROM members
                WHERE thread_id = ? ORDER BY member_id
                """,
                (thread_id,),
            )
            requests = self._all(
                """
                SELECT request_id, asker_id, created_at FROM host_requests
                WHERE thread_id = ? ORDER BY created_at
                """,
                (thread_id,),
            )
            accepts = self._all(
                """
                SELECT request_id, member_id, url, accepted_at FROM host_accepts
                WHERE thread_id = ? ORDER BY accepted_at
                """,
                (thread_id,),
            )
            return {
                "thread_id": thread_id,
                "mode": str(thread.get("relay_mode") or "active"),
                "generation": int(thread.get("relay_generation") or 1),
                "last_seq": int(thread.get("current_seq") or 0),
                "key_epoch": int(thread.get("current_epoch") or 1),
                "relay_url": str(thread.get("relay_url") or ""),
                "standbys": [
                    {"member_id": row["member_id"], "url": row["url"]}
                    for row in standbys
                ],
                "member_addrs": [
                    {"member_id": row["member_id"], "url": row["url"]}
                    for row in member_addrs
                ],
                "host_caps": [
                    {"member_id": row["member_id"], "capable": bool(row["capable"])}
                    for row in host_caps
                ],
                "members": [
                    {
                        "member_id": row["member_id"],
                        "role": row["role"],
                        "status": row["status"],
                    }
                    for row in members
                ],
                "host_requests": [
                    {"request_id": row["request_id"], "asker_id": row["asker_id"]}
                    for row in requests
                ],
                "host_accepts": [
                    {
                        "request_id": row["request_id"],
                        "member_id": row["member_id"],
                        "url": row["url"],
                    }
                    for row in accepts
                ],
            }

    def put_standby(self, thread_id: str, member_id: str, url: str) -> None:
        with self._lock:
            actor = self._require_reader(thread_id, member_id)
            if actor["role"] != "owner":
                raise SyncError(
                    "only an owner can record a standby",
                    code="forbidden",
                    status=403,
                )
            cleaned = str(url or "").strip().rstrip("/")
            if not cleaned:
                self._exec(
                    "DELETE FROM standbys WHERE thread_id = ? AND member_id = ?",
                    (thread_id, member_id),
                )
            else:
                self._exec(
                    """
                    INSERT INTO standbys (thread_id, member_id, url, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(thread_id, member_id) DO UPDATE SET
                        url=excluded.url, updated_at=excluded.updated_at
                    """,
                    (thread_id, member_id, cleaned, time.time()),
                )
            if self.dialect == "postgres":
                self._commit()

    def import_replica(
        self,
        *,
        thread_id: str,
        actor_id: str,
        epoch: int,
        events: list[dict[str, Any]],
        members: list[dict[str, Any]],
        wraps: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Copy a thread log onto this server as an unpublished replica."""
        with self._lock:
            try:
                self._begin()
                existing = self._one("SELECT id, relay_mode FROM threads WHERE id = ?", (thread_id,))
                now = time.time()
                if existing is None:
                    owner = next((m for m in members if m.get("role") == "owner"), members[0] if members else None)
                    if owner is None:
                        raise SyncError("replica import needs the member list")
                    self._exec(
                        """
                        INSERT INTO threads (
                            id, created_at, creator_id, current_epoch, current_seq,
                            relay_mode, relay_generation
                        ) VALUES (?, ?, ?, ?, 0, 'replica', 1)
                        """,
                        (thread_id, now, str(owner["member_id"]), int(epoch)),
                    )
                elif str(existing.get("relay_mode") or "active") == "active":
                    raise SyncError(
                        "this server is already the active relay for that thread",
                        code="already_relay",
                        status=409,
                    )
                else:
                    # Any active member may copy new events onto a replica.
                    # Roles and removed members are not rewritten below.
                    self._require_reader(thread_id, actor_id)
                if existing is None and actor_id not in {str(m.get("member_id") or "") for m in members}:
                    raise SyncError("replica import needs this member", code="forbidden", status=403)
                for member in members:
                    prior = self._one(
                        "SELECT role, status FROM members WHERE thread_id = ? AND member_id = ?",
                        (thread_id, member["member_id"]),
                    )
                    if prior is not None:
                        # Keep the stored role and status. A removed member
                        # stays removed, and import cannot promote anyone.
                        continue
                    if existing is not None:
                        raise SyncError(
                            "replica import cannot add members",
                            code="forbidden",
                            status=403,
                        )
                    self._exec(
                        """
                        INSERT INTO members (
                            thread_id, member_id, role, sign_pub, kx_pub, kind,
                            editor_id, display_name, status, oidc_sub
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            thread_id,
                            member["member_id"],
                            member.get("role") or "viewer",
                            member["sign_pub"],
                            member["kx_pub"],
                            member.get("kind") or "person",
                            member.get("editor_id"),
                            member.get("display_name") or "",
                            member.get("status") or "active",
                            member.get("oidc_sub"),
                        ),
                    )
                if existing is None:
                    self._require_reader(thread_id, actor_id)
                highest = 0
                for event in events:
                    seq = int(event["seq"])
                    highest = max(highest, seq)
                    self._exec(
                        """
                        INSERT INTO events (
                            thread_id, seq, client_id, sender_id, sender_kind, editor_id,
                            key_epoch, nonce, ciphertext, signature, agent_cert, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(thread_id, seq) DO NOTHING
                        """,
                        (
                            thread_id, seq, event["client_id"], event["sender_id"],
                            event["sender_kind"], event.get("editor_id"),
                            int(event["key_epoch"]), event["nonce"], event["ciphertext"],
                            event["signature"], event.get("agent_cert") or "",
                            float(event.get("created_at") or now),
                        ),
                    )
                for wrap in wraps:
                    self._exec(
                        """
                        INSERT INTO wraps (thread_id, epoch, member_id, wrap)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(thread_id, epoch, member_id) DO NOTHING
                        """,
                        (thread_id, int(wrap["epoch"]), wrap["member_id"], wrap["wrap"]),
                    )
                current = self._one("SELECT current_seq FROM threads WHERE id = ?", (thread_id,))
                seq_now = max(int(current["current_seq"] or 0), highest)
                self._exec(
                    "UPDATE threads SET current_seq = ?, current_epoch = ? WHERE id = ?",
                    (seq_now, int(epoch), thread_id),
                )
                self._commit()
                return {"thread_id": thread_id, "mode": "replica", "last_seq": seq_now}
            except Exception:
                self._rollback()
                raise

    def promote_relay(
        self,
        thread_id: str,
        actor_id: str,
        *,
        generation: int,
        min_seq: int,
    ) -> dict[str, Any]:
        """Make this replica the active relay if it already has the log."""
        with self._lock:
            try:
                self._begin()
                actor = self._require_reader(thread_id, actor_id)
                if actor["role"] not in ("owner", "editor"):
                    raise SyncError("only an owner or editor can move the relay", code="forbidden", status=403)
                thread = self._one(
                    "SELECT current_seq, relay_mode, relay_generation FROM threads WHERE id = ?",
                    (thread_id,),
                )
                if thread is None:
                    raise SyncError("thread not found", code="not_found", status=404)
                if int(thread.get("current_seq") or 0) < int(min_seq):
                    raise SyncError("this replica does not have the full log", code="incomplete_log", status=409)
                if str(thread.get("relay_mode") or "active") == "active":
                    raise SyncError(
                        "this server is already the active relay for that thread",
                        code="already_relay",
                        status=409,
                    )
                next_gen = max(int(thread.get("relay_generation") or 1), int(generation)) + 1
                self._exec(
                    """
                    UPDATE threads
                    SET relay_mode = 'active', relay_generation = ?
                    WHERE id = ?
                    """,
                    (next_gen, thread_id),
                )
                self._audit(thread_id, "relay", actor_id, str(next_gen))
                self._commit()
                return {
                    "thread_id": thread_id,
                    "mode": "active",
                    "generation": next_gen,
                    "last_seq": int(thread.get("current_seq") or 0),
                }
            except Exception:
                self._rollback()
                raise

    def demote_relay(self, thread_id: str, actor_id: str, *, relay_url: str = "") -> None:
        with self._lock:
            actor = self._require_reader(thread_id, actor_id)
            if actor["role"] != "owner":
                if actor["role"] not in ("owner", "editor"):
                    raise SyncError("only an owner can demote the relay", code="forbidden", status=403)
                wanted = str(relay_url or "").strip().rstrip("/")
                row = self._one(
                    """
                    SELECT host_accepts.url FROM host_accepts
                    JOIN host_requests
                      ON host_requests.thread_id = host_accepts.thread_id
                     AND host_requests.request_id = host_accepts.request_id
                    WHERE host_accepts.thread_id = ?
                      AND host_accepts.member_id = ?
                      AND host_accepts.url = ?
                    """,
                    (thread_id, actor_id, wanted),
                )
                if row is None or not wanted:
                    raise SyncError("only an owner can demote the relay", code="forbidden", status=403)
                relay_url = wanted
            self._exec(
                "UPDATE threads SET relay_mode = 'replica', relay_url = ? WHERE id = ?",
                (str(relay_url or "").strip().rstrip("/"), thread_id),
            )
            if self.dialect == "postgres":
                self._commit()

    def set_relay_url(self, thread_id: str, actor_id: str, relay_url: str) -> None:
        with self._lock:
            actor = self._require_reader(thread_id, actor_id)
            if actor["role"] != "owner":
                raise SyncError("only an owner can move the relay", code="forbidden", status=403)
            self._exec(
                "UPDATE threads SET relay_url = ? WHERE id = ?",
                (str(relay_url or "").strip().rstrip("/"), thread_id),
            )
            if self.dialect == "postgres":
                self._commit()

    def wraps_all(self, thread_id: str, member_id: str) -> list[dict[str, Any]]:
        with self._lock:
            actor = self._require_reader(thread_id, member_id)
            if actor["role"] != "owner":
                raise SyncError("only an owner can copy key wraps", code="forbidden", status=403)
            return self._all(
                "SELECT epoch, member_id, wrap FROM wraps WHERE thread_id = ? ORDER BY epoch, member_id",
                (thread_id,),
            )

    def put_host_request(self, thread_id: str, request_id: str, asker_id: str) -> None:
        with self._lock:
            self._require_reader(thread_id, asker_id)
            self._exec(
                """
                INSERT INTO host_requests (thread_id, request_id, asker_id, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(thread_id, request_id) DO NOTHING
                """,
                (thread_id, request_id, asker_id, time.time()),
            )
            if self.dialect == "postgres":
                self._commit()

    def put_host_cap(self, thread_id: str, member_id: str, capable: bool) -> None:
        """Record whether this member can host. This does not publish a replica."""
        with self._lock:
            self._require_reader(thread_id, member_id)
            self._exec(
                """
                INSERT INTO host_caps (thread_id, member_id, capable, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(thread_id, member_id) DO UPDATE SET
                    capable=excluded.capable, updated_at=excluded.updated_at
                """,
                (thread_id, member_id, 1 if capable else 0, time.time()),
            )
            if self.dialect == "postgres":
                self._commit()

    def put_member_addr(self, thread_id: str, member_id: str, url: str) -> None:
        """Record this member's own sync URL. This does not publish it."""
        with self._lock:
            self._require_reader(thread_id, member_id)
            cleaned = str(url or "").strip().rstrip("/")
            if not cleaned:
                return
            self._exec(
                """
                INSERT INTO member_addrs (thread_id, member_id, url, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(thread_id, member_id) DO UPDATE SET
                    url=excluded.url, updated_at=excluded.updated_at
                """,
                (thread_id, member_id, cleaned, time.time()),
            )
            if self.dialect == "postgres":
                self._commit()

    def accept_host_request(
        self, thread_id: str, request_id: str, member_id: str, url: str,
    ) -> None:
        with self._lock:
            actor = self._require_reader(thread_id, member_id)
            if actor["role"] not in ("owner", "editor"):
                raise SyncError(
                    "only an owner or editor can accept hosting",
                    code="forbidden",
                    status=403,
                )
            request = self._one(
                "SELECT request_id FROM host_requests WHERE thread_id = ? AND request_id = ?",
                (thread_id, request_id),
            )
            if request is None:
                raise SyncError("that host request does not exist", code="not_found", status=404)
            existing = self._one(
                """
                SELECT member_id, url FROM host_accepts
                WHERE thread_id = ? AND request_id = ?
                ORDER BY accepted_at
                """,
                (thread_id, request_id),
            )
            if existing is not None and existing["member_id"] != member_id:
                raise SyncError(
                    "that host request was already accepted",
                    code="already_accepted",
                    status=409,
                )
            self._exec(
                """
                INSERT INTO host_accepts (thread_id, request_id, member_id, url, accepted_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(thread_id, request_id, member_id) DO UPDATE SET
                    url=excluded.url, accepted_at=excluded.accepted_at
                """,
                (thread_id, request_id, member_id, url.rstrip("/"), time.time()),
            )
            if self.dialect == "postgres":
                self._commit()

    def host_accepts(self, thread_id: str, request_id: str, member_id: str) -> list[dict[str, Any]]:
        with self._lock:
            self._require_reader(thread_id, member_id)
            return self._all(
                """
                SELECT member_id, url, accepted_at FROM host_accepts
                WHERE thread_id = ? AND request_id = ?
                ORDER BY accepted_at
                """,
                (thread_id, request_id),
            )

    def _active(self, thread_id: str, member_id: str) -> dict[str, Any] | None:
        row = self._one(
            "SELECT * FROM members WHERE thread_id = ? AND member_id = ?",
            (thread_id, member_id),
        )
        if row is None or row["status"] != "active":
            return None
        return row

    def _require_reader(self, thread_id: str, member_id: str) -> dict[str, Any]:
        row = self._one(
            "SELECT * FROM members WHERE thread_id = ? AND member_id = ?",
            (thread_id, member_id),
        )
        if row is None:
            raise SyncError("not a member of this thread", code="forbidden", status=403)
        if row["status"] == "revoked":
            raise SyncError("this member was removed", code="revoked", status=403)
        if row["status"] != "active":
            raise SyncError("not a member of this thread", code="forbidden", status=403)
        return row


def _as_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    if isinstance(row, sqlite3.Row):
        return {key: row[key] for key in row.keys()}
    if isinstance(row, dict):
        return dict(row)
    return dict(row)


def postgres_schema_sql() -> str:
    """The Postgres DDL. Tests check it without a live server."""
    return _SCHEMA.replace("BLOB", "BYTEA")


def open_store(url: str) -> ServerStore:
    if url.startswith("postgres://") or url.startswith("postgresql://"):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise SyncError(
                "Postgres support needs the optional psycopg package "
                "(pip install 'psycopg[binary]'). SQLite is the default and "
                "does not need it.",
                code="postgres_unavailable",
            ) from exc
        conn = psycopg.connect(url, row_factory=dict_row)
        return ServerStore(conn, "postgres")
    path = _sqlite_path(url)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return ServerStore(conn, "sqlite")


def _sqlite_path(url: str) -> Path:
    if url.startswith("sqlite:///"):
        return Path(url[len("sqlite:///"):])
    if url.startswith("sqlite://"):
        return Path(url[len("sqlite://"):])
    return Path(url)
