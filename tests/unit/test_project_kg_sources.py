"""Project-KG wiki.sources defaults, code-file guard, policy, and HTTP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from switchbay import admin_policy, daemon, modestore, statedir
from switchbay import project_kg_sources as pks


EXACT_DEFAULTS = {
    "chat_insights": True,
    "local_docs": True,
    "stakeholders": True,
    "design_decisions": True,
    "github_pr_evidence": False,
}


def _plain_ws(tmp_path: Path) -> Path:
    ws = tmp_path / "coding-repo"
    ws.mkdir()
    (ws / "README.md").write_text("hello\n", encoding="utf-8")
    (ws / "src").mkdir()
    (ws / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    return ws


def _wiki_ws(tmp_path: Path) -> Path:
    ws = tmp_path / "wiki-ws"
    (ws / "wiki").mkdir(parents=True)
    (ws / "wiki" / "index.md").write_text("# Wiki\n", encoding="utf-8")
    return ws


def _workspace_files(ws: Path) -> set[str]:
    found: set[str] = set()
    for path in ws.rglob("*"):
        if path.is_file():
            found.add(str(path.relative_to(ws)))
    return found


def test_exact_defaults() -> None:
    assert pks.default_wiki_sources() == EXACT_DEFAULTS
    assert pks.DEFAULT_WIKI_SOURCES == EXACT_DEFAULTS
    assert pks.SOURCE_KEYS == (
        "chat_insights",
        "local_docs",
        "stakeholders",
        "design_decisions",
        "github_pr_evidence",
    )


def test_load_missing_mode_returns_defaults_without_writing(tmp_path: Path) -> None:
    ws = _plain_ws(tmp_path)
    before = _workspace_files(ws)
    assert pks.load_wiki_sources(ws) == EXACT_DEFAULTS
    assert _workspace_files(ws) == before
    assert modestore.existing_mode_path(ws) is None
    assert not (ws / ".workbench").exists()


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        "frontend/src/App.tsx",
        "lib/util.ts",
        "web/index.js",
        "web/widget.jsx",
        "cmd/main.go",
        "src/lib.rs",
        "native/add.c",
        "native/add.cpp",
        "native/add.h",
        "src/Main.java",
        "ios/App.swift",
        "android/Main.kt",
        "scripts/tool.rb",
        "public/index.php",
        "Program.cs",
        "bin/run.sh",
        "SRC/APP.PY",
        "pkg/mod.pyi",
        "types/index.d.ts",
        "bundle.min.js",
        "Makefile",
        "Dockerfile",
        "nested/dir/CMakeLists.txt",
    ],
)
def test_code_files_are_never_ingested_as_content(path: str) -> None:
    assert pks.is_code_file(path) is True
    verdict = pks.classify_ingestion_candidate(path, source="local_docs")
    assert verdict["ok"] is False
    assert verdict["ingest_as_content"] is False
    assert verdict["code_file"] is True
    assert verdict["kind"] == "code_ref"
    with pytest.raises(pks.WikiSourcesError):
        pks.assert_content_path(path)


@pytest.mark.parametrize(
    "path",
    [
        "vault/contracts/acme-msa.pdf",
        "vault/invoices/2026-01.md",
        "notes/design.md",
        "README.md",
        "docs/architecture.md",
        "stakeholders/org-chart.txt",
        "",
        None,
        "wiki/decisions/reject-redis.md",
    ],
)
def test_non_code_docs_may_be_classified_as_content(path: str | None) -> None:
    if not path:
        verdict = pks.classify_ingestion_candidate(path)
        assert verdict["ingest_as_content"] is False
        return
    assert pks.is_code_file(path) is False
    verdict = pks.classify_ingestion_candidate(path, source="local_docs")
    assert verdict["ok"] is True
    assert verdict["ingest_as_content"] is True
    pks.assert_content_path(path)


def test_code_evidence_ref_links_path_and_commit() -> None:
    ref = pks.CodeEvidenceRef(
        path="src/app.py",
        commit="abcdef1",
        line_start=10,
        line_end=20,
    )
    assert ref.path == "src/app.py"
    assert ref.commit == "abcdef1"
    assert ref.to_dict() == {
        "path": "src/app.py",
        "commit": "abcdef1",
        "line_start": 10,
        "line_end": 20,
    }
    md = ref.as_markdown()
    assert "src/app.py:10-20" in md
    assert "abcdef1" in md
    assert "print" not in md


@pytest.mark.parametrize(
    "kwargs",
    [
        {"path": "", "commit": "abcdef1"},
        {"path": "../secret.py", "commit": "abcdef1"},
        {"path": "/etc/passwd", "commit": "abcdef1"},
        {"path": "src/app.py", "commit": "not-a-sha"},
        {"path": "src/app.py", "commit": "abc"},
        {"path": "src/app.py", "commit": "abcdef1", "line_start": 0},
        {"path": "src/app.py", "commit": "abcdef1", "line_start": 9, "line_end": 3},
        {"path": "src/app.py", "commit": "abcdef1", "line_start": True},
    ],
)
def test_code_evidence_ref_rejects_invalid_links(kwargs: dict) -> None:
    with pytest.raises(pks.WikiSourcesError):
        pks.CodeEvidenceRef(**kwargs)


def test_save_writes_mode_json_in_state_dir_not_repo(tmp_path: Path) -> None:
    ws = _plain_ws(tmp_path)
    before = _workspace_files(ws)
    saved = pks.save_wiki_sources(ws, {"local_docs": False})
    assert saved["local_docs"] is False
    assert saved["chat_insights"] is True
    assert saved["github_pr_evidence"] is False
    assert _workspace_files(ws) == before
    assert not (ws / ".workbench" / "mode.json").exists()
    state_path = statedir.workspace_state_dir(ws) / "config" / "mode.json"
    assert state_path.is_file()
    data = json.loads(state_path.read_text(encoding="utf-8"))
    assert data["wiki"]["sources"]["local_docs"] is False
    assert data["wiki"]["sources"]["github_pr_evidence"] is False
    assert pks.load_wiki_sources(ws)["local_docs"] is False


def test_legacy_workbench_mode_json_is_updated_in_place(tmp_path: Path) -> None:
    ws = _wiki_ws(tmp_path)
    legacy = ws / ".workbench" / "mode.json"
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"name": "legacy", "wiki": {"enabled": True}}), encoding="utf-8")
    pks.save_wiki_sources(ws, {"stakeholders": False})
    data = json.loads(legacy.read_text(encoding="utf-8"))
    assert data["wiki"]["sources"]["stakeholders"] is False
    assert data["name"] == "legacy"


def test_sanitize_rejects_unknown_keys_and_non_booleans() -> None:
    with pytest.raises(pks.WikiSourcesError, match="unknown"):
        pks.sanitize_wiki_sources({"jira_board": True})
    with pytest.raises(pks.WikiSourcesError, match="boolean"):
        pks.sanitize_wiki_sources({"chat_insights": "yes"})
    with pytest.raises(pks.WikiSourcesError, match="boolean"):
        pks.sanitize_wiki_sources({"local_docs": 1})
    with pytest.raises(pks.WikiSourcesError, match="object"):
        pks.sanitize_wiki_sources(["chat_insights"])


def test_open_profile_allows_default_ingestion(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    ws = _wiki_ws(tmp_path)
    result = pks.authorize_ingestion_job(
        ws, provider="anthropic", model="claude-sonnet-4-6",
    )
    assert result["ok"] is True
    assert result["profile"] == "open"
    assert result["github_pr_fetch_allowed"] is True
    assert "chat_insights" in result["enabled"]
    assert "github_pr_evidence" not in result["enabled"]


def test_open_profile_allows_opt_in_github_pr_evidence(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "open")
    admin_policy.reset_cache()
    ws = _wiki_ws(tmp_path)
    pks.save_wiki_sources(ws, {"github_pr_evidence": True})
    result = pks.authorize_ingestion_job(ws, provider="anthropic", model="x")
    assert result["ok"] is True
    assert "github_pr_evidence" in result["enabled"]


def test_enterprise_refuses_unapproved_model(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    admin_policy.reset_cache()
    ws = _wiki_ws(tmp_path)
    with pytest.raises(pks.IngestionPolicyError, match="not allowed"):
        pks.authorize_ingestion_job(
            ws, provider="anthropic", model="claude-sonnet-4-6",
        )
    with pytest.raises(pks.IngestionPolicyError, match="approved model"):
        pks.authorize_ingestion_job(ws)


def test_enterprise_allows_copilot_and_local(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    ws = _wiki_ws(tmp_path)
    copilot = pks.authorize_ingestion_job(
        ws, provider="github_copilot", model="gpt-5.4",
    )
    assert copilot["ok"] is True
    assert copilot["model"]["residency"] == "copilot"
    local = pks.authorize_ingestion_job(
        ws, provider="ollama", model="llama3",
    )
    assert local["model"]["residency"] == "on_device"


def test_enterprise_refuses_github_pr_fetch_by_default(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    ws = _wiki_ws(tmp_path)
    allowed, reason = pks.github_pr_fetch_allowed()
    assert allowed is False
    assert "enterprise policy" in reason
    pks.save_wiki_sources(ws, {"github_pr_evidence": True})
    with pytest.raises(pks.IngestionPolicyError, match="GitHub PR fetch"):
        pks.authorize_ingestion_job(
            ws, provider="github_copilot", model="gpt-5.4",
        )


def test_enterprise_admin_can_allow_github_pr_fetch(tmp_path: Path, monkeypatch) -> None:
    policy = tmp_path / "admin.json"
    policy.write_text(
        json.dumps({
            "profile": "enterprise",
            "project_kg": {"github_pr_evidence": True},
            "network": {"egress_allowlist": ["api.github.com"]},
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(policy))
    admin_policy.reset_cache()
    allowed, reason = pks.github_pr_fetch_allowed()
    assert allowed is True
    assert reason == ""
    ws = _wiki_ws(tmp_path)
    pks.save_wiki_sources(ws, {"github_pr_evidence": True})
    result = pks.authorize_ingestion_job(
        ws, provider="github_copilot", model="gpt-5.4", fetch_github_pr=True,
    )
    assert result["ok"] is True


def test_enterprise_on_device_residency_refuses_copilot(tmp_path: Path, monkeypatch) -> None:
    policy = tmp_path / "admin.json"
    policy.write_text(
        json.dumps({
            "profile": "enterprise",
            "project_kg": {"residency": "on_device"},
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    monkeypatch.setenv("SWITCHBAY_ADMIN_POLICY", str(policy))
    admin_policy.reset_cache()
    ws = _wiki_ws(tmp_path)
    with pytest.raises(pks.IngestionPolicyError, match="residency"):
        pks.authorize_ingestion_job(
            ws, provider="github_copilot", model="gpt-5.4",
        )
    ok = pks.authorize_ingestion_job(ws, provider="llamacpp", model="local")
    assert ok["ok"] is True


def test_ingestion_job_skips_code_paths_and_keeps_valid_docs(tmp_path: Path) -> None:
    ws = _wiki_ws(tmp_path)
    (ws / "vault").mkdir()
    (ws / "vault" / "notes.md").write_text("contract notes\n", encoding="utf-8")
    (ws / "src").mkdir()
    (ws / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    result = pks.authorize_ingestion_job(
        ws,
        provider="anthropic",
        model="claude-sonnet-4-6",
        paths=["vault/notes.md", "src/app.py"],
    )
    assert result["ok"] is True
    assert result["accepted_paths"] == ["vault/notes.md"]
    assert len(result["refused_paths"]) == 1
    assert result["refused_paths"][0]["code_file"] is True


def test_denied_model_fails_closed(tmp_path: Path, monkeypatch) -> None:
    ws = _wiki_ws(tmp_path)
    monkeypatch.setattr(
        "switchbay.agents.orchestration_policy.get_denied_models",
        lambda workspace=None: ["anthropic/claude-sonnet-4-6"],
    )
    with pytest.raises(pks.IngestionPolicyError, match="model policy"):
        pks.authorize_ingestion_job(
            ws, provider="anthropic", model="claude-sonnet-4-6",
        )


async def test_http_round_trip_defaults_and_patch(tmp_path: Path) -> None:
    ws = _wiki_ws(tmp_path)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            got = await client.get("/api/workspaces/wiki/sources")
            assert got.status == 200
            body = await got.json()
            assert body["sources"] == EXACT_DEFAULTS
            assert body["code_ingestion"]["allowed"] is False
            assert "path and commit" in body["code_ingestion"]["note"]
            assert body["policy"]["profile"] == "open"

            patched = await client.patch(
                "/api/workspaces/wiki/sources",
                json={"sources": {"github_pr_evidence": True, "local_docs": False}},
            )
            assert patched.status == 200
            saved = await patched.json()
            assert saved["sources"]["github_pr_evidence"] is True
            assert saved["sources"]["local_docs"] is False
            assert saved["sources"]["chat_insights"] is True

            again = await (await client.get("/api/workspaces/wiki/sources")).json()
            assert again["sources"]["github_pr_evidence"] is True
            assert again["sources"]["local_docs"] is False

            posted = await client.post(
                "/api/workspaces/wiki/sources",
                json={"chat_insights": False},
            )
            assert posted.status == 200
            assert (await posted.json())["sources"]["chat_insights"] is False

    assert not (ws / ".workbench" / "mode.json").exists()
    state_path = statedir.workspace_state_dir(ws) / "config" / "mode.json"
    assert state_path.is_file()
    disk = json.loads(state_path.read_text(encoding="utf-8"))
    assert disk["wiki"]["sources"]["chat_insights"] is False


async def test_http_rejects_bad_payloads(tmp_path: Path) -> None:
    ws = _wiki_ws(tmp_path)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            bad_json = await client.patch(
                "/api/workspaces/wiki/sources",
                data="not-json",
                headers={"Content-Type": "application/json"},
            )
            assert bad_json.status == 400

            unknown = await client.patch(
                "/api/workspaces/wiki/sources",
                json={"sources": {"sprint_board": True}},
            )
            assert unknown.status == 400

            non_bool = await client.post(
                "/api/workspaces/wiki/sources",
                json={"sources": {"local_docs": "no"}},
            )
            assert non_bool.status == 400


async def test_http_enterprise_blocks_github_pr_toggle(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    ws = _wiki_ws(tmp_path)
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            got = await (await client.get("/api/workspaces/wiki/sources")).json()
            assert got["policy"]["github_pr_fetch_allowed"] is False
            blocked = await client.patch(
                "/api/workspaces/wiki/sources",
                json={"sources": {"github_pr_evidence": True}},
            )
            assert blocked.status == 403
            err = await blocked.json()
            assert "enterprise policy" in err["error"]
            still = await (await client.get("/api/workspaces/wiki/sources")).json()
            assert still["sources"]["github_pr_evidence"] is False


async def test_http_unreadable_mode_json_is_409(tmp_path: Path) -> None:
    ws = _wiki_ws(tmp_path)
    path = modestore.state_mode_path(ws)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            got = await client.get("/api/workspaces/wiki/sources")
            assert got.status == 409
            patched = await client.patch(
                "/api/workspaces/wiki/sources",
                json={"sources": {"local_docs": False}},
            )
            assert patched.status == 409
    assert path.read_text(encoding="utf-8") == "{not json"


def test_symlink_to_code_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_text("print('hi')\n", encoding="utf-8")
    link = tmp_path / "notes.md"
    link.symlink_to(target)
    assert pks.is_code_file(link) is True
    verdict = pks.classify_ingestion_candidate(link, source="local_docs")
    assert verdict["ingest_as_content"] is False
    assert verdict["code_file"] is True


def test_code_named_symlink_to_doc_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "notes.md"
    target.write_text("hello\n", encoding="utf-8")
    link = tmp_path / "payload.py"
    link.symlink_to(target)
    assert pks.is_code_file(link) is True


def test_extensionless_shebang_script_is_refused(tmp_path: Path) -> None:
    script = tmp_path / "run"
    script.write_text("#!/usr/bin/env python3\nprint('hi')\n", encoding="utf-8")
    plain = tmp_path / "README"
    plain.write_text("not a script\n", encoding="utf-8")
    assert pks.is_code_file(script) is True
    assert pks.is_code_file(plain) is False


@pytest.mark.parametrize(
    "path",
    ["src/app.py.", "src/app.py ", "src/app.py::$DATA", "src\\app.py."],
)
def test_windows_trailing_dot_space_and_ads_are_code(path: str) -> None:
    assert pks.is_code_file(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "Dockerfile.dev",
        "app.dockerfile",
        "Jenkinsfile",
        "Justfile",
        "Pipfile",
        "scripts/setup.bat",
        "scripts/setup.cmd",
        "infra/main.tf",
        "infra/prod.tfvars",
        "infra/config.hcl",
        "native/mod.pyx",
        "Containerfile",
    ],
)
def test_build_and_infra_files_are_code(path: str) -> None:
    assert pks.is_code_file(path) is True
    assert pks.classify_ingestion_candidate(path)["ingest_as_content"] is False


@pytest.mark.parametrize(
    "path",
    [
        "acme.s.r.o.invoice.pdf",
        "Acme.pl.contract.pdf",
        "po.v.2.md",
        "notes.sql.md",
        "vault/contracts/acme.s.r.o.msa.pdf",
    ],
)
def test_dotted_document_names_are_not_code(path: str) -> None:
    assert pks.is_code_file(path) is False
    verdict = pks.classify_ingestion_candidate(path, source="local_docs")
    assert verdict["ok"] is True
    assert verdict["ingest_as_content"] is True


def test_unknown_stored_keys_preserve_opt_outs(tmp_path: Path) -> None:
    ws = _wiki_ws(tmp_path)
    pks.save_wiki_sources(ws, {"chat_insights": False, "stakeholders": False})
    path = modestore.state_mode_path(ws)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["wiki"]["sources"]["future_source"] = True
    data["wiki"]["sources"]["local_docs"] = "nope"
    path.write_text(json.dumps(data), encoding="utf-8")
    loaded = pks.load_wiki_sources(ws)
    assert loaded["chat_insights"] is False
    assert loaded["stakeholders"] is False
    assert loaded["local_docs"] is True
    assert loaded["github_pr_evidence"] is False
    saved = pks.save_wiki_sources(ws, {"design_decisions": False})
    assert saved["chat_insights"] is False
    assert saved["stakeholders"] is False
    assert saved["design_decisions"] is False
    assert saved["github_pr_evidence"] is False


def test_concurrent_source_patches_keep_both_keys(tmp_path: Path) -> None:
    import threading

    ws = _wiki_ws(tmp_path)
    pks.save_wiki_sources(ws, {"chat_insights": True, "local_docs": True})
    errors: list[BaseException] = []

    def _patch(payload: dict) -> None:
        try:
            pks.save_wiki_sources(ws, payload, partial=True)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=_patch, args=({"chat_insights": False},)),
        threading.Thread(target=_patch, args=({"local_docs": False},)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    loaded = pks.load_wiki_sources(ws)
    assert loaded["chat_insights"] is False
    assert loaded["local_docs"] is False


async def test_http_unrelated_toggle_ok_when_github_persisted_under_enterprise(
    tmp_path: Path, monkeypatch,
) -> None:
    ws = _wiki_ws(tmp_path)
    pks.save_wiki_sources(ws, {"github_pr_evidence": True, "chat_insights": True})
    monkeypatch.setenv("SWITCHBAY_PROFILE", "enterprise")
    admin_policy.reset_cache()
    app = daemon.build_app(ws)
    app.on_startup.clear()
    async with TestServer(app) as server:
        async with TestClient(server) as client:
            got = await (await client.get("/api/workspaces/wiki/sources")).json()
            assert got["sources"]["github_pr_evidence"] is True
            assert got["effective_sources"]["github_pr_evidence"] is False
            assert got["policy"]["github_pr_fetch_allowed"] is False
            patched = await client.patch(
                "/api/workspaces/wiki/sources",
                json={"sources": {"chat_insights": False}},
            )
            assert patched.status == 200
            body = await patched.json()
            assert body["sources"]["chat_insights"] is False
            assert body["effective_sources"]["github_pr_evidence"] is False
            blocked = await client.patch(
                "/api/workspaces/wiki/sources",
                json={"sources": {"github_pr_evidence": True}},
            )
            assert blocked.status == 403
