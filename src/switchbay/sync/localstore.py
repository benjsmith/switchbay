"""Sync tables inside the workspace ``conversations.db``.

The rail history database is the only database. These tables hold the
shared-thread metadata, the local copy of each epoch's thread key, the
outbound queue, and the local audit log.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from switchbay import app_settings, statedir

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_threads (
    local_thread_id  TEXT PRIMARY KEY,
    remote_thread_id TEXT NOT NULL UNIQUE,
    backend          TEXT NOT NULL,
    server_url       TEXT NOT NULL,
    role             TEXT NOT NULL,
    key_epoch        INTEGER NOT NULL,
    last_seq         INTEGER NOT NULL DEFAULT 0,
    hosted           INTEGER NOT NULL DEFAULT 0,
    created_at       REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_keys (
    remote_thread_id TEXT NOT NULL,
    key_epoch        INTEGER NOT NULL,
    key_raw          BLOB NOT NULL,
    PRIMARY KEY (remote_thread_id, key_epoch)
);
CREATE TABLE IF NOT EXISTS sync_members (
    remote_thread_id TEXT NOT NULL,
    member_id        TEXT NOT NULL,
    role             TEXT NOT NULL,
    sign_pub         BLOB NOT NULL,
    kx_pub           BLOB NOT NULL,
    kind             TEXT NOT NULL,
    editor_id        TEXT,
    display_name     TEXT,
    status           TEXT NOT NULL,
    PRIMARY KEY (remote_thread_id, member_id)
);
CREATE TABLE IF NOT EXISTS sync_log (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    remote_thread_id TEXT NOT NULL,
    seq              INTEGER,
    client_id        TEXT NOT NULL UNIQUE,
    key_epoch        INTEGER NOT NULL,
    sender_id        TEXT NOT NULL,
    sender_kind      TEXT NOT NULL,
    plaintext        TEXT,
    status           TEXT NOT NULL,
    created_at       REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_outbox (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    remote_thread_id TEXT NOT NULL,
    client_id        TEXT NOT NULL UNIQUE,
    body_json        TEXT NOT NULL,
    created_at       REAL NOT NULL,
    attempts         INTEGER NOT NULL DEFAULT 0,
    last_error       TEXT
);
CREATE TABLE IF NOT EXISTS sync_audit (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    remote_thread_id TEXT NOT NULL,
    at               REAL NOT NULL,
    action           TEXT NOT NULL,
    actor_id         TEXT,
    detail_json      TEXT
);
CREATE TABLE IF NOT EXISTS sync_agents (
    remote_thread_id TEXT NOT NULL,
    agent_id         TEXT NOT NULL,
    name             TEXT NOT NULL,
    sign_priv        BLOB NOT NULL,
    sign_pub         BLOB NOT NULL,
    cert             TEXT NOT NULL,
    PRIMARY KEY (remote_thread_id, agent_id)
);
CREATE TABLE IF NOT EXISTS sync_links (
    side_thread_id   TEXT PRIMARY KEY,
    group_thread_id  TEXT NOT NULL,
    auto_post        INTEGER NOT NULL DEFAULT 0,
    title            TEXT,
    visibility       TEXT NOT NULL DEFAULT 'private',
    created_at       REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_peer_locals (
    group_thread_id  TEXT NOT NULL,
    member_id        TEXT NOT NULL,
    local_id         TEXT NOT NULL,
    title            TEXT,
    visibility       TEXT NOT NULL,
    updated_at       REAL NOT NULL,
    PRIMARY KEY (group_thread_id, member_id, local_id)
);
CREATE TABLE IF NOT EXISTS sync_merges (
    source_thread_id TEXT NOT NULL,
    target_thread_id TEXT NOT NULL,
    history_mode     TEXT NOT NULL,
    created_at       REAL NOT NULL,
    PRIMARY KEY (source_thread_id, target_thread_id)
);
CREATE TABLE IF NOT EXISTS sync_agent_profiles (
    remote_thread_id TEXT NOT NULL,
    profile_id       TEXT NOT NULL,
    name             TEXT NOT NULL,
    instructions     TEXT NOT NULL,
    model_hint       TEXT,
    designated_host_member_id TEXT,
    updated_at       REAL NOT NULL,
    PRIMARY KEY (remote_thread_id, profile_id)
);
CREATE TABLE IF NOT EXISTS sync_drafts (
    id               TEXT PRIMARY KEY,
    side_thread_id   TEXT NOT NULL,
    group_thread_id  TEXT NOT NULL,
    text             TEXT NOT NULL,
    status           TEXT NOT NULL,
    created_at       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sync_log_thread_idx
    ON sync_log(remote_thread_id, seq);
CREATE INDEX IF NOT EXISTS sync_outbox_thread_idx
    ON sync_outbox(remote_thread_id, id);
CREATE TABLE IF NOT EXISTS sync_replica_events (
    remote_thread_id TEXT NOT NULL,
    seq              INTEGER NOT NULL,
    event_json       TEXT NOT NULL,
    PRIMARY KEY (remote_thread_id, seq)
);
CREATE TABLE IF NOT EXISTS sync_relay (
    remote_thread_id TEXT PRIMARY KEY,
    active_url       TEXT NOT NULL,
    generation       INTEGER NOT NULL DEFAULT 1,
    replica_seq      INTEGER NOT NULL DEFAULT 0,
    role             TEXT NOT NULL DEFAULT 'participant',
    standbys_json    TEXT NOT NULL DEFAULT '[]',
    host_request_id  TEXT,
    ask_hosts        INTEGER NOT NULL DEFAULT 0
);
"""


def _migrate_hosted(conn: sqlite3.Connection) -> None:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(sync_threads)")}
    if cols and "hosted" not in cols:
        conn.execute(
            "ALTER TABLE sync_threads ADD COLUMN hosted INTEGER NOT NULL DEFAULT 0"
        )


def _migrate_links(conn: sqlite3.Connection) -> None:
    """Allow many local threads per group, and store title/visibility."""
    cols = {
        row[1]
        for row in conn.execute("PRAGMA table_info(sync_links)")
    }
    if not cols:
        return
    indexes = list(conn.execute("PRAGMA index_list(sync_links)"))
    unique_group = False
    for index in indexes:
        if not index[2]:
            continue
        info = list(conn.execute(f"PRAGMA index_info({index[1]})"))
        names = [item[2] for item in info]
        if names == ["group_thread_id"]:
            unique_group = True
    if unique_group or "title" not in cols or "visibility" not in cols:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_links_v2 (
                side_thread_id   TEXT PRIMARY KEY,
                group_thread_id  TEXT NOT NULL,
                auto_post        INTEGER NOT NULL DEFAULT 0,
                title            TEXT,
                visibility       TEXT NOT NULL DEFAULT 'private',
                created_at       REAL NOT NULL
            )
            """
        )
        title_expr = "title" if "title" in cols else "NULL"
        vis_expr = "visibility" if "visibility" in cols else "'private'"
        conn.execute(
            f"""
            INSERT OR IGNORE INTO sync_links_v2 (
                side_thread_id, group_thread_id, auto_post, title, visibility, created_at
            )
            SELECT side_thread_id, group_thread_id, auto_post, {title_expr}, {vis_expr}, created_at
            FROM sync_links
            """
        )
        conn.execute("DROP TABLE sync_links")
        conn.execute("ALTER TABLE sync_links_v2 RENAME TO sync_links")


def db_path(workspace: Path) -> Path:
    return statedir.conversations_db(
        workspace, local=app_settings.get_rail_history_local(),
    )


def store_exists(workspace: Path) -> bool:
    """True when the rail database is already on disk. Does not create it."""
    return db_path(workspace).is_file()


class LocalStore:
    def __init__(self, workspace: Path):
        self.workspace = Path(workspace)

    def exists(self) -> bool:
        return store_exists(self.workspace)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        path = db_path(self.workspace)
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            conn.executescript(_SCHEMA)
            _migrate_links(conn)
            _migrate_hosted(conn)
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _tables(self) -> set[str]:
        """Table names, without creating the database or the sync schema.

        A GET must be able to answer "not shared" without writing.
        """
        path = db_path(self.workspace)
        if not path.is_file():
            return set()
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        finally:
            conn.close()

    def shared_count(self) -> int:
        if "sync_threads" not in self._tables():
            return 0
        with self._conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM sync_threads").fetchone()
        return int(row["n"])

    def upsert_thread(
        self,
        *,
        local_thread_id: str,
        remote_thread_id: str,
        backend: str,
        server_url: str,
        role: str,
        key_epoch: int,
        hosted: bool = False,
    ) -> None:
        now = time.time()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_threads (
                    local_thread_id, remote_thread_id, backend, server_url,
                    role, key_epoch, last_seq, hosted, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(local_thread_id) DO UPDATE SET
                    remote_thread_id=excluded.remote_thread_id,
                    backend=excluded.backend,
                    server_url=excluded.server_url,
                    role=excluded.role,
                    key_epoch=MAX(sync_threads.key_epoch, excluded.key_epoch),
                    hosted=MAX(sync_threads.hosted, excluded.hosted)
                """,
                (
                    local_thread_id, remote_thread_id, backend, server_url,
                    role, int(key_epoch), 1 if hosted else 0, now,
                ),
            )

    def thread_by_local(self, local_thread_id: str) -> dict[str, Any] | None:
        if "sync_threads" not in self._tables():
            return None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM sync_threads WHERE local_thread_id = ?",
                (local_thread_id,),
            ).fetchone()
        return dict(row) if row else None

    def thread_by_remote(self, remote_thread_id: str) -> dict[str, Any] | None:
        if "sync_threads" not in self._tables():
            return None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM sync_threads WHERE remote_thread_id = ?",
                (remote_thread_id,),
            ).fetchone()
        return dict(row) if row else None

    def list_threads(self) -> list[dict[str, Any]]:
        if "sync_threads" not in self._tables():
            return []
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_threads ORDER BY created_at",
            ).fetchall()
        return [dict(r) for r in rows]

    def set_role_epoch(self, remote_thread_id: str, *, role: str | None = None, key_epoch: int | None = None, last_seq: int | None = None) -> None:
        sets: list[str] = []
        args: list[Any] = []
        if role is not None:
            sets.append("role = ?")
            args.append(role)
        if key_epoch is not None:
            sets.append("key_epoch = ?")
            args.append(int(key_epoch))
        if last_seq is not None:
            sets.append("last_seq = ?")
            args.append(int(last_seq))
        if not sets:
            return
        args.append(remote_thread_id)
        with self._conn() as conn:
            conn.execute(
                f"UPDATE sync_threads SET {', '.join(sets)} WHERE remote_thread_id = ?",
                args,
            )

    def put_key(self, remote_thread_id: str, epoch: int, key: bytes) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_keys (remote_thread_id, key_epoch, key_raw)
                VALUES (?, ?, ?)
                ON CONFLICT(remote_thread_id, key_epoch) DO UPDATE SET key_raw=excluded.key_raw
                """,
                (remote_thread_id, int(epoch), key),
            )

    def get_key(self, remote_thread_id: str, epoch: int) -> bytes | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT key_raw FROM sync_keys WHERE remote_thread_id = ? AND key_epoch = ?",
                (remote_thread_id, int(epoch)),
            ).fetchone()
        if row is None:
            return None
        return bytes(row["key_raw"])

    def epochs_held(self, remote_thread_id: str) -> set[int]:
        if "sync_keys" not in self._tables():
            return set()
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT key_epoch FROM sync_keys WHERE remote_thread_id = ?",
                (remote_thread_id,),
            ).fetchall()
        return {int(row["key_epoch"]) for row in rows}

    def upsert_member(self, remote_thread_id: str, member: dict[str, Any]) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_members (
                    remote_thread_id, member_id, role, sign_pub, kx_pub,
                    kind, editor_id, display_name, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(remote_thread_id, member_id) DO UPDATE SET
                    role=excluded.role,
                    sign_pub=excluded.sign_pub,
                    kx_pub=excluded.kx_pub,
                    kind=excluded.kind,
                    editor_id=excluded.editor_id,
                    display_name=excluded.display_name,
                    status=excluded.status
                """,
                (
                    remote_thread_id,
                    member["member_id"],
                    member["role"],
                    member["sign_pub"],
                    member["kx_pub"],
                    member.get("kind") or "person",
                    member.get("editor_id"),
                    member.get("display_name") or "",
                    member.get("status") or "active",
                ),
            )

    def members(self, remote_thread_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_members WHERE remote_thread_id = ? ORDER BY display_name, member_id",
                (remote_thread_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def has_client(self, client_id: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM sync_log WHERE client_id = ?",
                (client_id,),
            ).fetchone()
        return row is not None

    def log_row(self, client_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM sync_log WHERE client_id = ?",
                (client_id,),
            ).fetchone()
        return dict(row) if row else None

    def insert_log(
        self,
        *,
        remote_thread_id: str,
        seq: int | None,
        client_id: str,
        key_epoch: int,
        sender_id: str,
        sender_kind: str,
        plaintext: str | None,
        status: str,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO sync_log (
                    remote_thread_id, seq, client_id, key_epoch, sender_id,
                    sender_kind, plaintext, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    remote_thread_id, seq, client_id, int(key_epoch), sender_id,
                    sender_kind, plaintext, status, time.time(),
                ),
            )

    def mark_sent(self, client_id: str, seq: int) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE sync_log SET status = 'sent', seq = ? WHERE client_id = ?",
                (int(seq), client_id),
            )

    def enqueue(self, remote_thread_id: str, client_id: str, body: dict[str, Any]) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO sync_outbox (
                    remote_thread_id, client_id, body_json, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (remote_thread_id, client_id, json.dumps(body, separators=(",", ":")), time.time()),
            )

    def outbox(self, remote_thread_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM sync_outbox
                WHERE remote_thread_id = ?
                ORDER BY id ASC
                """,
                (remote_thread_id,),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["body"] = json.loads(item.pop("body_json"))
            out.append(item)
        return out

    def outbox_fail(self, client_id: str, error: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE sync_outbox
                SET attempts = attempts + 1, last_error = ?
                WHERE client_id = ?
                """,
                (error[:500], client_id),
            )

    def outbox_done(self, client_id: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM sync_outbox WHERE client_id = ?", (client_id,))

    def audit(self, remote_thread_id: str, action: str, actor_id: str, detail: dict | None = None) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_audit (remote_thread_id, at, action, actor_id, detail_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    remote_thread_id,
                    time.time(),
                    action,
                    actor_id,
                    json.dumps(detail or {}, separators=(",", ":")),
                ),
            )

    def list_audit(self, remote_thread_id: str) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM sync_audit
                WHERE remote_thread_id = ?
                ORDER BY id ASC
                """,
                (remote_thread_id,),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            try:
                item["detail"] = json.loads(item.pop("detail_json") or "{}")
            except json.JSONDecodeError:
                item["detail"] = {}
            out.append(item)
        return out

    def put_agent(
        self,
        *,
        remote_thread_id: str,
        agent_id: str,
        name: str,
        sign_priv: bytes,
        sign_pub: bytes,
        cert: str,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_agents (
                    remote_thread_id, agent_id, name, sign_priv, sign_pub, cert
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(remote_thread_id, agent_id) DO UPDATE SET
                    name=excluded.name,
                    sign_priv=excluded.sign_priv,
                    sign_pub=excluded.sign_pub,
                    cert=excluded.cert
                """,
                (remote_thread_id, agent_id, name, sign_priv, sign_pub, cert),
            )

    def get_agent(self, remote_thread_id: str, name: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT * FROM sync_agents
                WHERE remote_thread_id = ? AND name = ?
                """,
                (remote_thread_id, name),
            ).fetchone()
        return dict(row) if row else None

    def put_link(
        self,
        *,
        side_thread_id: str,
        group_thread_id: str,
        auto_post: bool = False,
        title: str = "",
        visibility: str = "private",
    ) -> None:
        vis = visibility if visibility in ("private", "visible") else "private"
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_links (
                    side_thread_id, group_thread_id, auto_post, title, visibility, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(side_thread_id) DO UPDATE SET
                    group_thread_id=excluded.group_thread_id,
                    auto_post=excluded.auto_post,
                    title=excluded.title,
                    visibility=excluded.visibility
                """,
                (
                    side_thread_id, group_thread_id, 1 if auto_post else 0,
                    title, vis, time.time(),
                ),
            )

    def link_by_side(self, side_thread_id: str) -> dict[str, Any] | None:
        if "sync_links" not in self._tables():
            return None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM sync_links WHERE side_thread_id = ?",
                (side_thread_id,),
            ).fetchone()
        return dict(row) if row else None

    def link_by_group(self, group_thread_id: str) -> dict[str, Any] | None:
        rows = self.links_by_group(group_thread_id)
        return rows[0] if rows else None

    def links_by_group(self, group_thread_id: str) -> list[dict[str, Any]]:
        if "sync_links" not in self._tables():
            return []
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM sync_links
                WHERE group_thread_id = ?
                ORDER BY created_at, side_thread_id
                """,
                (group_thread_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_links(self) -> list[dict[str, Any]]:
        if "sync_links" not in self._tables():
            return []
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_links ORDER BY created_at, side_thread_id",
            ).fetchall()
        return [dict(row) for row in rows]

    def set_visibility(self, side_thread_id: str, visibility: str) -> None:
        vis = visibility if visibility in ("private", "visible") else "private"
        with self._conn() as conn:
            conn.execute(
                "UPDATE sync_links SET visibility = ? WHERE side_thread_id = ?",
                (vis, side_thread_id),
            )

    def put_peer_local(
        self,
        *,
        group_thread_id: str,
        member_id: str,
        local_id: str,
        title: str,
        visibility: str,
    ) -> None:
        with self._conn() as conn:
            if visibility != "visible":
                conn.execute(
                    """
                    DELETE FROM sync_peer_locals
                    WHERE group_thread_id = ? AND member_id = ? AND local_id = ?
                    """,
                    (group_thread_id, member_id, local_id),
                )
                return
            conn.execute(
                """
                INSERT INTO sync_peer_locals (
                    group_thread_id, member_id, local_id, title, visibility, updated_at
                ) VALUES (?, ?, ?, ?, 'visible', ?)
                ON CONFLICT(group_thread_id, member_id, local_id) DO UPDATE SET
                    title=excluded.title,
                    visibility=excluded.visibility,
                    updated_at=excluded.updated_at
                """,
                (group_thread_id, member_id, local_id, title, time.time()),
            )

    def peer_locals(self, group_thread_id: str) -> list[dict[str, Any]]:
        if "sync_peer_locals" not in self._tables():
            return []
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM sync_peer_locals
                WHERE group_thread_id = ? AND visibility = 'visible'
                ORDER BY title, local_id
                """,
                (group_thread_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def put_merge(self, source_thread_id: str, target_thread_id: str, history_mode: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_merges (
                    source_thread_id, target_thread_id, history_mode, created_at
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(source_thread_id, target_thread_id) DO UPDATE SET
                    history_mode=excluded.history_mode
                """,
                (source_thread_id, target_thread_id, history_mode, time.time()),
            )

    def merges_from(self, source_thread_id: str) -> list[dict[str, Any]]:
        if "sync_merges" not in self._tables():
            return []
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_merges WHERE source_thread_id = ?",
                (source_thread_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_auto_post(self, side_thread_id: str, enabled: bool) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE sync_links SET auto_post = ? WHERE side_thread_id = ?",
                (1 if enabled else 0, side_thread_id),
            )

    def put_profile(self, remote_thread_id: str, profile: dict[str, Any]) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_agent_profiles (
                    remote_thread_id, profile_id, name, instructions,
                    model_hint, designated_host_member_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(remote_thread_id, profile_id) DO UPDATE SET
                    name=excluded.name,
                    instructions=excluded.instructions,
                    model_hint=excluded.model_hint,
                    designated_host_member_id=excluded.designated_host_member_id,
                    updated_at=excluded.updated_at
                """,
                (
                    remote_thread_id,
                    str(profile["id"]),
                    str(profile.get("name") or ""),
                    str(profile.get("instructions") or ""),
                    str(profile.get("model_hint") or "") or None,
                    str(profile.get("designated_host_member_id") or "") or None,
                    time.time(),
                ),
            )

    def profiles(self, remote_thread_id: str) -> list[dict[str, Any]]:
        if "sync_agent_profiles" not in self._tables():
            return []
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM sync_agent_profiles
                WHERE remote_thread_id = ?
                ORDER BY name, profile_id
                """,
                (remote_thread_id,),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            out.append({
                "id": item["profile_id"],
                "name": item["name"],
                "instructions": item["instructions"],
                "model_hint": item.get("model_hint") or "",
                "designated_host_member_id": item.get("designated_host_member_id") or "",
            })
        return out

    def put_draft(self, *, draft_id: str, side_thread_id: str, group_thread_id: str, text: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_drafts (
                    id, side_thread_id, group_thread_id, text, status, created_at
                ) VALUES (?, ?, ?, ?, 'pending', ?)
                """,
                (draft_id, side_thread_id, group_thread_id, text, time.time()),
            )

    def draft(self, draft_id: str) -> dict[str, Any] | None:
        if "sync_drafts" not in self._tables():
            return None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM sync_drafts WHERE id = ?",
                (draft_id,),
            ).fetchone()
        return dict(row) if row else None

    def pending_drafts(self, side_thread_id: str) -> list[dict[str, Any]]:
        if "sync_drafts" not in self._tables():
            return []
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM sync_drafts
                WHERE side_thread_id = ? AND status = 'pending'
                ORDER BY created_at
                """,
                (side_thread_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def set_draft_status(self, draft_id: str, status: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE sync_drafts SET status = ? WHERE id = ?",
                (status, draft_id),
            )

    def put_replica_events(self, remote_thread_id: str, events: list[dict[str, Any]]) -> int:
        highest = 0
        with self._conn() as conn:
            for event in events:
                seq = int(event.get("seq") or 0)
                if seq <= 0:
                    continue
                highest = max(highest, seq)
                conn.execute(
                    """
                    INSERT INTO sync_replica_events (remote_thread_id, seq, event_json)
                    VALUES (?, ?, ?)
                    ON CONFLICT(remote_thread_id, seq) DO UPDATE SET event_json=excluded.event_json
                    """,
                    (remote_thread_id, seq, json.dumps(event, separators=(",", ":"))),
                )
        return highest

    def replica_events(self, remote_thread_id: str) -> list[dict[str, Any]]:
        if "sync_replica_events" not in self._tables():
            return []
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT event_json FROM sync_replica_events
                WHERE remote_thread_id = ? ORDER BY seq
                """,
                (remote_thread_id,),
            ).fetchall()
        out = []
        for row in rows:
            try:
                item = json.loads(row["event_json"])
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                out.append(item)
        return out

    def replica_seq(self, remote_thread_id: str) -> int:
        if "sync_replica_events" not in self._tables():
            return 0
        with self._conn() as conn:
            row = conn.execute(
                "SELECT MAX(seq) AS n FROM sync_replica_events WHERE remote_thread_id = ?",
                (remote_thread_id,),
            ).fetchone()
        return int(row["n"] or 0) if row else 0

    def put_relay_state(
        self,
        remote_thread_id: str,
        *,
        active_url: str,
        generation: int = 1,
        replica_seq: int = 0,
        role: str = "participant",
        standbys: list[dict[str, Any]] | None = None,
        host_request_id: str | None = None,
        ask_hosts: bool = False,
        member_addrs: list[dict[str, Any]] | None = None,
        previous_relay_url: str | None = None,
        host_caps: list[dict[str, Any]] | None = None,
        members: list[dict[str, Any]] | None = None,
        host_asked_at: float | None = None,
        key_epoch: int | None = None,
    ) -> None:
        previous = self.relay_state(remote_thread_id) or {}
        if member_addrs is None:
            member_addrs = list(previous.get("member_addrs") or [])
        if previous_relay_url is None:
            previous_relay_url = str(previous.get("previous_relay_url") or "")
        if host_caps is None:
            host_caps = list(previous.get("host_caps") or [])
        if members is None:
            members = list(previous.get("members") or [])
        if host_asked_at is None:
            host_asked_at = float(previous.get("host_asked_at") or 0)
        if host_request_id and not host_asked_at:
            import time
            host_asked_at = time.time()
        if key_epoch is None:
            key_epoch = int(previous.get("key_epoch") or 0)
        if host_request_id is None:
            host_request_id = previous.get("host_request_id")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sync_relay (
                    remote_thread_id, active_url, generation, replica_seq, role,
                    standbys_json, host_request_id, ask_hosts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(remote_thread_id) DO UPDATE SET
                    active_url=excluded.active_url,
                    generation=excluded.generation,
                    replica_seq=MAX(sync_relay.replica_seq, excluded.replica_seq),
                    role=excluded.role,
                    standbys_json=excluded.standbys_json,
                    host_request_id=excluded.host_request_id,
                    ask_hosts=excluded.ask_hosts
                """,
                (
                    remote_thread_id,
                    active_url.rstrip("/"),
                    int(generation),
                    int(replica_seq),
                    role,
                    json.dumps(
                        {
                            "standbys": standbys or [],
                            "member_addrs": member_addrs or [],
                            "previous_relay_url": str(previous_relay_url or "").rstrip("/"),
                            "host_caps": host_caps or [],
                            "members": members or [],
                            "host_asked_at": float(host_asked_at or 0),
                            "key_epoch": int(key_epoch or 0),
                        },
                        separators=(",", ":"),
                    ),
                    host_request_id,
                    1 if ask_hosts else 0,
                ),
            )

    def relay_state(self, remote_thread_id: str) -> dict[str, Any] | None:
        if "sync_relay" not in self._tables():
            return None
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM sync_relay WHERE remote_thread_id = ?",
                (remote_thread_id,),
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        try:
            raw = json.loads(data.get("standbys_json") or "[]")
        except json.JSONDecodeError:
            raw = []
        if isinstance(raw, dict):
            data["standbys"] = list(raw.get("standbys") or [])
            data["member_addrs"] = list(raw.get("member_addrs") or [])
            data["previous_relay_url"] = str(raw.get("previous_relay_url") or "")
            data["host_caps"] = list(raw.get("host_caps") or [])
            data["members"] = list(raw.get("members") or [])
            data["host_asked_at"] = float(raw.get("host_asked_at") or 0)
            data["key_epoch"] = int(raw.get("key_epoch") or 0)
        else:
            data["standbys"] = list(raw or [])
            data["member_addrs"] = []
            data["previous_relay_url"] = ""
            data["host_caps"] = []
            data["members"] = []
            data["host_asked_at"] = 0.0
            data["key_epoch"] = 0
        data["ask_hosts"] = bool(data.get("ask_hosts"))
        return data

    def set_thread_server_url(self, remote_thread_id: str, server_url: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE sync_threads SET server_url = ? WHERE remote_thread_id = ?",
                (server_url.rstrip("/"), remote_thread_id),
            )

    def any_active_relay(self) -> bool:
        if "sync_relay" not in self._tables():
            return False
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 AS n FROM sync_relay WHERE role = 'relay' LIMIT 1"
            ).fetchone()
        return row is not None
