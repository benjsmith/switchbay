"""Saved prompts JSONL, /prompts parsing, and variable filling."""

from __future__ import annotations

from pathlib import Path

import pytest

from switchbay import saved_prompts


def test_comment_lines_and_blank_lines_are_ignored():
    text = (
        "# a comment\n"
        "\n"
        '{"section":"help","name":"sharing","prompt":"Explain sharing."}\n'
        "  # indented comment\n"
    )
    parsed = saved_prompts.parse_jsonl(text)
    assert parsed.errors == []
    assert len(parsed.records) == 1
    assert parsed.records[0]["name"] == "sharing"


def test_malformed_jsonl_line_is_reported():
    text = (
        '{"section":"help","name":"sharing","prompt":"ok"}\n'
        "{not json\n"
    )
    parsed = saved_prompts.parse_jsonl(text)
    assert parsed.records[0]["name"] == "sharing"
    assert parsed.errors
    assert "line 2" in parsed.errors[0]
    assert "malformed JSON" in parsed.errors[0]


def test_default_file_seeds_help_and_a_commented_example():
    text = saved_prompts.default_text()
    parsed = saved_prompts.parse_jsonl(text)
    assert parsed.errors == []
    names = {(r["section"], r["name"]) for r in parsed.records}
    for section in saved_prompts.HELP_SECTIONS:
        assert ("help", section) in names
    assert "# Custom sections" in text
    assert '{"section":"deck","name":"latest"' in text
    sharing = next(r for r in parsed.records if r["name"] == "sharing")
    assert "{DOCS_TAG}" in sharing["prompt"]
    assert "thread-sharing.md" in sharing["prompt"]
    assert sharing["vars"] == []


def test_docs_urls_use_the_installed_version_tag():
    filled = saved_prompts.docs_vars("0.43.1")
    assert filled["VERSION"] == "0.43.1"
    assert filled["DOCS_TAG"] == "v0.43.1"
    assert filled["DOCS_BASE"] == (
        "https://raw.githubusercontent.com/benjsmith/switchbay/v0.43.1"
    )
    assert filled["DOCS_BLOB"] == (
        "https://github.com/benjsmith/switchbay/blob/v0.43.1"
    )


def test_square_bracket_values_fill_named_variables(tmp_path: Path, monkeypatch):
    path = tmp_path / "prompts.jsonl"
    path.write_text(
        '{"section":"deck","name":"latest","prompt":'
        '"Create update html deck for project {PROJECT} for the period '
        'from {PERIOD_START} to {PERIOD_END}."}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(saved_prompts, "prompts_path", lambda: path)
    result = saved_prompts.run_slash("deck latest [alpha,2026-Q3,2026-Q4]")
    assert result["ok"] is True
    assert result["prompt"] == (
        "Create update html deck for project alpha for the period "
        "from 2026-Q3 to 2026-Q4."
    )


def test_missing_variables_ask_instead_of_running_blank(tmp_path: Path, monkeypatch):
    path = tmp_path / "prompts.jsonl"
    path.write_text(
        '{"section":"deck","name":"latest","prompt":"Deck for {PROJECT}."}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(saved_prompts, "prompts_path", lambda: path)
    result = saved_prompts.run_slash("deck latest")
    assert result["ok"] is False
    assert result.get("ask") is True
    assert "PROJECT" in result["error"]
    assert "Reply with the values" in result["error"]


def test_wrong_variable_count_is_a_clear_error(tmp_path: Path, monkeypatch):
    path = tmp_path / "prompts.jsonl"
    path.write_text(
        '{"section":"deck","name":"latest","prompt":"From {PERIOD_START} to {PERIOD_END}."}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(saved_prompts, "prompts_path", lambda: path)
    result = saved_prompts.run_slash("deck latest [2026-Q3]")
    assert result["ok"] is False
    assert "needs 2 value(s)" in result["error"]
    assert "1 were given" in result["error"]


def test_unknown_section_and_prompt_are_named(tmp_path: Path, monkeypatch):
    path = tmp_path / "prompts.jsonl"
    path.write_text(
        '{"section":"help","name":"sharing","prompt":"Share."}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(saved_prompts, "prompts_path", lambda: path)
    missing_section = saved_prompts.run_slash("nope sharing")
    assert missing_section["ok"] is False
    assert "Unknown prompts section 'nope'" in missing_section["error"]
    missing_prompt = saved_prompts.run_slash("help missing")
    assert missing_prompt["ok"] is False
    assert "Unknown prompt 'missing'" in missing_prompt["error"]


def test_help_prompt_fills_docs_tag_from_installed_version(tmp_path: Path, monkeypatch):
    path = tmp_path / "prompts.jsonl"
    path.write_text(saved_prompts.default_text(), encoding="utf-8")
    monkeypatch.setattr(saved_prompts, "prompts_path", lambda: path)
    result = saved_prompts.run_slash("help sharing")
    assert result["ok"] is True
    tag = saved_prompts.docs_tag()
    assert tag in result["prompt"]
    assert "{VERSION}" not in result["prompt"]
    assert "thread-sharing.md" in result["prompt"]


def test_ensure_file_writes_once(tmp_path: Path, monkeypatch):
    path = tmp_path / "cfg" / "prompts.jsonl"
    monkeypatch.setattr(saved_prompts, "prompts_path", lambda: path)
    first = saved_prompts.ensure_file()
    assert first == path
    original = path.read_text(encoding="utf-8")
    path.write_text(original + '{"section":"deck","name":"x","prompt":"Hi."}\n', encoding="utf-8")
    saved_prompts.ensure_file()
    assert "deck" in path.read_text(encoding="utf-8")


def test_read_text_does_not_create_the_file(tmp_path: Path, monkeypatch):
    path = tmp_path / "missing" / "prompts.jsonl"
    monkeypatch.setattr(saved_prompts, "prompts_path", lambda: path)
    text = saved_prompts.read_text()
    assert "help" in text
    assert not path.exists()


@pytest.mark.asyncio
async def test_get_prompts_does_not_write(tmp_path: Path, monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay.httpapi.saved_prompts import handle_prompts, handle_prompts_file_get

    path = tmp_path / "prompts.jsonl"
    monkeypatch.setattr(saved_prompts, "prompts_path", lambda: path)
    app = web.Application()
    app.router.add_get("/api/prompts", handle_prompts)
    app.router.add_get("/api/prompts/file", handle_prompts_file_get)
    async with TestClient(TestServer(app)) as client:
        cat = await client.get("/api/prompts")
        assert cat.status == 200
        body = await cat.json()
        assert any(s["name"] == "help" for s in body["sections"])
        file_resp = await client.get("/api/prompts/file")
        assert file_resp.status == 200
        assert "help" in (await file_resp.json())["text"]
    assert not path.exists()


def _inner(msg: dict) -> dict:
    if msg.get("type") == "CUSTOM" and isinstance(msg.get("value"), dict):
        return msg["value"]
    return msg


async def _recv_notice(sock, needle: str) -> str:
    for _ in range(20):
        msg = _inner(await sock.receive_json())
        if msg.get("type") == "notice" and needle in str(msg.get("text") or ""):
            return str(msg.get("text") or "")
    raise AssertionError(f"no notice containing {needle!r}")


@pytest.mark.asyncio
async def test_rail_follow_up_fills_and_runs_the_waiting_prompt(tmp_path: Path, monkeypatch):
    """The rail websocket asks for missing variables, then the next
    reply in that thread fills them and runs the prompt."""
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from switchbay import conversations, daemon

    path = tmp_path / "prompts.jsonl"
    path.write_text(
        '{"section":"deck","name":"latest","prompt":'
        '"Deck for {PROJECT} from {PERIOD_START} to {PERIOD_END}."}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(saved_prompts, "prompts_path", lambda: path)

    ran: list[tuple[str, str | None]] = []

    async def fake_chat(app, ws, text, **kwargs):
        ran.append((text, kwargs.get("thread_id_override") or app.get("thread_id")))

    async def fake_auto(app, ws, text, **kwargs):
        ran.append((text, kwargs.get("thread_id_override") or app.get("thread_id")))

    monkeypatch.setattr(daemon, "_dispatch_chat", fake_chat)
    monkeypatch.setattr(daemon, "_dispatch_auto", fake_auto)

    ws_dir = tmp_path / "ws"
    (ws_dir / "wiki").mkdir(parents=True)
    app = daemon.build_app(ws_dir)
    app.on_startup.clear()
    first = conversations.new_thread(ws_dir)
    second = conversations.new_thread(ws_dir)
    app["thread_id"] = first

    client = TestClient(TestServer(app))
    await client.start_server()
    try:
        sock = await client.ws_connect("/ws", headers={"Origin": "http://127.0.0.1"})
        await sock.receive_json()  # hello
        await sock.send_json({"type": "user_input", "text": "/prompts deck latest"})
        ask = await _recv_notice(sock, "PROJECT")
        assert "PERIOD_START" in ask and "PERIOD_END" in ask
        assert ran == []

        # A reply on another thread must not fill this prompt.
        app["thread_id"] = second
        await sock.send_json({
            "type": "user_input",
            "text": "alpha,2026-Q3,2026-Q4",
            "thread_id": second,
        })
        await asyncio.sleep(0.05)
        assert not any(text.startswith("Deck for") for text, _tid in ran)

        app["thread_id"] = first
        await sock.send_json({
            "type": "user_input",
            "text": "alpha,2026-Q3,2026-Q4",
            "thread_id": first,
        })
        for _ in range(40):
            if any(text.startswith("Deck for") for text, _tid in ran):
                break
            await asyncio.sleep(0.05)
        assert (
            "Deck for alpha from 2026-Q3 to 2026-Q4.",
            first,
        ) in ran

        await sock.send_json({"type": "user_input", "text": "/prompts deck latest"})
        await _recv_notice(sock, "PROJECT")
        await sock.send_json({"type": "user_input", "text": "/prompts cancel"})
        await _recv_notice(sock, "Cancelled")
        await sock.send_json({
            "type": "user_input",
            "text": "beta,2026-Q1,2026-Q2",
            "thread_id": first,
        })
        await asyncio.sleep(0.1)
        filled = [text for text, _tid in ran if text.startswith("Deck for")]
        assert filled == ["Deck for alpha from 2026-Q3 to 2026-Q4."]
        await sock.close()
    finally:
        await client.close()
