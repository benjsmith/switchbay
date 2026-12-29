"""Live Preview start and approval follow the product hide list."""

from __future__ import annotations

from pathlib import Path

import pytest

from switchbay import admin_policy, product_select
from switchbay.preview_routes import _preview_hidden


@pytest.fixture
def iso(tmp_path, monkeypatch):
    monkeypatch.delenv("SWITCHBAY_ADMIN_POLICY", raising=False)
    admin_policy.reset_cache()
    yield tmp_path
    admin_policy.reset_cache()


def _ws(iso: Path, name: str = "alpha") -> Path:
    path = iso / name
    path.mkdir()
    return path


def test_science_hides_preview_start(iso):
    ws = _ws(iso)
    product_select.select_for_workspace(ws, "science")
    blocked = _preview_hidden(ws)
    assert blocked is not None
    assert blocked.status == 403


def test_engineering_keeps_preview_start(iso):
    ws = _ws(iso, "eng")
    product_select.select_for_workspace(ws, "engineering")
    assert _preview_hidden(ws) is None


def test_helper_hides_preview_start(iso):
    ws = _ws(iso, "home")
    product_select.select_for_workspace(ws, "helper")
    blocked = _preview_hidden(ws)
    assert blocked is not None
    assert blocked.status == 403
