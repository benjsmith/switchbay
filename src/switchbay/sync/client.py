"""Local share client.

Queues ciphertext in ``conversations.db`` and pushes it when the
server is reachable. The server's sequence is the order clients
display after a reconnect. Assistant prose is posted as an agent
sub-identity signed by this install. Tool traces stay local unless
``share_trace`` is called.
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from . import e2ee as _e2ee  # noqa: F401  — registers the transport
from .crypto import (
    Identity,
    b64decode,
    b64encode,
    blob_aad,
    event_signing_bytes,
    generate_thread_key,
    issue_agent_cert,
    issue_invite,
    message_aad,
    open_sealed,
    pack_blob,
    parse_invite,
    seal,
    unpack_blob,
    unwrap_thread_key,
    verify_signature,
    wrap_thread_key,
)
from .errors import SyncDenied, SyncError, SyncOffline
from .identity import load_or_create
from .localstore import LocalStore
from .group import INVOKE_COST_HINT
from .policy import configure, effective, require_sharing
from .registry import build
from .transport import SyncTransport

log = logging.getLogger("switchbay.sync.client")

PlainHandler = Callable[[dict[str, Any]], Awaitable[None]]


class ThreadSync:
    def __init__(self, workspace: Path, *, identity: Identity | None = None):
        self.workspace = Path(workspace)
        self.store = LocalStore(self.workspace)
        self._identity = identity
        self._transport: SyncTransport | None = None
        self._transport_url = ""
        self._live: dict[str, PlainHandler] = {}
        self._agent_running: dict[str, str] = {}
        self.sync_port: int | None = None
        self.can_host: bool | None = None

    def _can_host(self) -> bool:
        if self.can_host is not None:
            return bool(self.can_host)
        from .relay import running_tailscale_for_switchbay
        return running_tailscale_for_switchbay()

    def sync_listen_port(self) -> int:
        if self.sync_port:
            return int(self.sync_port)
        from switchbay.tailscale_serve import configured_local_sync_port
        return configured_local_sync_port()

    def local_replica_url(self) -> str:
        from .relay import replica_listen_url
        return replica_listen_url(self.sync_listen_port())

    def public_sync_url(self) -> str:
        from .hosting import learned_self_host
        from .relay import tailnet_sync_url
        return tailnet_sync_url(learned_self_host(), self.sync_listen_port())

    async def _ensure_replica(self) -> str:
        from .local_replica import ensure_local_replica_server
        return await ensure_local_replica_server(port=self.sync_listen_port())

    @property
    def identity(self) -> Identity:
        if self._identity is None:
            self._identity = load_or_create()
        return self._identity

    def status(self) -> dict[str, Any]:
        view = effective()
        view["member_id"] = ""
        view["display_name"] = ""
        # Reading status must not mint a key. Sharing does, on purpose.
        from .identity import identity_path
        if identity_path().is_file():
            try:
                view["member_id"] = self.identity.member_id
                view["display_name"] = self.identity.display_name
            except SyncError as exc:
                view["identity_error"] = str(exc)
        view["shared_threads"] = self.store.shared_count()
        return view

    def configure(
        self,
        *,
        server_url: str | None = None,
        backend: str | None = None,
        origin: str = "settings",
    ) -> dict[str, Any]:
        configure(server_url=server_url, backend=backend, origin=origin)
        self._transport = None
        return self.status()

    def share_view(self, local_thread_id: str) -> dict[str, Any]:
        row = self.store.thread_by_local(local_thread_id)
        base = self.status()
        if row is None:
            linked = self._linked_view(local_thread_id)
            return {
                **base, "shared": False, "thread": None, "members": [], "audit": [],
                "linked": linked, "profiles": [],
            }
        members = []
        for member in self.store.members(row["remote_thread_id"]):
            members.append({
                "member_id": member["member_id"],
                "role": member["role"],
                "kind": member["kind"],
                "display_name": member["display_name"],
                "status": member["status"],
                "editor_id": member["editor_id"],
            })
        return {
            **base,
            "shared": True,
            "thread": {
                "local_thread_id": row["local_thread_id"],
                "remote_thread_id": row["remote_thread_id"],
                "backend": row["backend"],
                "server_url": row["server_url"],
                "role": row["role"],
                "key_epoch": row["key_epoch"],
                "last_seq": row["last_seq"],
            },
            "members": members,
            "audit": self.store.list_audit(row["remote_thread_id"]),
            "outbox": len(self.store.outbox(row["remote_thread_id"])),
            "profiles": self.store.profiles(row["remote_thread_id"]),
            "linked": self._linked_view(local_thread_id),
            "locals": self._locals_view(local_thread_id),
            "invoke_hint": INVOKE_COST_HINT,
            "relay": self._relay_view(row["remote_thread_id"], row["server_url"]),
        }

    def _link_payload(self, link: dict[str, Any]) -> dict[str, Any]:
        return {
            "side_thread_id": link["side_thread_id"],
            "group_thread_id": link["group_thread_id"],
            "auto_post": bool(link["auto_post"]),
            "title": link.get("title") or "",
            "visibility": link.get("visibility") or "private",
            "drafts": self.store.pending_drafts(link["side_thread_id"]),
        }

    def _locals_view(self, thread_id: str) -> list[dict[str, Any]]:
        links = self.store.links_by_group(thread_id)
        if not links:
            side = self.store.link_by_side(thread_id)
            if side is None:
                return []
            links = self.store.links_by_group(str(side["group_thread_id"]))
        return [self._link_payload(link) for link in links]

    def _linked_view(self, group_thread_id: str) -> dict[str, Any] | None:
        locals_ = self._locals_view(group_thread_id)
        if not locals_:
            return None
        side = self.store.link_by_side(group_thread_id)
        if side is not None:
            return self._link_payload(side)
        return locals_[0]

    def posting_blocked(self, local_thread_id: str | None) -> str | None:
        if not local_thread_id:
            return None
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            return None
        if row["role"] == "viewer":
            return "this shared thread is read-only"
        if row["role"] not in ("owner", "editor"):
            return "you cannot post to this shared thread"
        return None

    async def transport_for(self, server_url: str, backend: str = "e2ee") -> SyncTransport:
        url = server_url.rstrip("/")
        if self._transport is not None and self._transport_url == url and getattr(self._transport, "backend", "") == backend:
            return self._transport
        if self._transport is not None:
            await self._transport.close()
        self._transport = build(backend, server_url=url, identity=self.identity)
        self._transport_url = url
        await self._transport.connect()
        return self._transport

    async def aclose(self) -> None:
        if self._transport is not None:
            await self._transport.close()
            self._transport = None

    async def share_thread(self, local_thread_id: str, server_url: str | None = None) -> dict[str, Any]:
        existing = self.store.thread_by_local(local_thread_id)
        if existing is not None:
            return self.share_view(local_thread_id)
        view = require_sharing(server_url=server_url)
        remote_id = uuid.uuid4().hex
        epoch = 1
        key = generate_thread_key()
        wrap = self._wrap(key, remote_id, epoch, self.identity.member_id, self.identity.kx_pub)
        transport = await self.transport_for(view["server_url"], view["backend"])
        await transport.create_thread(
            remote_id,
            epoch=epoch,
            wraps={self.identity.member_id: wrap},
            sign_pub=b64encode(self.identity.sign_pub),
            kx_pub=b64encode(self.identity.kx_pub),
            display_name=self.identity.display_name,
        )
        self.store.upsert_thread(
            local_thread_id=local_thread_id,
            remote_thread_id=remote_id,
            backend=view["backend"],
            server_url=view["server_url"],
            role="owner",
            key_epoch=epoch,
            hosted=True,
        )
        self.store.put_key(remote_id, epoch, key)
        self.store.upsert_member(remote_id, {
            "member_id": self.identity.member_id,
            "role": "owner",
            "sign_pub": self.identity.sign_pub,
            "kx_pub": self.identity.kx_pub,
            "kind": "person",
            "display_name": self.identity.display_name,
            "status": "active",
        })
        self.store.audit(remote_id, "join", self.identity.member_id, {"role": "owner"})
        from .group import force_act_off
        force_act_off(self.workspace, local_thread_id)
        self._snapshot(local_thread_id, remote_id)
        await self.flush(local_thread_id)
        try:
            await self.register_directory()
        except SyncError:
            pass
        return self.share_view(local_thread_id)

    def _snapshot(self, local_thread_id: str, remote_thread_id: str) -> None:
        from switchbay import conversations
        try:
            rows = conversations.list_events(self.workspace, local_thread_id, limit=200)
        except Exception:  # noqa: BLE001
            log.exception("shared-thread snapshot failed")
            return
        for row in rows:
            # Historical assistant replies stay on this machine. Only the
            # human lines already in the thread are copied into the room.
            if row.get("kind") != "user":
                continue
            if row.get("source") == "sync":
                continue
            self.enqueue_text(
                local_thread_id,
                str(row.get("summary") or ""),
                kind="user",
                history=True,
            )

    async def create_invite(
        self,
        local_thread_id: str,
        role: str,
        recipient_id: str = "",
    ) -> dict[str, Any]:
        row = self._require_role(local_thread_id, "owner")
        from .hosting import invite_server_url, learned_self_host, sharing_origin
        saved = effective()
        hosted = bool(row.get("hosted")) or await self._thread_hosted_here(row)
        if hosted and not row.get("hosted"):
            self.store.upsert_thread(
                local_thread_id=row["local_thread_id"],
                remote_thread_id=row["remote_thread_id"],
                backend=row["backend"],
                server_url=row["server_url"],
                role=row["role"],
                key_epoch=int(row["key_epoch"]),
                hosted=True,
            )
        advertised = invite_server_url(
            row["server_url"],
            saved_url=str(saved.get("server_url") or ""),
            origin=sharing_origin(saved),
            self_host=learned_self_host(),
            hosted=hosted,
        )
        token = issue_invite(
            self.identity,
            thread_id=row["remote_thread_id"],
            server_url=advertised,
            role=role,
            recipient_id=recipient_id,
        )
        wrap = None
        if recipient_id:
            members = self.store.members(row["remote_thread_id"])
            target = next((m for m in members if m["member_id"] == recipient_id and m["kx_pub"]), None)
            key = self.store.get_key(row["remote_thread_id"], int(row["key_epoch"]))
            if target is not None and key is not None:
                wrap = self._wrap(
                    key, row["remote_thread_id"], int(row["key_epoch"]),
                    recipient_id, bytes(target["kx_pub"]),
                )
        transport = await self.transport_for(row["server_url"], row["backend"])
        await transport.register_invite(row["remote_thread_id"], token, wrap)
        self.store.audit(row["remote_thread_id"], "invite", self.identity.member_id, {
            "role": role,
            "recipient": recipient_id,
        })
        return {"invite": token, "role": role, "expires_in": 24 * 60 * 60}

    async def join_invite(self, token: str) -> dict[str, Any]:
        parsed = parse_invite(token)
        server = str(parsed.get("server") or "")
        view = require_sharing(server_url=server, backend="e2ee")
        if view["server_url"] and server and view["server_url"] != server.rstrip("/"):
            from .errors import PolicyLocked
            if view["lock"]:
                raise PolicyLocked("enterprise policy locks the sync server URL")
        saved = effective()
        if server and not saved.get("lock") and not str(saved.get("server_url") or "").strip():
            configure(server_url=server, backend="e2ee", origin="invite")
        transport = await self.transport_for(server or view["server_url"], "e2ee")
        joined = await transport.join(
            token,
            sign_pub=b64encode(self.identity.sign_pub),
            kx_pub=b64encode(self.identity.kx_pub),
            display_name=self.identity.display_name,
        )
        remote_id = str(joined["thread_id"])
        from switchbay import conversations
        title = "Shared thread"
        local_id = conversations.new_thread(self.workspace, title)
        from .group import force_act_off
        force_act_off(self.workspace, local_id)
        self.store.upsert_thread(
            local_thread_id=local_id,
            remote_thread_id=remote_id,
            backend="e2ee",
            server_url=server.rstrip("/"),
            role=str(joined.get("role") or parsed.get("role") or "viewer"),
            key_epoch=int(joined.get("epoch") or 1),
            hosted=False,
        )
        self.store.audit(remote_id, "join", self.identity.member_id, {"role": joined.get("role")})
        await self.pull(local_id)
        try:
            await self.register_directory()
        except SyncError:
            pass
        return self.share_view(local_id)

    def enqueue_text(
        self,
        local_thread_id: str,
        text: str,
        *,
        kind: str = "user",
        as_agent: bool | None = None,
        agent_name: str = "Switch Bay",
        history: bool = False,
        explicit_trace: bool = False,
        attachments: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
        payload_kind: str | None = None,
    ) -> str | None:
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            return None
        if row["role"] not in ("owner", "editor") and payload_kind != "local_thread_meta":
            return None
        remote_id = row["remote_thread_id"]
        epoch = int(row["key_epoch"])
        key = self.store.get_key(remote_id, epoch)
        if key is None:
            raise SyncError("this install does not have the current thread key")
        agent = as_agent if as_agent is not None else kind == "assistant"
        sender_kind = "agent" if agent else "person"
        agent_cert = ""
        sender_id = self.identity.member_id
        signer = self.identity.sign_private
        agent_label = ""
        if agent:
            agent_id, cert, agent_sign = self._agent(remote_id, agent_name)
            sender_id = agent_id
            agent_cert = cert
            signer = agent_sign
            agent_label = agent_name
        client_id = uuid.uuid4().hex
        payload = {
            "v": 1,
            "text": text,
            "kind": payload_kind or ("trace" if explicit_trace else ("assistant" if agent else "user")),
            "sender_name": self.identity.display_name,
            "agent_name": agent_label or None,
            "history": history,
            "explicit_trace": explicit_trace,
            "attachments": attachments or [],
        }
        if extra:
            payload.update(extra)
        nonce, ciphertext = seal(
            key,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            message_aad(remote_id, epoch, client_id, sender_id),
        )
        signed = event_signing_bytes(
            thread_id=remote_id,
            client_id=client_id,
            key_epoch=epoch,
            sender_id=sender_id,
            sender_kind=sender_kind,
            nonce=nonce,
            ciphertext=ciphertext,
        )
        body = {
            "client_id": client_id,
            "key_epoch": epoch,
            "nonce": b64encode(nonce),
            "ciphertext": b64encode(ciphertext),
            "sender_id": sender_id,
            "sender_kind": sender_kind,
            "signature": b64encode(signer.sign(signed)),
            "agent_cert": agent_cert,
        }
        self.store.insert_log(
            remote_thread_id=remote_id,
            seq=None,
            client_id=client_id,
            key_epoch=epoch,
            sender_id=sender_id,
            sender_kind=sender_kind,
            plaintext=text,
            status="queued",
        )
        self.store.enqueue(remote_id, client_id, body)
        return client_id

    def _agent(self, remote_id: str, name: str) -> tuple[str, str, Ed25519PrivateKey]:
        existing = self.store.get_agent(remote_id, name)
        if existing is not None:
            key = Ed25519PrivateKey.from_private_bytes(bytes(existing["sign_priv"]))
            return str(existing["agent_id"]), str(existing["cert"]), key
        private = Ed25519PrivateKey.generate()
        pub = private.public_key().public_bytes(
            serialization.Encoding.Raw,
            serialization.PublicFormat.Raw,
        )
        raw = private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        agent_id, cert = issue_agent_cert(
            self.identity, thread_id=remote_id, agent_sign_pub=pub, name=name,
        )
        self.store.put_agent(
            remote_thread_id=remote_id,
            agent_id=agent_id,
            name=name,
            sign_priv=raw,
            sign_pub=pub,
            cert=cert,
        )
        return agent_id, cert, private

    async def post_text(self, local_thread_id: str, text: str, **kwargs: Any) -> str | None:
        client_id = self.enqueue_text(local_thread_id, text, **kwargs)
        try:
            await self.flush(local_thread_id)
        except SyncOffline:
            pass
        return client_id

    def append_local_post(
        self,
        local_thread_id: str,
        text: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Record a line this install posted, without queueing it again."""
        from switchbay import conversations
        payload = {"skip_sync": True, "shared": True}
        if extra:
            payload.update(extra)
        conversations.append_event(
            self.workspace,
            local_thread_id,
            "user",
            text,
            source="rail",
            payload=payload,
        )

    def record_local_post(
        self,
        local_thread_id: str,
        text: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.append_local_post(local_thread_id, text, extra=extra)

    async def share_trace(self, local_thread_id: str, text: str) -> str | None:
        """Post a tool trace the editor explicitly chose to share."""
        return await self.post_text(
            local_thread_id, text, kind="user", as_agent=False, explicit_trace=True,
        )

    async def flush(self, local_thread_id: str | None = None) -> dict[str, int]:
        rows = self.store.list_threads()
        if local_thread_id is not None:
            rows = [r for r in rows if r["local_thread_id"] == local_thread_id]
        pushed = 0
        for row in rows:
            transport = await self.transport_for(row["server_url"], row["backend"])
            for item in self.store.outbox(row["remote_thread_id"]):
                result = None
                try:
                    result = await transport.push_event(row["remote_thread_id"], item["body"])
                except SyncOffline as exc:
                    self.store.outbox_fail(item["client_id"], str(exc))
                    raise
                except SyncError as exc:
                    if getattr(exc, "code", "") == "not_relay" and await self._follow_relay(row):
                        self._transport = None
                        transport = await self.transport_for(row["server_url"], row["backend"])
                        result = await transport.push_event(row["remote_thread_id"], item["body"])
                    else:
                        self.store.outbox_fail(item["client_id"], str(exc))
                        raise
                if result is not None:
                    seq = int(result.get("seq") or 0)
                    self.store.mark_sent(item["client_id"], seq)
                    self.store.outbox_done(item["client_id"])
                    if seq > int(row["last_seq"]):
                        row["last_seq"] = seq
                        self.store.set_role_epoch(row["remote_thread_id"], last_seq=seq)
                    pushed += 1
        return {"pushed": pushed}

    async def pull(self, local_thread_id: str) -> list[dict[str, Any]]:
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            return []
        try:
            transport = await self.transport_for(row["server_url"], row["backend"])
            await self._refresh_members(row, transport)
            if hasattr(transport, "relay_view"):
                view = await transport.relay_view(row["remote_thread_id"])
                if str(view.get("mode") or "active") != "active" and not str(view.get("relay_url") or "").strip():
                    raise SyncOffline("the relay is down")
            if await self._discover_newer_relay(row):
                row = self.store.thread_by_local(local_thread_id) or row
                transport = await self.transport_for(row["server_url"], row["backend"])
            await self._demote_returned_relay(row)
            state = self.store.relay_state(row["remote_thread_id"]) or {}
            if state.get("role") == "relay":
                await self._yield_if_another_relay_won(
                    row,
                    str(state.get("host_request_id") or ""),
                    str(state.get("active_url") or ""),
                )
        except SyncOffline:
            await self._offer_membership_replica(row)
            if await self._failover_thread(row):
                row = self.store.thread_by_local(local_thread_id) or row
                transport = await self.transport_for(row["server_url"], row["backend"])
                await self._refresh_members(row, transport)
            else:
                raise
        if row["role"] == "owner":
            await self._grant_missing(row, transport)
        await self._pull_keys(row, transport)
        events = await transport.fetch_since(row["remote_thread_id"], int(row["last_seq"]))
        applied: list[dict[str, Any]] = []
        remote_id = row["remote_thread_id"]
        held = self.store.epochs_held(remote_id)
        highest = max(held) if held else None
        for event in events:
            seq = int(event.get("seq") or 0)
            epoch = int(event.get("key_epoch") or 0)
            client_id = str(event.get("client_id") or "")
            known = bool(client_id and self.store.has_client(client_id))
            # A missing key means one of two things. If this member has
            # no key yet, or the event is newer than every key they
            # hold, the wrap may still arrive: stop so the next pull
            # asks for this sequence again. If they already hold a
            # newer epoch, an older one was never wrapped to them
            # (they joined after a rotation). Skip it and continue.
            if not known and epoch not in held:
                if highest is None or epoch > highest:
                    break
                self._skip_event(remote_id, event, seq, epoch, client_id)
                if seq > int(row["last_seq"]):
                    row["last_seq"] = seq
                    self.store.set_role_epoch(remote_id, last_seq=seq)
                continue
            plain = self._apply_event(row, event)
            if seq > int(row["last_seq"]):
                row["last_seq"] = seq
                self.store.set_role_epoch(remote_id, last_seq=seq)
            if plain is not None:
                applied.append(plain)
                handler = self._live.get(local_thread_id)
                if handler is not None:
                    await handler(plain)
        try:
            await self.replicate_thread(local_thread_id)
        except (SyncError, SyncOffline):
            log.info("replica catch-up skipped for %s", local_thread_id)
        return applied

    async def flush_all(self) -> list[dict[str, Any]]:
        applied: list[dict[str, Any]] = []
        from switchbay import conversations
        for row in self.store.list_threads():
            local_id = row["local_thread_id"]
            if conversations.thread_is_archived(self.workspace, local_id):
                continue
            try:
                await self.flush(local_id)
                applied.extend(await self.pull(local_id))
            except SyncOffline:
                row = self.store.thread_by_local(local_id)
                if row is not None:
                    await self._failover_thread(row)
                continue
            except SyncError:
                log.exception("sync flush failed for %s", row["local_thread_id"])
        return applied

    async def open_live(self, local_thread_id: str, handler: PlainHandler | None = None) -> None:
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            raise SyncError("thread is not shared")
        if handler is not None:
            self._live[local_thread_id] = handler
        transport = await self.transport_for(row["server_url"], row["backend"])

        async def _on_frame(frame: dict[str, Any]) -> None:
            if frame.get("op") == "event":
                await self.pull(local_thread_id)
            elif frame.get("op") == "control":
                action = str(frame.get("action") or "")
                if action in ("member_joined", "key_rotated", "member_removed"):
                    await self.pull(local_thread_id)
                if action == "revoked":
                    self.store.set_role_epoch(row["remote_thread_id"], role="revoked")
                    self.store.audit(row["remote_thread_id"], "remove", self.identity.member_id, {
                        "self": True,
                    })

        await transport.subscribe(row["remote_thread_id"], _on_frame)

    async def remove_member(self, local_thread_id: str, member_id: str) -> dict[str, Any]:
        row = self._require_role(local_thread_id, "owner")
        if member_id == self.identity.member_id:
            raise SyncError("the owner cannot remove their own membership this way")
        transport = await self.transport_for(row["server_url"], row["backend"])
        await self._refresh_members(row, transport)
        remaining = [
            m for m in self.store.members(row["remote_thread_id"])
            if m["status"] == "active" and m["kind"] == "person" and m["member_id"] != member_id
        ]
        if not any(m["role"] == "owner" for m in remaining):
            raise SyncError("the thread would have no owner")
        epoch = int(row["key_epoch"]) + 1
        key = generate_thread_key()
        wraps = {
            m["member_id"]: self._wrap(
                key, row["remote_thread_id"], epoch, m["member_id"], bytes(m["kx_pub"]),
            )
            for m in remaining
            if m["kx_pub"]
        }
        await transport.remove_member(row["remote_thread_id"], member_id, epoch=epoch, wraps=wraps)
        self.store.put_key(row["remote_thread_id"], epoch, key)
        self.store.set_role_epoch(row["remote_thread_id"], key_epoch=epoch)
        self.store.audit(row["remote_thread_id"], "remove", self.identity.member_id, {"member_id": member_id})
        self.store.audit(row["remote_thread_id"], "rotate", self.identity.member_id, {"epoch": epoch})
        await self._refresh_members(row, transport)
        return self.share_view(local_thread_id)

    async def set_role(self, local_thread_id: str, member_id: str, role: str) -> dict[str, Any]:
        row = self._require_role(local_thread_id, "owner")
        transport = await self.transport_for(row["server_url"], row["backend"])
        await transport.set_role(row["remote_thread_id"], member_id, role)
        self.store.audit(row["remote_thread_id"], "role", self.identity.member_id, {
            "member_id": member_id,
            "role": role,
        })
        await self._refresh_members(row, transport)
        return self.share_view(local_thread_id)

    async def transfer_ownership(
        self,
        local_thread_id: str,
        member_id: str,
        *,
        keep_owner: bool = True,
        transfer_hosting: bool = True,
    ) -> dict[str, Any]:
        row = self._require_role(local_thread_id, "owner")
        if member_id == self.identity.member_id:
            raise SyncError("choose another member to receive ownership")
        await self.set_role(local_thread_id, member_id, "owner")
        if transfer_hosting:
            for profile in self.store.profiles(row["remote_thread_id"]):
                host = str(profile.get("designated_host_member_id") or "")
                if host in ("", self.identity.member_id):
                    profile = dict(profile)
                    profile["designated_host_member_id"] = member_id
                    await self.publish_profile(local_thread_id, profile)
        if not keep_owner:
            await self.set_role(local_thread_id, self.identity.member_id, "editor")
        self.store.audit(row["remote_thread_id"], "transfer", self.identity.member_id, {
            "member_id": member_id,
            "keep_owner": keep_owner,
            "transfer_hosting": transfer_hosting,
        })
        return self.share_view(local_thread_id)

    async def merge_groups(
        self,
        source_thread_id: str,
        target_thread_id: str,
        history_mode: str,
    ) -> dict[str, Any]:
        if history_mode not in ("full_history", "future_only"):
            raise SyncError("history_mode must be full_history or future_only")
        source = self._require_role(source_thread_id, "owner")
        target = self._require_role(target_thread_id, "owner")
        if source_thread_id == target_thread_id:
            raise SyncError("choose two different group threads")
        self.store.put_merge(source_thread_id, target_thread_id, history_mode)
        copied = 0
        if history_mode == "full_history":
            from switchbay import conversations
            rows = conversations.list_events(self.workspace, source_thread_id, limit=200)
            for item in rows:
                if item.get("kind") != "user":
                    continue
                if item.get("source") == "sync" and not item.get("summary"):
                    continue
                text = str(item.get("summary") or "")
                if not text:
                    continue
                extra = {"merged_from": source["remote_thread_id"]}
                await self.post_text(
                    target_thread_id,
                    text,
                    kind="user",
                    as_agent=False,
                    extra=extra,
                )
                self.append_local_post(target_thread_id, text, extra=extra)
                copied += 1
        self.store.audit(target["remote_thread_id"], "merge", self.identity.member_id, {
            "source": source["remote_thread_id"],
            "history_mode": history_mode,
            "copied": copied,
        })
        return {
            "ok": True,
            "source_thread_id": source_thread_id,
            "target_thread_id": target_thread_id,
            "history_mode": history_mode,
            "copied": copied,
        }

    async def route_mentions(self, thread_id: str, text: str) -> list[dict[str, Any]]:
        """Deliver explicit @ targets. Never auto-merge whole threads."""
        from switchbay import conversations
        from .group import can_message_local, match_named, mention_names
        delivered: list[dict[str, Any]] = []
        names = mention_names(text)
        if not names:
            return delivered
        me = self.identity.member_id
        groups = []
        for row in self.store.list_threads():
            title = ""
            for item in conversations.list_threads(self.workspace, include_empty=True):
                if item["thread_id"] == row["local_thread_id"]:
                    title = str(item.get("title") or "")
                    break
            groups.append({
                "thread_id": row["local_thread_id"],
                "title": title,
                "name": title,
                "id": row["local_thread_id"],
            })
        locals_ = []
        for link in self.store.list_links():
            title = str(link.get("title") or "")
            for item in conversations.list_threads(self.workspace, include_empty=True):
                if item["thread_id"] == link["side_thread_id"]:
                    title = str(item.get("title") or title)
                    break
            locals_.append({
                "thread_id": link["side_thread_id"],
                "title": title,
                "name": title,
                "id": link["side_thread_id"],
            })
        target_group = match_named(groups, text)
        if target_group and target_group["thread_id"] != thread_id:
            if self.store.thread_by_local(thread_id) is None and not can_message_local(
                self.workspace,
                source_thread_id=thread_id,
                target_thread_id=str(target_group["thread_id"]),
                self_member_id=me,
            ):
                raise SyncError("a local thread cannot message that target")
            await self.post_text(
                str(target_group["thread_id"]),
                text,
                kind="user",
                as_agent=False,
                extra={"cross_thread": True, "from_thread": thread_id},
            )
            conversations.append_event(
                self.workspace,
                str(target_group["thread_id"]),
                "user",
                text,
                source="rail",
                payload={"skip_sync": True, "cross_thread": True, "from_thread": thread_id},
            )
            delivered.append({"kind": "group", "thread_id": target_group["thread_id"]})
        peer_locals = []
        group_for_peers = thread_id
        link = self.store.link_by_side(thread_id)
        if link is not None:
            group_for_peers = str(link["group_thread_id"])
        for peer in self.store.peer_locals(group_for_peers):
            peer_locals.append({
                "thread_id": peer["local_id"],
                "title": peer.get("title") or "",
                "name": peer.get("title") or "",
                "id": peer["local_id"],
                "member_id": peer["member_id"],
            })
        peer_hit = match_named(peer_locals, text)
        if peer_hit and peer_hit.get("member_id") != me:
            raise SyncError("a local thread cannot message another member's local thread")
        target_local = match_named(locals_, text)
        if target_local and target_local["thread_id"] != thread_id:
            if not can_message_local(
                self.workspace,
                source_thread_id=thread_id,
                target_thread_id=str(target_local["thread_id"]),
                self_member_id=me,
            ):
                raise SyncError("a local thread cannot message another member's local thread")
            conversations.append_event(
                self.workspace,
                str(target_local["thread_id"]),
                "user",
                text,
                source="rail",
                payload={"skip_sync": True, "cross_thread": True, "from_thread": thread_id},
            )
            delivered.append({"kind": "local", "thread_id": target_local["thread_id"]})
        return delivered

    async def upload_attachment(
        self, local_thread_id: str, name: str, data: bytes, *, mime: str = "application/octet-stream",
    ) -> dict[str, Any]:
        blocked = self.posting_blocked(local_thread_id)
        if blocked:
            raise SyncError(blocked, code="read_only", status=403)
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            raise SyncError("thread is not shared")
        if not name.strip():
            raise SyncError("attachment name is required")
        epoch = int(row["key_epoch"])
        key = self.store.get_key(row["remote_thread_id"], epoch)
        if key is None:
            raise SyncError("this install does not have the current thread key")
        blob_id = uuid.uuid4().hex
        nonce, ciphertext = seal(key, data, blob_aad(row["remote_thread_id"], blob_id, epoch))
        packed = pack_blob(epoch, nonce, ciphertext)
        transport = await self.transport_for(row["server_url"], row["backend"])
        await transport.upload_attachment(
            row["remote_thread_id"], blob_id, packed, plain_size=len(data),
        )
        client_id = self.enqueue_text(
            local_thread_id,
            name,
            kind="user",
            as_agent=False,
            attachments=[{
                "blob_id": blob_id,
                "name": name,
                "mime": mime,
                "size": len(data),
            }],
        )
        try:
            await self.flush(local_thread_id)
        except SyncOffline:
            pass
        return {"blob_id": blob_id, "client_id": client_id, "size": len(data)}

    async def download_attachment(self, local_thread_id: str, blob_id: str) -> tuple[bytes, int]:
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            raise SyncError("thread is not shared")
        transport = await self.transport_for(row["server_url"], row["backend"])
        packed = await transport.download_attachment(row["remote_thread_id"], blob_id)
        epoch, nonce, ciphertext = unpack_blob(packed)
        key = self.store.get_key(row["remote_thread_id"], epoch)
        if key is None:
            await self._pull_keys(row, transport)
            key = self.store.get_key(row["remote_thread_id"], epoch)
        if key is None:
            raise SyncError("this install cannot decrypt that attachment")
        plain = open_sealed(key, nonce, ciphertext, blob_aad(row["remote_thread_id"], blob_id, epoch))
        return plain, epoch

    async def publish_profile(self, local_thread_id: str, profile: dict[str, Any]) -> dict[str, Any]:
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            raise SyncError("thread is not shared")
        if row["role"] not in ("owner", "editor"):
            raise SyncError("only an editor can publish a shared agent", code="forbidden", status=403)
        profile_id = str(profile.get("id") or uuid.uuid4().hex)
        name = str(profile.get("name") or "").strip()
        if not name:
            raise SyncError("shared agent name is required")
        stored = {
            "id": profile_id,
            "name": name[:40],
            "instructions": str(profile.get("instructions") or "")[:8000],
            "model_hint": str(profile.get("model_hint") or "")[:80],
            "designated_host_member_id": str(profile.get("designated_host_member_id") or ""),
        }
        self.store.put_profile(row["remote_thread_id"], stored)
        self.enqueue_text(
            local_thread_id,
            stored["name"],
            kind="user",
            as_agent=False,
            payload_kind="agent_profile",
            extra={"profile": stored},
        )
        try:
            await self.flush(local_thread_id)
        except SyncOffline:
            pass
        return stored

    def open_side_thread(self, group_thread_id: str, title: str = "") -> dict[str, Any]:
        row = self.store.thread_by_local(group_thread_id)
        if row is None:
            raise SyncError("thread is not shared")
        from switchbay import conversations
        label = (title or "").strip() or "Personal agent"
        side_id = conversations.new_thread(self.workspace, label)
        self.store.put_link(
            side_thread_id=side_id,
            group_thread_id=group_thread_id,
            auto_post=False,
            title=label,
            visibility="private",
        )
        view = self._link_payload(self.store.link_by_side(side_id) or {})
        view["locals"] = self._locals_view(group_thread_id)
        return view

    async def set_side_visibility(self, side_thread_id: str, visibility: str) -> dict[str, Any]:
        link = self.store.link_by_side(side_thread_id)
        if link is None:
            raise SyncError("this thread is not a linked side-thread")
        vis = visibility if visibility in ("private", "visible") else "private"
        previous = str(link.get("visibility") or "private")
        self.store.set_visibility(side_thread_id, vis)
        # A thread that stayed private was never published, so there is
        # nothing for teammates to hide and no title to send.
        if vis == "private" and previous != "visible":
            return self._link_payload(self.store.link_by_side(side_thread_id) or link)
        group_id = str(link["group_thread_id"])
        title = ""
        if vis == "visible":
            title = str(link.get("title") or "")
            from switchbay import conversations
            try:
                events_title = None
                for item in conversations.list_threads(self.workspace, include_empty=True):
                    if item["thread_id"] == side_thread_id:
                        events_title = item.get("title")
                        break
                title = str(events_title or title or "Local thread")
            except Exception:  # noqa: BLE001
                title = title or "Local thread"
        published = title if vis == "visible" else ""
        self.enqueue_text(
            group_id,
            published,
            kind="user",
            as_agent=False,
            payload_kind="local_thread_meta",
            extra={"local_thread": {
                "local_id": side_thread_id,
                "title": published,
                "visibility": vis,
            }},
        )
        try:
            await self.flush(group_id)
        except SyncOffline:
            pass
        return self._link_payload(self.store.link_by_side(side_thread_id) or link)

    def set_side_auto_post(self, side_thread_id: str, enabled: bool) -> dict[str, Any]:
        link = self.store.link_by_side(side_thread_id)
        if link is None:
            raise SyncError("this thread is not a linked side-thread")
        self.store.set_auto_post(side_thread_id, enabled)
        return self._linked_view(side_thread_id) or {}

    def draft_for_group(self, side_thread_id: str, text: str) -> dict[str, Any]:
        link = self.store.link_by_side(side_thread_id)
        if link is None:
            raise SyncError("this thread is not a linked side-thread")
        cleaned = " ".join(str(text or "").split())
        if not cleaned:
            raise SyncError("draft text is required")
        draft_id = uuid.uuid4().hex
        self.store.put_draft(
            draft_id=draft_id,
            side_thread_id=side_thread_id,
            group_thread_id=str(link["group_thread_id"]),
            text=cleaned[:2000],
        )
        return self.store.draft(draft_id) or {}

    async def post_draft(self, draft_id: str) -> dict[str, Any]:
        draft = self.store.draft(draft_id)
        if draft is None or draft["status"] != "pending":
            raise SyncError("draft is not waiting")
        group_id = str(draft["group_thread_id"])
        text = str(draft["text"])
        await self.post_text(group_id, text, kind="user", as_agent=False)
        self.append_local_post(group_id, text, extra={"from_draft": draft_id})
        self.store.set_draft_status(draft_id, "posted")
        return {"ok": True, "draft_id": draft_id, "group_thread_id": group_id}

    async def maybe_auto_post(self, side_thread_id: str, text: str) -> dict[str, Any] | None:
        link = self.store.link_by_side(side_thread_id)
        if link is None or not link["auto_post"]:
            return None
        cleaned = " ".join(str(text or "").split())
        if not cleaned or len(cleaned) > 400:
            return self.draft_for_group(side_thread_id, cleaned[:2000] if cleaned else text)
        draft = self.draft_for_group(side_thread_id, cleaned)
        return await self.post_draft(str(draft["id"]))

    async def directory(self, query: str = "") -> list[dict[str, Any]]:
        view = require_sharing()
        transport = await self.transport_for(view["server_url"], view["backend"])
        return await transport.directory(query)

    async def register_directory(self) -> None:
        view = require_sharing()
        transport = await self.transport_for(view["server_url"], view["backend"])
        await transport.register_directory(
            display_name=self.identity.display_name,
            handle="",
            sign_pub=b64encode(self.identity.sign_pub),
            kx_pub=b64encode(self.identity.kx_pub),
        )

    async def add_colleague(self, local_thread_id: str, member_id: str, role: str = "editor") -> dict[str, Any]:
        row = self._require_role(local_thread_id, "owner")
        if role not in ("owner", "editor", "viewer"):
            raise SyncError("unknown role")
        people = await self.directory(member_id)
        target = next((p for p in people if p.get("member_id") == member_id), None)
        if target is None or not target.get("kx_pub"):
            raise SyncError("that colleague is not in the directory")
        epoch = int(row["key_epoch"])
        key = self.store.get_key(row["remote_thread_id"], epoch)
        if key is None:
            raise SyncError("this install does not have the current thread key")
        wrap = self._wrap(
            key, row["remote_thread_id"], epoch, member_id, b64decode(str(target["kx_pub"])),
        )
        transport = await self.transport_for(row["server_url"], row["backend"])
        await transport.add_member(
            row["remote_thread_id"],
            member_id=member_id,
            role=role,
            wrap=wrap,
            epoch=epoch,
            sign_pub=str(target.get("sign_pub") or ""),
            kx_pub=str(target.get("kx_pub") or ""),
            display_name=str(target.get("display_name") or ""),
        )
        self.store.audit(row["remote_thread_id"], "add", self.identity.member_id, {
            "member_id": member_id, "role": role,
        })
        await self._refresh_members(row, transport)
        return self.share_view(local_thread_id)

    def mark_agent_running(self, local_thread_id: str, agent_name: str) -> None:
        self._agent_running[local_thread_id] = agent_name

    def clear_agent_running(self, local_thread_id: str) -> None:
        self._agent_running.pop(local_thread_id, None)

    def running_agent(self, local_thread_id: str) -> str:
        return self._agent_running.get(local_thread_id, "")

    async def heartbeat(self, local_thread_id: str, *, state: str = "online", agent_name: str = "") -> None:
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            return
        running = self.running_agent(local_thread_id)
        if running and state != "agent_running":
            state = "agent_running"
            agent_name = running
        transport = await self.transport_for(row["server_url"], row["backend"])
        await transport.presence(
            row["remote_thread_id"], state=state, agent_name=agent_name,
        )

    async def presence_view(self, local_thread_id: str) -> list[dict[str, Any]]:
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            link = self.store.link_by_side(local_thread_id)
            if link is None:
                return []
            row = self.store.thread_by_local(str(link["group_thread_id"]))
            if row is None:
                return []
        transport = await self.transport_for(row["server_url"], row["backend"])
        return await transport.list_presence(row["remote_thread_id"])

    async def accept_memberships(self) -> list[str]:
        """Open local threads for rooms this member was added to directly."""
        view = require_sharing()
        if not view.get("enabled"):
            return []
        transport = await self.transport_for(view["server_url"], view["backend"])
        await self.register_directory()
        opened: list[str] = []
        for item in await transport.memberships():
            remote_id = str(item.get("thread_id") or "")
            if not remote_id or self.store.thread_by_remote(remote_id) is not None:
                continue
            from switchbay import conversations
            from .group import force_act_off
            local_id = conversations.new_thread(self.workspace, "Shared thread")
            force_act_off(self.workspace, local_id)
            self.store.upsert_thread(
                local_thread_id=local_id,
                remote_thread_id=remote_id,
                backend=view["backend"],
                server_url=view["server_url"],
                role=str(item.get("role") or "viewer"),
                key_epoch=int(item.get("epoch") or 1),
            )
            await self.pull(local_id)
            opened.append(local_id)
        return opened

    def _require_role(self, local_thread_id: str, role: str) -> dict[str, Any]:
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            raise SyncError("thread is not shared")
        if row["role"] != role:
            raise SyncError(f"this action needs the {role} role", code="forbidden", status=403)
        return row

    async def _refresh_members(self, row: dict[str, Any], transport: SyncTransport) -> None:
        try:
            remote = await transport.list_members(row["remote_thread_id"])
        except SyncDenied:
            self.store.set_role_epoch(row["remote_thread_id"], role="revoked")
            raise
        for member in remote:
            self.store.upsert_member(row["remote_thread_id"], {
                "member_id": member["member_id"],
                "role": member["role"],
                "sign_pub": b64decode(member["sign_pub"]) if member.get("sign_pub") else b"",
                "kx_pub": b64decode(member["kx_pub"]) if member.get("kx_pub") else b"",
                "kind": member.get("kind") or "person",
                "editor_id": member.get("editor_id"),
                "display_name": member.get("display_name") or "",
                "status": member.get("status") or "active",
            })
            if member["member_id"] == self.identity.member_id:
                row["role"] = member["role"] if member.get("status") == "active" else "revoked"
                self.store.set_role_epoch(row["remote_thread_id"], role=row["role"])

    async def _grant_missing(self, row: dict[str, Any], transport: SyncTransport) -> None:
        epoch = int(row["key_epoch"])
        key = self.store.get_key(row["remote_thread_id"], epoch)
        if key is None:
            return
        wraps: dict[str, str] = {}
        for member in self.store.members(row["remote_thread_id"]):
            if member["status"] != "active" or member["kind"] != "person":
                continue
            if not member["kx_pub"]:
                continue
            wraps[member["member_id"]] = self._wrap(
                key, row["remote_thread_id"], epoch, member["member_id"], bytes(member["kx_pub"]),
            )
        if wraps:
            await transport.put_wraps(row["remote_thread_id"], epoch, wraps)

    async def _pull_keys(self, row: dict[str, Any], transport: SyncTransport) -> None:
        wraps = await transport.get_wraps(row["remote_thread_id"])
        highest = int(row["key_epoch"])
        for item in wraps:
            epoch = int(item["epoch"])
            if self.store.get_key(row["remote_thread_id"], epoch) is not None:
                highest = max(highest, epoch)
                continue
            try:
                key = unwrap_thread_key(
                    b64decode(item["wrap"]),
                    self.identity.kx_private,
                    thread_id=row["remote_thread_id"],
                    epoch=epoch,
                    recipient_id=self.identity.member_id,
                )
            except SyncError:
                log.info("could not unwrap epoch %s", epoch)
                continue
            self.store.put_key(row["remote_thread_id"], epoch, key)
            highest = max(highest, epoch)
        if highest != int(row["key_epoch"]):
            row["key_epoch"] = highest
            self.store.set_role_epoch(row["remote_thread_id"], key_epoch=highest)
            self.store.audit(row["remote_thread_id"], "rotate", self.identity.member_id, {"epoch": highest})

    def _skip_event(
        self, remote_id: str, event: dict[str, Any], seq: int, epoch: int, client_id: str,
    ) -> None:
        """Remember an event this member can never decrypt."""
        if not client_id:
            return
        self.store.insert_log(
            remote_thread_id=remote_id,
            seq=seq or None,
            client_id=client_id,
            key_epoch=epoch,
            sender_id=str(event.get("sender_id") or ""),
            sender_kind=str(event.get("sender_kind") or "person"),
            plaintext=None,
            status="skipped",
        )

    def _apply_event(self, row: dict[str, Any], event: dict[str, Any]) -> dict[str, Any] | None:
        client_id = str(event.get("client_id") or "")
        existing = self.store.log_row(client_id) if client_id else None
        if existing is not None and existing.get("status") in ("sent", "queued", "received"):
            if event.get("seq"):
                self.store.mark_sent(client_id, int(event["seq"]))
            return None
        epoch = int(event.get("key_epoch") or 0)
        key = self.store.get_key(row["remote_thread_id"], epoch)
        if key is None:
            return None
        try:
            nonce = b64decode(str(event.get("nonce") or ""))
            ciphertext = b64decode(str(event.get("ciphertext") or ""))
            sender_id = str(event.get("sender_id") or "")
            sender_kind = str(event.get("sender_kind") or "person")
            signed = event_signing_bytes(
                thread_id=row["remote_thread_id"],
                client_id=client_id,
                key_epoch=epoch,
                sender_id=sender_id,
                sender_kind=sender_kind,
                nonce=nonce,
                ciphertext=ciphertext,
            )
            self._verify_event(row["remote_thread_id"], event, signed)
            raw = open_sealed(
                key, nonce, ciphertext,
                message_aad(row["remote_thread_id"], epoch, client_id, sender_id),
            )
            payload = json.loads(raw.decode("utf-8"))
        except (SyncError, json.JSONDecodeError, UnicodeDecodeError):
            log.info("skipped an undecryptable sync event %s", client_id)
            return None
        text = str(payload.get("text") or "")
        name = str(payload.get("agent_name") or payload.get("sender_name") or sender_id)
        payload_kind = str(payload.get("kind") or "")
        if payload_kind == "local_thread_meta":
            meta = payload.get("local_thread") if isinstance(payload.get("local_thread"), dict) else {}
            if sender_id != self.identity.member_id and meta.get("local_id"):
                self.store.put_peer_local(
                    group_thread_id=row["local_thread_id"],
                    member_id=sender_id,
                    local_id=str(meta.get("local_id") or ""),
                    title=str(meta.get("title") or ""),
                    visibility=str(meta.get("visibility") or "private"),
                )
            self.store.insert_log(
                remote_thread_id=row["remote_thread_id"],
                seq=int(event["seq"]) if event.get("seq") else None,
                client_id=client_id,
                key_epoch=epoch,
                sender_id=sender_id,
                sender_kind=sender_kind,
                plaintext=text,
                status="received",
            )
            return {
                "local_thread_id": row["local_thread_id"],
                "text": text,
                "summary": "",
                "kind": "system",
                "sender_id": sender_id,
                "sender_kind": sender_kind,
                "sender_name": name,
                "seq": event.get("seq"),
                "client_id": client_id,
                "payload_kind": "local_thread_meta",
            }
        if payload_kind == "agent_invoke":
            self.store.insert_log(
                remote_thread_id=row["remote_thread_id"],
                seq=int(event["seq"]) if event.get("seq") else None,
                client_id=client_id,
                key_epoch=epoch,
                sender_id=sender_id,
                sender_kind=sender_kind,
                plaintext=text,
                status="received",
            )
            return {
                "local_thread_id": row["local_thread_id"],
                "text": text,
                "summary": "",
                "kind": "system",
                "sender_id": sender_id,
                "sender_kind": sender_kind,
                "sender_name": name,
                "seq": event.get("seq"),
                "client_id": client_id,
                "payload_kind": "agent_invoke",
                "profile_id": str(payload.get("profile_id") or ""),
            }
        if payload_kind == "agent_profile":
            profile = payload.get("profile") if isinstance(payload.get("profile"), dict) else {}
            if profile.get("id") and profile.get("name"):
                self.store.put_profile(row["remote_thread_id"], profile)
            self.store.insert_log(
                remote_thread_id=row["remote_thread_id"],
                seq=int(event["seq"]) if event.get("seq") else None,
                client_id=client_id,
                key_epoch=epoch,
                sender_id=sender_id,
                sender_kind=sender_kind,
                plaintext=text,
                status="received",
            )
            return {
                "local_thread_id": row["local_thread_id"],
                "text": text,
                "summary": f"shared agent {profile.get('name') or ''}".strip(),
                "kind": "system",
                "sender_id": sender_id,
                "sender_kind": sender_kind,
                "sender_name": name,
                "seq": event.get("seq"),
                "client_id": client_id,
                "payload_kind": "agent_profile",
                "profile": profile,
            }
        summary = text
        remote = sender_id != self.identity.member_id or sender_kind == "agent"
        if remote:
            summary = f"{name}: {text}" if text else name
        kind = "assistant" if sender_kind == "agent" or payload_kind == "assistant" else "user"
        if payload.get("explicit_trace"):
            kind = "user"
            summary = f"shared trace from {name}: {text}"
        from switchbay import conversations
        conversations.append_event(
            self.workspace,
            row["local_thread_id"],
            kind,
            summary,
            source="sync",
            actor=name,
            payload={
                "shared": True,
                "untrusted": remote,
                "sender_id": sender_id,
                "sender_kind": sender_kind,
                "sender_name": name,
                "invoked_by": payload.get("invoked_by") or "",
                "profile_id": payload.get("profile_id") or "",
                "key_epoch": epoch,
                "seq": event.get("seq"),
                "client_id": client_id,
                "attachments": payload.get("attachments") or [],
            },
            ref_id=client_id,
        )
        self.store.insert_log(
            remote_thread_id=row["remote_thread_id"],
            seq=int(event["seq"]) if event.get("seq") else None,
            client_id=client_id,
            key_epoch=epoch,
            sender_id=sender_id,
            sender_kind=sender_kind,
            plaintext=text,
            status="received",
        )
        return {
            "local_thread_id": row["local_thread_id"],
            "text": text,
            "summary": summary,
            "kind": kind,
            "sender_id": sender_id,
            "sender_kind": sender_kind,
            "sender_name": name,
            "seq": event.get("seq"),
            "client_id": client_id,
            "attachments": payload.get("attachments") or [],
            "invoked_by": payload.get("invoked_by") or "",
            "untrusted": remote,
            "payload_kind": payload_kind,
        }

    def _verify_event(self, remote_id: str, event: dict[str, Any], signed: bytes) -> None:
        signature = b64decode(str(event.get("signature") or ""))
        sender_kind = str(event.get("sender_kind") or "person")
        if sender_kind == "agent":
            cert = str(event.get("agent_cert") or "")
            editor_id = str(event.get("editor_id") or "")
            editor = next(
                (m for m in self.store.members(remote_id) if m["member_id"] == editor_id),
                None,
            )
            if editor is None or not editor["sign_pub"]:
                raise SyncError("agent editor is not a member")
            from .crypto import verify_agent_cert
            body = verify_agent_cert(cert, thread_id=remote_id, editor_sign_pub=bytes(editor["sign_pub"]))
            if str(body.get("agent_id") or "") != str(event.get("sender_id") or ""):
                raise SyncError("agent id does not match the sender")
            verify_signature(b64decode(str(body["agent_sign_pub"])), signed, signature)
            return
        sender = next(
            (m for m in self.store.members(remote_id) if m["member_id"] == event.get("sender_id")),
            None,
        )
        if sender is None or not sender["sign_pub"]:
            raise SyncError("sender is not a member")
        verify_signature(bytes(sender["sign_pub"]), signed, signature)

    def _relay_view(self, remote_thread_id: str, server_url: str) -> dict[str, Any]:
        state = self.store.relay_state(remote_thread_id) or {}
        return {
            "active_url": state.get("active_url") or server_url,
            "generation": int(state.get("generation") or 1),
            "replica_seq": int(state.get("replica_seq") or self.store.replica_seq(remote_thread_id)),
            "role": state.get("role") or "participant",
            "standbys": state.get("standbys") or [],
            "ask_hosts": bool(state.get("ask_hosts")),
            "host_request_id": state.get("host_request_id") or "",
            "published": (state.get("role") or "") == "relay",
        }

    async def replicate_thread(self, local_thread_id: str) -> dict[str, Any]:
        """Copy the encrypted log while the active relay is reachable."""
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            return {}
        transport = await self.transport_for(row["server_url"], row["backend"])
        events = await transport.fetch_since(row["remote_thread_id"], 0)
        highest = self.store.put_replica_events(row["remote_thread_id"], events)
        view = {}
        if hasattr(transport, "relay_view"):
            view = await transport.relay_view(row["remote_thread_id"])
        from .hosting import learned_self_host, sharing_origin, this_machine_hosts_thread
        from .relay import tailnet_sync_url
        saved = effective()
        self_host = learned_self_host()
        hosts = this_machine_hosts_thread(
            row["server_url"],
            saved_url=str(saved.get("server_url") or ""),
            origin=sharing_origin(saved),
            self_host=self_host,
        )
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        role = "relay" if hosts or state.get("role") == "relay" else "replica"
        # Joining never publishes. A replica stays unpublished until this
        # machine is the active relay.
        if role == "replica":
            role = "replica"
        standbys = list(view.get("standbys") or [])
        already_published = hosts or state.get("role") == "relay" or self.store.any_active_relay()
        if hasattr(transport, "put_host_cap"):
            from .relay import running_tailscale_for_switchbay
            await transport.put_host_cap(
                row["remote_thread_id"],
                self._can_host(),
            )
            if hasattr(transport, "relay_view"):
                view = await transport.relay_view(row["remote_thread_id"])
        if self_host and hasattr(transport, "put_member_addr"):
            # Record this member's own address for later discovery. This
            # does not publish a replica and is not a failover standby.
            await transport.put_member_addr(row["remote_thread_id"], self.public_sync_url() or tailnet_sync_url(self_host))
        if already_published and self_host and row.get("role") == "owner" and hasattr(transport, "put_standby"):
            # Advertise only when this machine already publishes sync.
            # Joining alone does not publish and does not advertise.
            url = tailnet_sync_url(self_host)
            await transport.put_standby(row["remote_thread_id"], url)
            if not any(item.get("url") == url for item in standbys):
                standbys.append({"member_id": self.identity.member_id, "url": url})
        member_addrs = list(view.get("member_addrs") or [])
        redirect = str(view.get("relay_url") or "").strip().rstrip("/")
        generation = int(view.get("generation") or state.get("generation") or 1)
        if redirect and redirect != str(row["server_url"]).rstrip("/") and generation >= int(state.get("generation") or 1):
            self.store.set_thread_server_url(row["remote_thread_id"], redirect)
            row["server_url"] = redirect
        await self._read_host_requests(row, view)
        state = self.store.relay_state(row["remote_thread_id"]) or state
        self.store.put_relay_state(
            row["remote_thread_id"],
            active_url=row["server_url"],
            generation=int(view.get("generation") or state.get("generation") or 1),
            replica_seq=highest,
            role=role,
            standbys=standbys,
            host_request_id=state.get("host_request_id"),
            ask_hosts=bool(state.get("ask_hosts")),
            member_addrs=member_addrs,
            host_caps=list(view.get("host_caps") or []) or None,
            members=list(view.get("members") or []) or None,
            key_epoch=int(view.get("key_epoch") or row.get("key_epoch") or 1),
        )
        self._remember_members(row["remote_thread_id"])
        return self._relay_view(row["remote_thread_id"], row["server_url"])

    async def _failover_thread(self, row: dict[str, Any]) -> bool:
        from .relay import failover_plan, probe_relay
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        standbys = list(state.get("standbys") or [])
        min_seq = max(int(row.get("last_seq") or 0), int(state.get("replica_seq") or 0))

        def factory(url: str):
            return build(row["backend"], server_url=url, identity=self.identity)

        probes: dict[str, dict[str, Any] | None] = {}
        for item in standbys:
            url = str(item.get("url") or "").rstrip("/")
            if url:
                probes[url] = await probe_relay(url, row["remote_thread_id"], factory)

        for item in state.get("member_addrs") or []:
            url = str(item.get("url") or "").rstrip("/")
            if not url or url in probes:
                continue
            info = await probe_relay(url, row["remote_thread_id"], factory)
            if not info or str(info.get("mode") or "") != "active":
                continue
            if int(info.get("generation") or 0) <= int(state.get("generation") or 1):
                continue
            if int(info.get("last_seq") or 0) < min_seq:
                continue
            self.store.set_thread_server_url(row["remote_thread_id"], url)
            self.store.put_relay_state(
                row["remote_thread_id"],
                active_url=url,
                generation=int(info.get("generation") or 1),
                replica_seq=int(state.get("replica_seq") or 0),
                role="participant",
                standbys=standbys,
                ask_hosts=False,
            )
            self._transport = None
            return True
        plan = failover_plan(
            active_url=row["server_url"],
            active_reachable=False,
            standbys=standbys,
            min_seq=min_seq,
            probe=lambda url: probes.get(url.rstrip("/")),
        )
        if plan["action"] == "failover":
            new_url = str(plan["url"])
            promoted = await self._promote_standby(row, new_url, int(state.get("generation") or 1), min_seq)
            if promoted is None:
                return False
            self.store.set_thread_server_url(row["remote_thread_id"], new_url)
            role = "relay" if self._url_is_this_machine(new_url) else "participant"
            self.store.put_relay_state(
                row["remote_thread_id"],
                active_url=new_url,
                generation=int(promoted.get("generation") or state.get("generation") or 1),
                replica_seq=int(state.get("replica_seq") or 0),
                role=role,
                standbys=standbys,
                ask_hosts=False,
            )
            self._transport = None
            return True
        await self._collect_host_requests(row, standbys)
        from .relay import consider_host_request, fallback_request_id, running_tailscale_for_switchbay
        state = self.store.relay_state(row["remote_thread_id"]) or state
        if not state.get("host_request_id"):
            request_id = fallback_request_id(row["remote_thread_id"], int(state.get("generation") or 1))
            await self._store_local_host_request(row, request_id)
            state = dict(state)
            state["host_request_id"] = request_id
        offer = consider_host_request(running_tailscale=running_tailscale_for_switchbay()) == "offer"
        self.store.put_relay_state(
            row["remote_thread_id"],
            active_url=row["server_url"],
            generation=int(state.get("generation") or 1),
            replica_seq=int(state.get("replica_seq") or 0),
            role=state.get("role") or "participant",
            standbys=standbys,
            host_request_id=state.get("host_request_id"),
            ask_hosts=offer,
        )
        return False

    async def ask_members_to_host(self, local_thread_id: str) -> dict[str, Any]:
        """Ask members of this thread. Skipped machines are not reported."""
        from .relay import consider_host_request, new_request_id, running_tailscale_for_switchbay, visible_accepts
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            raise SyncError("thread is not shared")
        from .relay import fallback_request_id
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        request_id = str(state.get("host_request_id") or "") or fallback_request_id(
            row["remote_thread_id"], int(state.get("generation") or 1),
        )
        targets = [str(row["server_url"])]
        for item in state.get("standbys") or []:
            url = str(item.get("url") or "")
            if url and url not in targets:
                targets.append(url)
        try:
            from .local_replica import ensure_local_replica_server, replica_server_running
            if replica_server_running():
                targets.append(await ensure_local_replica_server())
        except RuntimeError:
            pass
        for url in targets:
            try:
                transport = build(row["backend"], server_url=url, identity=self.identity)
                await transport.connect()
                try:
                    if hasattr(transport, "put_host_request"):
                        await transport.put_host_request(row["remote_thread_id"], request_id)
                finally:
                    await transport.close()
            except (SyncError, SyncOffline):
                continue
        # Local recipient check happens on each machine. This install
        # records the ask; it does not learn who ignored it.
        self.store.put_relay_state(
            row["remote_thread_id"],
            active_url=row["server_url"],
            generation=int(state.get("generation") or 1),
            replica_seq=int(state.get("replica_seq") or 0),
            role=state.get("role") or "participant",
            standbys=state.get("standbys") or [],
            host_request_id=request_id,
            ask_hosts=True,
        )
        local = consider_host_request(running_tailscale=running_tailscale_for_switchbay())
        return {
            "request_id": request_id,
            "asked": True,
            "local": local,
            "accepts": visible_accepts([]),
        }

    def consider_local_host_request(self) -> str:
        from .relay import consider_host_request, running_tailscale_for_switchbay
        return consider_host_request(running_tailscale=running_tailscale_for_switchbay())

    async def accept_hosting(self, local_thread_id: str) -> dict[str, Any]:
        """Become the relay. The owner is prompted to share tailnet access."""
        from .hosting import learned_self_host
        from .local_replica import ensure_local_replica_server
        from .relay import consider_host_request, running_tailscale_for_switchbay, tailnet_sync_url
        if consider_host_request(running_tailscale=self._can_host()) != "offer":
            raise SyncError("this machine is not running Tailscale for Switch Bay")
        row = self.store.thread_by_local(local_thread_id)
        if row is None:
            raise SyncError("thread is not shared")
        if row.get("role") not in ("owner", "editor"):
            raise SyncError("only an owner or editor can accept hosting")
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        request_id = str(state.get("host_request_id") or "")
        if not request_id:
            raise SyncError("accepting hosting needs a pending host request")
        replica_seq = self.store.replica_seq(row["remote_thread_id"])
        if replica_seq < int(row.get("last_seq") or 0):
            raise SyncError("this replica does not have the full log")
        self_host = learned_self_host()
        public = self.public_sync_url()
        if not public:
            raise SyncError("this machine has no tailnet sync address")
        winner = await self._existing_host_winner(row, request_id)
        if winner and winner != self.identity.member_id:
            raise SyncError("that host request was already accepted")
        # Claim on the current relay before promoting. That relay is the
        # one place every member can still reach while it is up.
        relay_claimed = False
        try:
            current = await self.transport_for(row["server_url"], row["backend"])
            await self._refresh_members(row, current)
            if row.get("role") not in ("owner", "editor"):
                raise SyncError("only an owner or editor can accept hosting")
            if hasattr(current, "put_host_request"):
                await current.put_host_request(row["remote_thread_id"], request_id)
            if hasattr(current, "accept_host_request"):
                await current.accept_host_request(row["remote_thread_id"], request_id, public)
            relay_claimed = True
        except SyncOffline:
            relay_claimed = False
        except SyncDenied:
            self.store.set_role_epoch(row["remote_thread_id"], role="revoked")
            raise SyncError("a removed member cannot become the relay")
        except SyncError as exc:
            if getattr(exc, "code", "") == "revoked":
                self.store.set_role_epoch(row["remote_thread_id"], role="revoked")
                raise SyncError("a removed member cannot become the relay") from exc
            if getattr(exc, "code", "") == "already_accepted" or "already accepted" in str(exc):
                raise SyncError("that host request was already accepted") from exc
            raise
        if not relay_claimed:
            confirmed = await self._confirm_membership_while_relay_down(row)
            row = self.store.thread_by_local(local_thread_id) or row
            if row.get("role") not in ("owner", "editor"):
                raise SyncError("a removed member cannot become the relay")
            await self._claim_offline_host(row, request_id, confirmed=confirmed)
        if not self._holds_snapshot_key(row):
            raise SyncError("this member does not hold the current thread key")
        local_url = await self._ensure_replica()
        await self._seed_local_replica(row, local_url)
        transport = build(row["backend"], server_url=local_url, identity=self.identity)
        await transport.connect()
        try:
            await transport.put_host_request(row["remote_thread_id"], request_id)
            state = self.store.relay_state(row["remote_thread_id"]) or {}
            promoted = await transport.promote_relay(
                row["remote_thread_id"],
                generation=int(state.get("generation") or 1),
                min_seq=int(row.get("last_seq") or 0),
            )
        finally:
            await transport.close()
        if relay_claimed:
            try:
                current = await self.transport_for(row["server_url"], row["backend"])
                if hasattr(current, "demote_relay"):
                    await current.demote_relay(row["remote_thread_id"], public)
            except (SyncError, SyncOffline):
                pass
        if request_id and public:
            local = build(row["backend"], server_url=local_url, identity=self.identity)
            await local.connect()
            try:
                await local.accept_host_request(row["remote_thread_id"], request_id, public)
            finally:
                await local.close()
            for item in state.get("standbys") or []:
                url = str(item.get("url") or "")
                if not url:
                    continue
                try:
                    peer = build(row["backend"], server_url=url, identity=self.identity)
                    await peer.connect()
                    try:
                        await peer.accept_host_request(row["remote_thread_id"], request_id, public)
                    finally:
                        await peer.close()
                except (SyncError, SyncOffline):
                    continue
        previous = str(row["server_url"] or "").rstrip("/")
        standbys = list(state.get("standbys") or [])
        # This install keeps talking to the local listener. Other members
        # use the tailnet URL.
        self.store.set_thread_server_url(row["remote_thread_id"], local_url)
        self.store.put_relay_state(
            row["remote_thread_id"],
            active_url=public or local_url,
            generation=int(promoted.get("generation") or 1),
            replica_seq=replica_seq,
            role="relay",
            standbys=standbys,
            host_request_id=request_id or None,
            ask_hosts=False,
            previous_relay_url=previous if previous != local_url else "",
        )
        yielded = await self._yield_if_another_relay_won(row, request_id, public)
        if yielded:
            raise SyncError("that host request was already accepted")
        return {
            **self.share_view(local_thread_id),
            "share_tailnet_access": True,
            "relay_url": public or local_url,
            "notice": (
                "Share access to this machine on your tailnet so the other "
                "members can reach the sync server. Switch Bay does not change "
                "tailnet policy."
            ),
        }

    async def move_relay(self, local_thread_id: str, member_id: str, relay_url: str) -> dict[str, Any]:
        """Move the relay after confirming the new relay has the log.

        Ownership transfer stays a role change. This only moves message order.
        """
        row = self._require_role(local_thread_id, "owner")
        url = relay_url.strip().rstrip("/")
        if not url:
            raise SyncError("choose the new relay URL")
        transport = build(row["backend"], server_url=url, identity=self.identity)
        await transport.connect()
        try:
            view = await transport.relay_view(row["remote_thread_id"])
            if int(view.get("last_seq") or 0) < int(row.get("last_seq") or 0):
                raise SyncError("the new relay does not have the full log")
            promoted = await transport.promote_relay(
                row["remote_thread_id"],
                generation=int(view.get("generation") or 1),
                min_seq=int(row.get("last_seq") or 0),
            )
        finally:
            await transport.close()
        try:
            current = await self.transport_for(row["server_url"], row["backend"])
            if hasattr(current, "demote_relay"):
                await current.demote_relay(row["remote_thread_id"], url)
        except (SyncError, SyncOffline):
            pass
        self.store.set_thread_server_url(row["remote_thread_id"], url)
        self.store.audit(row["remote_thread_id"], "relay", self.identity.member_id, {
            "member_id": member_id,
            "url": url,
        })
        self.store.put_relay_state(
            row["remote_thread_id"],
            active_url=url,
            generation=int(promoted.get("generation") or 1),
            replica_seq=int(row.get("last_seq") or 0),
            role="participant",
            standbys=(self.store.relay_state(row["remote_thread_id"]) or {}).get("standbys") or [],
        )
        self._transport = None
        return self.share_view(local_thread_id)

    async def _seed_local_replica(self, row: dict[str, Any], local_url: str) -> None:
        events = self.store.replica_events(row["remote_thread_id"])
        members = []
        for member in self.store.members(row["remote_thread_id"]):
            members.append({
                "member_id": member["member_id"],
                "role": member["role"],
                "sign_pub": b64encode(bytes(member["sign_pub"])) if member.get("sign_pub") else "",
                "kx_pub": b64encode(bytes(member["kx_pub"])) if member.get("kx_pub") else "",
                "kind": member.get("kind") or "person",
                "editor_id": member.get("editor_id") or "",
                "display_name": member.get("display_name") or "",
                "status": member.get("status") or "active",
            })
        transport = build(row["backend"], server_url=local_url, identity=self.identity)
        await transport.connect()
        try:
            await transport.import_replica(row["remote_thread_id"], {
                "epoch": int(row["key_epoch"]),
                "members": members,
                "events": events,
                "wraps": await self._replica_wraps(row),
            })
        finally:
            await transport.close()

    def _holds_snapshot_key(self, row: dict[str, Any]) -> bool:
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        epoch = int(state.get("key_epoch") or row.get("key_epoch") or 1)
        if int(row.get("key_epoch") or 0) < epoch:
            return False
        return self.store.get_key(row["remote_thread_id"], epoch) is not None

    async def _offer_membership_replica(self, row: dict[str, Any]) -> None:
        """Keep membership readable after the relay stops.

        The listener stays a replica. It does not accept posts and it is
        not published merely because the relay stopped.
        """
        if row.get("role") != "owner":
            return
        from .local_replica import ensure_local_replica_server
        try:
            local_url = await ensure_local_replica_server(port=self.sync_listen_port())
            await self._seed_local_replica(row, local_url)
        except (RuntimeError, SyncError, SyncOffline, OSError):
            return

    async def _confirm_membership_while_relay_down(self, row: dict[str, Any]) -> None:
        """Refresh membership from any member that still answers.

        A removed member who did not pull still has an old local role.
        A reachable member who saw the removal can refuse that member.
        """
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        urls = [str(row.get("server_url") or ""), self.public_sync_url()]
        urls.extend(str(item.get("url") or "") for item in (state.get("member_addrs") or []))
        urls.extend(str(item.get("url") or "") for item in (state.get("standbys") or []))
        seen: set[str] = set()
        newest_epoch = int(row.get("key_epoch") or 1)
        newest_members: list[dict[str, Any]] = []
        answered = False
        for raw in urls:
            url = str(raw or "").rstrip("/")
            if not url or url in seen or self._url_is_this_machine(url):
                continue
            seen.add(url)
            loopback = self._same_machine_loopback_url(url)
            if loopback and loopback not in seen and not self._url_is_this_machine(loopback):
                urls.append(loopback)
            try:
                import asyncio
                transport = build(row["backend"], server_url=url, identity=self.identity)
                await asyncio.wait_for(transport.connect(), timeout=1)
                try:
                    await self._refresh_members(row, transport)
                    await self._pull_keys(row, transport)
                    if hasattr(transport, "relay_view"):
                        view = await transport.relay_view(row["remote_thread_id"])
                        epoch = int(view.get("key_epoch") or 0)
                        if epoch > newest_epoch:
                            newest_epoch = epoch
                        if view.get("members"):
                            newest_members = list(view.get("members") or [])
                    answered = True
                finally:
                    await transport.close()
            except SyncDenied:
                self.store.set_role_epoch(row["remote_thread_id"], role="revoked")
                row["role"] = "revoked"
                raise SyncError("a removed member cannot become the relay")
            except SyncError as exc:
                if getattr(exc, "code", "") == "revoked" or "removed" in str(exc):
                    self.store.set_role_epoch(row["remote_thread_id"], role="revoked")
                    row["role"] = "revoked"
                    raise SyncError("a removed member cannot become the relay") from exc
            except (SyncOffline, TimeoutError, OSError):
                continue
        if row.get("role") == "owner":
            await self._offer_membership_replica(row)
        if row.get("role") == "revoked":
            raise SyncError("a removed member cannot become the relay")
        if newest_members:
            self.store.put_relay_state(
                row["remote_thread_id"],
                active_url=str(state.get("active_url") or row.get("server_url") or ""),
                generation=int(state.get("generation") or 1),
                replica_seq=int(state.get("replica_seq") or 0),
                role=str(state.get("role") or "participant"),
                members=newest_members,
                key_epoch=newest_epoch,
            )
        if newest_epoch > int(row.get("key_epoch") or 1) and self.store.get_key(row["remote_thread_id"], newest_epoch) is None:
            raise SyncError("a removed member cannot become the relay")
        return answered

    async def _claim_offline_host(self, row: dict[str, Any], request_id: str, *, confirmed: bool = True) -> None:
        """Accept while the relay is down, without needing the new relay yet."""
        from .relay import host_succession, host_takeover_seconds
        if row.get("role") not in ("owner", "editor"):
            raise SyncError("only an owner or editor can accept hosting")
        if not self._holds_snapshot_key(row):
            raise SyncError("a removed member cannot become the relay")
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        members = list(state.get("members") or []) or self.store.members(row["remote_thread_id"])
        epoch = int(state.get("key_epoch") or row.get("key_epoch") or 1)
        # A snapshot from before a removal still lists the removed member.
        # Only a member who holds the snapshot epoch may use that snapshot.
        if int(row.get("key_epoch") or 0) != epoch:
            raise SyncError("that host request was already accepted")
        order = host_succession(members, state.get("host_caps") or [])
        me = self.identity.member_id
        if me not in order:
            raise SyncError("a removed member cannot become the relay")
        earlier = order[:order.index(me)]
        if not earlier:
            if row.get("role") == "editor" and not confirmed:
                import time
                asked_at = float(state.get("host_asked_at") or 0)
                if not asked_at or (time.time() - asked_at) < host_takeover_seconds():
                    raise SyncError("a removed member cannot become the relay")
            return
        # A later member may take over when no earlier member accepted.
        # The first successful accept stays the only relay.
        if not earlier:
            raise SyncError("that host request was already accepted")
        asked_at = float(state.get("host_asked_at") or 0)
        delay = host_takeover_seconds()
        import time
        if asked_at and (time.time() - asked_at) < delay:
            raise SyncError("that host request was already accepted")
        if delay and not asked_at:
            raise SyncError("that host request was already accepted")
        copied = await self._copy_earlier_relay_log(row, earlier, state)
        if copied == "active":
            raise SyncError("that host request was already accepted")
        if copied == "unreachable" and await self._earlier_relay_accepted(row, request_id, earlier, state):
            # The earlier member already accepted. Do not replace that
            # relay while it cannot be read, and do not drop its posts.
            raise SyncError("that host request was already accepted")

    async def _earlier_relay_accepted(
        self,
        row: dict[str, Any],
        request_id: str,
        earlier: list[str],
        state: dict[str, Any],
    ) -> bool:
        """True when a reachable server shows an earlier member already accepted."""
        urls = [str(row.get("server_url") or "")]
        urls.extend(str(item.get("url") or "") for item in (state.get("member_addrs") or []))
        urls.extend(str(item.get("url") or "") for item in (state.get("standbys") or []))
        seen: set[str] = set()
        for raw in urls:
            url = str(raw or "").rstrip("/")
            if not url or url in seen:
                continue
            seen.add(url)
            candidates = [url]
            loopback = self._same_machine_loopback_url(url)
            if loopback and loopback not in candidates:
                candidates.append(loopback)
            view = None
            for candidate in candidates:
                try:
                    import asyncio
                    transport = build(row["backend"], server_url=candidate, identity=self.identity)
                    await asyncio.wait_for(transport.connect(), timeout=1)
                    try:
                        view = await transport.relay_view(row["remote_thread_id"])
                    finally:
                        await transport.close()
                    break
                except (SyncError, SyncOffline, TimeoutError, OSError):
                    continue
            if view is None:
                continue
            if str(view.get("mode") or "") == "active" and int(view.get("generation") or 1) > int(state.get("generation") or 1):
                return True
            for item in view.get("host_accepts") or []:
                if str(item.get("request_id") or "") == request_id and str(item.get("member_id") or "") in earlier:
                    return True
        return False

    def _takeover_without_earlier_log(
        self, earlier: list[str], state: dict[str, Any], row: dict[str, Any],
    ) -> bool:
        """Allow one successor to take over when the earlier relay cannot be read.

        The previous relay being down is why the host request exists. A
        different member who may already be hosting is not taken over
        until that relay can be read, so its posts are not dropped.
        """
        if self._earlier_member_unable(earlier, state):
            return True
        # The previous relay is down. The owner who hosted it may take
        # over only after that relay can be read. A different member who
        # may already be hosting is not replaced while that relay is unseen.
        previous = str(row.get("server_url") or "").rstrip("/")
        owner_ids = {
            str(member.get("member_id") or "")
            for member in (state.get("members") or [])
            if str(member.get("role") or "") == "owner"
        }
        if earlier and all(member_id in owner_ids for member_id in earlier):
            # The owner machine is down, so the owner did not become the relay.
            return True
        for item in state.get("member_addrs") or []:
            if str(item.get("member_id") or "") not in earlier:
                continue
            url = str(item.get("url") or "").rstrip("/")
            if url and previous and url == previous:
                return True
        return False

    def _earlier_member_unable(self, earlier: list[str], state: dict[str, Any]) -> bool:
        unable = {
            str(item.get("member_id") or "")
            for item in (state.get("host_caps") or [])
            if not item.get("capable")
        }
        return bool(earlier) and all(member_id in unable for member_id in earlier)

    async def _copy_earlier_relay_log(
        self,
        row: dict[str, Any],
        earlier: list[str],
        state: dict[str, Any],
    ) -> str:
        """Copy a reachable earlier relay. Return active, copied, or unreachable."""
        saw_reachable = False
        for item in state.get("member_addrs") or []:
            if str(item.get("member_id") or "") not in earlier:
                continue
            url = str(item.get("url") or "").rstrip("/")
            if not url:
                continue
            candidates = [url]
            loopback = self._same_machine_loopback_url(url)
            if loopback and loopback not in candidates:
                candidates.append(loopback)
            view = None
            events = None
            reached = ""
            for candidate in candidates:
                try:
                    import asyncio
                    transport = build(row["backend"], server_url=candidate, identity=self.identity)
                    await asyncio.wait_for(transport.connect(), timeout=1)
                    try:
                        view = await transport.relay_view(row["remote_thread_id"])
                        events = await transport.fetch_since(row["remote_thread_id"], 0)
                    finally:
                        await transport.close()
                    reached = candidate
                    break
                except (SyncError, SyncOffline, TimeoutError, OSError):
                    continue
            if view is None or events is None:
                continue
            url = reached
            saw_reachable = True
            self.store.put_replica_events(row["remote_thread_id"], events)
            if str(view.get("mode") or "") == "active":
                self.store.set_thread_server_url(row["remote_thread_id"], url)
                return "active"
        return "copied" if saw_reachable else "unreachable"

    async def _earlier_host_took_over(
        self,
        row: dict[str, Any],
        request_id: str,
        earlier: list[str],
        state: dict[str, Any],
    ) -> bool:
        urls = []
        for item in state.get("member_addrs") or []:
            if str(item.get("member_id") or "") in earlier:
                urls.append(str(item.get("url") or ""))
        for url in urls:
            if not url:
                continue
            try:
                transport = build(row["backend"], server_url=url, identity=self.identity)
                await transport.connect()
                try:
                    view = await transport.relay_view(row["remote_thread_id"])
                finally:
                    await transport.close()
            except (SyncError, SyncOffline):
                continue
            if str(view.get("mode") or "") == "active":
                return True
            for item in view.get("host_accepts") or []:
                if str(item.get("request_id") or "") == request_id and item.get("member_id") in earlier:
                    return True
        return False

    async def _yield_if_another_relay_won(
        self, row: dict[str, Any], request_id: str, public: str,
    ) -> bool:
        """If another published relay won this request, step down."""
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        my_gen = int(state.get("generation") or 1)
        my_id = self.identity.member_id
        winner_id = my_id
        winner_gen = my_gen
        winner_url = ""
        for item in state.get("member_addrs") or []:
            url = str(item.get("url") or "").rstrip("/")
            if not url or url == str(public or "").rstrip("/") or self._url_is_this_machine(url):
                continue
            try:
                transport = build(row["backend"], server_url=url, identity=self.identity)
                await transport.connect()
                try:
                    view = await transport.relay_view(row["remote_thread_id"])
                finally:
                    await transport.close()
            except (SyncError, SyncOffline):
                continue
            if str(view.get("mode") or "") != "active":
                continue
            gen = int(view.get("generation") or 1)
            acceptor = ""
            for accept in view.get("host_accepts") or []:
                if not request_id or str(accept.get("request_id") or "") == request_id:
                    acceptor = str(accept.get("member_id") or "")
                    break
            if not acceptor:
                acceptor = str(item.get("member_id") or "")
            better = gen > winner_gen or (gen == winner_gen and acceptor and acceptor < winner_id)
            if better:
                winner_id = acceptor or winner_id
                winner_gen = gen
                winner_url = url
        if not winner_url or winner_id == my_id:
            return False
        local_url = self.local_replica_url()
        try:
            local = build(row["backend"], server_url=local_url, identity=self.identity)
            await local.connect()
            try:
                # Step this relay down to the acceptance URL recorded here.
                # Other members follow the winner from the winner's address.
                await local.demote_relay(row["remote_thread_id"], public or winner_url)
            finally:
                await local.close()
        except (SyncError, SyncOffline):
            pass
        self.store.set_thread_server_url(row["remote_thread_id"], winner_url)
        self.store.put_relay_state(
            row["remote_thread_id"],
            active_url=winner_url,
            generation=winner_gen,
            replica_seq=int(state.get("replica_seq") or 0),
            role="participant",
            standbys=state.get("standbys") or [],
            host_request_id=request_id or None,
            ask_hosts=False,
            previous_relay_url=str(state.get("previous_relay_url") or ""),
        )
        self._transport = None
        return True

    async def _demote_returned_relay(self, row: dict[str, Any]) -> None:
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        if state.get("role") != "relay":
            return
        public = str(state.get("active_url") or "")
        request_id = str(state.get("host_request_id") or "")
        if not public or not request_id:
            return
        targets = [str(state.get("previous_relay_url") or "")]
        targets.extend(str(item.get("url") or "") for item in (state.get("standbys") or []))
        seen: set[str] = set()
        for raw in targets:
            url = str(raw or "").rstrip("/")
            if not url or url in seen or self._url_is_this_machine(url):
                continue
            seen.add(url)
            try:
                peer = build(row["backend"], server_url=url, identity=self.identity)
                await peer.connect()
                try:
                    view = await peer.relay_view(row["remote_thread_id"])
                    if str(view.get("mode") or "") != "active":
                        continue
                    if int(view.get("generation") or 1) >= int(state.get("generation") or 1):
                        continue
                    await peer.put_host_request(row["remote_thread_id"], request_id)
                    await peer.accept_host_request(row["remote_thread_id"], request_id, public)
                    await peer.demote_relay(row["remote_thread_id"], public)
                finally:
                    await peer.close()
            except (SyncError, SyncOffline):
                continue

    async def _discover_newer_relay(self, row: dict[str, Any]) -> bool:
        """Follow a newer active relay, and demote a returned old relay."""
        from .relay import probe_relay
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        try:
            transport = await self.transport_for(row["server_url"], row["backend"])
            view = await transport.relay_view(row["remote_thread_id"])
        except (SyncError, SyncOffline):
            return False
        current_gen = int(view.get("generation") or state.get("generation") or 1)

        def factory(url: str):
            return build(row["backend"], server_url=url, identity=self.identity)

        for item in state.get("member_addrs") or []:
            url = str(item.get("url") or "").rstrip("/")
            if not url or url == str(row["server_url"]).rstrip("/"):
                continue
            info = await probe_relay(url, row["remote_thread_id"], factory)
            if not info or str(info.get("mode") or "") != "active":
                continue
            if int(info.get("generation") or 0) <= current_gen:
                continue
            try:
                if hasattr(transport, "demote_relay"):
                    await transport.demote_relay(row["remote_thread_id"], url)
            except (SyncError, SyncOffline):
                pass
            self.store.set_thread_server_url(row["remote_thread_id"], url)
            row["server_url"] = url
            self._transport = None
            return True
        return False

    async def _follow_relay(self, row: dict[str, Any]) -> bool:
        try:
            transport = await self.transport_for(row["server_url"], row["backend"])
            view = await transport.relay_view(row["remote_thread_id"])
        except (SyncError, SyncOffline):
            return await self._failover_thread(row)
        redirect = str(view.get("relay_url") or "").strip().rstrip("/")
        if not redirect:
            return False
        if self._url_is_this_machine(redirect):
            from .relay import replica_listen_url
            redirect = replica_listen_url()
        self.store.set_thread_server_url(row["remote_thread_id"], redirect)
        row["server_url"] = redirect
        self._transport = None
        return True

    async def _thread_hosted_here(self, row: dict[str, Any]) -> bool:
        """Recover hosting for threads shared before the hosted flag existed."""
        from .hosting import is_loopback_url, learned_self_host, tailnet_host
        from .local_replica import local_sync_healthy
        from switchbay.tailscale_serve import configured_local_sync_port
        self_host = learned_self_host()
        if self_host and tailnet_host(row["server_url"]) == self_host:
            return True
        if not is_loopback_url(row["server_url"]):
            return False
        port = configured_local_sync_port()
        if not await local_sync_healthy(port):
            return False
        try:
            transport = build(
                row["backend"],
                server_url=f"http://127.0.0.1:{port}",
                identity=self.identity,
            )
            await transport.connect()
            try:
                view = await transport.relay_view(row["remote_thread_id"])
            finally:
                await transport.close()
        except (SyncError, SyncOffline):
            return False
        return str(view.get("mode") or "") == "active"

    def _same_machine_loopback_url(self, url: str) -> str:
        """Loopback URL for a member address that names this machine.

        A tailnet URL for this machine can be unresolved while the local
        listener is up. Other machines still cannot read that listener.
        """
        from .hosting import learned_self_host, tailnet_host, url_port
        host = tailnet_host(url)
        self_host = learned_self_host()
        if not host or not self_host or host != self_host:
            return ""
        return f"http://127.0.0.1:{url_port(url)}"

    def _url_is_this_machine(self, url: str) -> bool:
        from .hosting import is_loopback_url, learned_self_host, tailnet_host
        if is_loopback_url(url):
            from .hosting import url_port
            return url_port(url) == self.sync_listen_port()
        self_host = learned_self_host()
        return bool(self_host and tailnet_host(url) == self_host)

    async def _promote_standby(
        self,
        row: dict[str, Any],
        url: str,
        generation: int,
        min_seq: int,
    ) -> dict[str, Any] | None:
        target = url
        if self._url_is_this_machine(url):
            from .local_replica import ensure_local_replica_server
            try:
                target = await ensure_local_replica_server()
                await self._seed_local_replica(row, target)
            except RuntimeError:
                target = url
        transport = build(row["backend"], server_url=target, identity=self.identity)
        await transport.connect()
        try:
            view = await transport.relay_view(row["remote_thread_id"])
            if not self._standby_membership_matches(row["remote_thread_id"], await transport.list_members(row["remote_thread_id"])):
                return None
            if str(view.get("mode") or "") == "active":
                # An already-active candidate is trusted only when it is
                # newer than the relay we lost and its members still match.
                if int(view.get("generation") or 0) <= int(generation):
                    return None
                if int(view.get("last_seq") or 0) < min_seq:
                    return None
                return view
            if int(view.get("last_seq") or 0) < min_seq:
                return None
            return await transport.promote_relay(
                row["remote_thread_id"], generation=generation, min_seq=min_seq,
            )
        except (SyncError, SyncOffline):
            return None
        finally:
            await transport.close()

    async def _read_host_requests(self, row: dict[str, Any], view: dict[str, Any]) -> None:
        from .relay import consider_host_request, running_tailscale_for_switchbay
        requests = list(view.get("host_requests") or [])
        accepts = list(view.get("host_accepts") or [])
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        if accepts:
            latest = accepts[-1]
            new_url = str(latest.get("url") or "")
            if new_url and new_url != str(row["server_url"]).rstrip("/"):
                local = new_url
                if self._url_is_this_machine(new_url):
                    from .relay import replica_listen_url
                    local = replica_listen_url()
                self.store.set_thread_server_url(row["remote_thread_id"], local)
        if not requests:
            return
        request_id = str(requests[-1].get("request_id") or "")
        decision = consider_host_request(running_tailscale=running_tailscale_for_switchbay())
        self.store.put_relay_state(
            row["remote_thread_id"],
            active_url=state.get("active_url") or row["server_url"],
            generation=int(state.get("generation") or 1),
            replica_seq=int(state.get("replica_seq") or 0),
            role=state.get("role") or "participant",
            standbys=state.get("standbys") or [],
            host_request_id=request_id,
            ask_hosts=decision == "offer",
        )

    async def _replica_wraps(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            transport = await self.transport_for(row["server_url"], row["backend"])
            if row.get("role") == "owner" and hasattr(transport, "all_wraps"):
                try:
                    return await transport.all_wraps(row["remote_thread_id"])
                except (SyncError, SyncOffline):
                    pass
            if hasattr(transport, "get_wraps"):
                rows = await transport.get_wraps(row["remote_thread_id"])
                return [
                    {
                        "epoch": item.get("epoch"),
                        "member_id": self.identity.member_id,
                        "wrap": item.get("wrap"),
                    }
                    for item in rows
                ]
        except (SyncError, SyncOffline):
            pass
        return self._local_wraps(row)

    def _local_wraps(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        epoch = int(row["key_epoch"])
        key = self.store.get_key(row["remote_thread_id"], epoch)
        if key is None:
            return []
        wraps = []
        for member in self.store.members(row["remote_thread_id"]):
            if not member.get("kx_pub") or member.get("status") != "active":
                continue
            wraps.append({
                "epoch": epoch,
                "member_id": member["member_id"],
                "wrap": self._wrap(
                    key, row["remote_thread_id"], epoch, member["member_id"], bytes(member["kx_pub"]),
                ),
            })
        return wraps

    def _remember_members(self, remote_thread_id: str) -> None:
        return

    def _standby_membership_matches(self, remote_thread_id: str, remote_members: list[dict[str, Any]]) -> bool:
        local = {
            str(member["member_id"]): (str(member["role"]), str(member["status"]))
            for member in self.store.members(remote_thread_id)
        }
        remote = {
            str(member.get("member_id") or ""): (
                str(member.get("role") or ""),
                str(member.get("status") or ""),
            )
            for member in remote_members
        }
        return bool(local) and local == remote

    async def _collect_host_requests(self, row: dict[str, Any], standbys: list[dict[str, Any]]) -> None:
        urls = [str(item.get("url") or "") for item in standbys]
        try:
            from .local_replica import replica_server_running
            from .relay import replica_listen_url
            if replica_server_running():
                urls.append(replica_listen_url())
        except Exception:  # noqa: BLE001
            pass
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        for item in state.get("member_addrs") or []:
            urls.append(str(item.get("url") or ""))
        for url in urls:
            if not url:
                continue
            try:
                transport = build(row["backend"], server_url=url, identity=self.identity)
                await transport.connect()
                try:
                    view = await transport.relay_view(row["remote_thread_id"])
                finally:
                    await transport.close()
            except (SyncError, SyncOffline):
                continue
            if view.get("host_requests") or view.get("host_accepts"):
                await self._read_host_requests(row, view)
                return

    async def _store_local_host_request(self, row: dict[str, Any], request_id: str) -> None:
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        self.store.put_relay_state(
            row["remote_thread_id"],
            active_url=state.get("active_url") or row["server_url"],
            generation=int(state.get("generation") or 1),
            replica_seq=int(state.get("replica_seq") or 0),
            role=state.get("role") or "participant",
            standbys=state.get("standbys") or [],
            host_request_id=request_id,
            ask_hosts=bool(state.get("ask_hosts")),
        )
        try:
            from .local_replica import ensure_local_replica_server
            local_url = await ensure_local_replica_server()
            await self._seed_local_replica(row, local_url)
            transport = build(row["backend"], server_url=local_url, identity=self.identity)
            await transport.connect()
            try:
                await transport.put_host_request(row["remote_thread_id"], request_id)
            finally:
                await transport.close()
        except (RuntimeError, SyncError, SyncOffline):
            pass

    async def _existing_host_winner(self, row: dict[str, Any], request_id: str) -> str:
        state = self.store.relay_state(row["remote_thread_id"]) or {}
        urls = [str(row.get("server_url") or "")]
        urls.extend(str(item.get("url") or "") for item in (state.get("member_addrs") or []))
        urls.extend(str(item.get("url") or "") for item in (state.get("standbys") or []))
        try:
            from .local_replica import replica_server_running
            if replica_server_running() and self.local_replica_url() not in urls:
                urls.append(self.local_replica_url())
        except Exception:  # noqa: BLE001
            pass
        for url in urls:
            if not url:
                continue
            try:
                import asyncio
                transport = build(row["backend"], server_url=url, identity=self.identity)
                await asyncio.wait_for(transport.connect(), timeout=1)
                try:
                    view = await transport.relay_view(row["remote_thread_id"])
                finally:
                    await transport.close()
            except (SyncError, SyncOffline, TimeoutError, OSError):
                continue
            for item in view.get("host_accepts") or []:
                if str(item.get("request_id") or "") == request_id and item.get("member_id"):
                    return str(item["member_id"])
        return ""

    def _wrap(self, key: bytes, thread_id: str, epoch: int, recipient_id: str, recipient_pub: bytes) -> str:
        return b64encode(wrap_thread_key(
            key,
            self.identity.kx_private,
            recipient_pub,
            thread_id=thread_id,
            epoch=epoch,
            recipient_id=recipient_id,
        ))


def note_local_message(
    workspace: Path,
    thread_id: str,
    kind: str,
    summary: str,
    actor: str | None = None,
    payload: Any = None,
) -> None:
    """Queue a local human line. Assistant replies stay on this machine
    unless a shared-agent run or an approved draft posts them.
    """
    if kind != "user":
        return
    if isinstance(payload, dict) and payload.get("skip_sync"):
        return
    try:
        client = ThreadSync(workspace)
        if client.store.link_by_side(thread_id) is not None:
            return
        if client.store.thread_by_local(thread_id) is None:
            return
        client.enqueue_text(thread_id, summary or "", kind="user", as_agent=False)
    except Exception:  # noqa: BLE001
        log.exception("failed to queue a shared-thread message")
