"""HTTP accept of a proposal whose cited evidence changed."""

from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp import web

from switchbay import daemon, proposals


@pytest.mark.asyncio
async def test_accept_with_changed_evidence_is_409(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SWITCHBAY_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "wiki").mkdir()
    (tmp_path / "vault").mkdir()
    csv = tmp_path / "vault" / "grid.csv"
    csv.write_text("x,y\n1,2\n", encoding="utf-8")
    e = proposals.add(
        tmp_path, op="create", kind="evidence", title="Slope",
        body="The slope is 2 (vault:grid.csv).",
    )
    csv.write_text("x,y\n1,200\n", encoding="utf-8")
    broadcasts: list[object] = []

    async def _broadcast(_app, payload):
        broadcasts.append(payload)

    async def _after_write(*_args, **_kwargs):
        return None

    monkeypatch.setattr(daemon, "_broadcast", _broadcast)
    monkeypatch.setattr(daemon, "_after_wiki_write", _after_write)
    app = web.Application()
    app["workspace"] = tmp_path
    app.router.add_post("/api/proposals/decide", daemon.handle_proposal_decide)

    from aiohttp.test_utils import TestClient, TestServer

    async with TestServer(app) as server:
        async with TestClient(server) as client:
            refused = await client.post(
                "/api/proposals/decide", json={"id": e["id"], "decision": "accept"})
            body = await refused.json()
            assert refused.status == 409, body
            assert body["stale_evidence"] == ["vault/grid.csv"]
            assert broadcasts == []
            assert proposals.get(tmp_path, e["id"])["status"] == "proposed"

            revised = await client.post("/api/proposals/decide", json={
                "id": e["id"], "decision": "accept",
                "body": "The slope is 200 (vault:grid.csv).",
            })
            body = await revised.json()
            assert revised.status == 200, body
            assert body["status"] == "accepted"
    assert "200" in (tmp_path / e["path"]).read_text(encoding="utf-8")
