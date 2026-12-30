"""Local agent model via llama.cpp — the one-click Ornith installer.

Ruling (2026-07-05, user): switchbay ships an installer that sets up
**Ornith 1.0** (deepreinforce-ai, GGUF builds) behind a managed
`llama-server`, with quantization, KV-cache quantization, and context
length **auto-planned from the machine's RAM** — and the model ladder's
lower rungs pointed at it so cheap chores stop burning expensive
provider tokens. Under 16 GB we refuse and suggest alternatives.

Plan table (anchored on the user's measurements: 9B Q8_0 @ 131k runs
comfortably in ~30 GB on a 48 GB M3 Max; a 16 GB M4 fits Q4_K_M @ 32k):

    RAM        model  quant    ctx      est. use
    <16 GB     —      refuse (suggest Ollama + a ~3B model)
    16–23 GB   9B     Q4_K_M   32k      ~11 GB
    24–31 GB   9B     Q5_K_M   65k      ~17 GB
    32–47 GB   9B     Q6_K     65k      ~18 GB
    48–63 GB   9B     Q8_0     131k     ~30 GB   (user-verified)
    64–95 GB   35B    Q5_K_M   65k      ~35 GB
    ≥96 GB     35B    Q8_0     131k     ~57 GB

KV cache is always quantized q8_0 (with flash attention) — Ornith is
a hybrid linear/full-attention architecture, so the KV footprint is
already modest; q8_0 halves it again at negligible quality cost.
Each tier also exposes LARGER context options (64k/131k) as
explicitly experimental — the user asked that these stay testable
on smaller machines rather than hidden.

State: config in `~/.config/switchbay/localllm.json`; the GGUF in
`statedir.state_root()/models/` (machine-local — a 6-37 GB binary
must never land on a sync service). The daemon owns the llama-server
child (respawned at boot when installed).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from . import workspaces, statedir
from . import atomicio

log = logging.getLogger(__name__)

PORT = 8878
SERVER_URL = f"http://127.0.0.1:{PORT}"
MLX_MAX_TOKENS = 1024
# Ports reserved for managed llama-server instances (multi-active).
PORT_POOL = list(range(8878, 8888))  # up to 10 concurrent GGUF servers

_HF_BASE = "https://huggingface.co"

MODELS = {
    "9b": {
        "repo": "deepreinforce-ai/Ornith-1.0-9B-GGUF",
        "label": "Ornith 1.0 9B",
        "files": {
            "Q4_K_M": ("ornith-1.0-9b-Q4_K_M.gguf", 5.63),
            "Q5_K_M": ("ornith-1.0-9b-Q5_K_M.gguf", 6.47),
            "Q6_K": ("ornith-1.0-9b-Q6_K.gguf", 7.36),
            "Q8_0": ("ornith-1.0-9b-Q8_0.gguf", 9.53),
        },
    },
    "35b": {
        "repo": "deepreinforce-ai/Ornith-1.0-35B-GGUF",
        "label": "Ornith 1.0 35B",
        "files": {
            "Q4_K_M": ("ornith-1.0-35b-Q4_K_M.gguf", 21.17),
            "Q5_K_M": ("ornith-1.0-35b-Q5_K_M.gguf", 24.73),
            "Q6_K": ("ornith-1.0-35b-Q6_K.gguf", 28.51),
            "Q8_0": ("ornith-1.0-35b-Q8_0.gguf", 36.9),
        },
    },
}

# (min_ram_gb, model, quant, default_ctx, extra_ctx_options)
_TIERS = [
    (96, "35b", "Q8_0", 131072, []),
    (64, "35b", "Q5_K_M", 65536, [131072]),
    (48, "9b", "Q8_0", 131072, []),
    (32, "9b", "Q6_K", 65536, [131072]),
    (24, "9b", "Q5_K_M", 65536, [131072]),
    (16, "9b", "Q4_K_M", 32768, [65536, 131072]),
]


def ram_gb() -> float:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9
    except (ValueError, OSError, AttributeError):
        return 0.0


def _cache_est_gb(model: str, ctx: int) -> float:
    """Runtime overhead beyond weights (KV/state + compute buffers),
    scaled from the user's 48 GB anchor (9B Q8 @131k ≈ 30 GB total,
    weights 9.5 → ~20 GB overhead). Hybrid attention makes this close
    to linear in ctx; the 35B scales it by ~1.7."""
    base_at_131k = 20.0 if model == "9b" else 34.0
    return round(base_at_131k * ctx / 131072 + 1.0, 1)


def _est_total_gb(model: str, quant: str, ctx: int) -> float:
    return round(MODELS[model]["files"][quant][1] + _cache_est_gb(model, ctx), 1)


def plan(ram: float | None = None) -> dict[str, Any]:
    """The machine-derived install plan (or a refusal under 16 GB)."""
    ram = ram if ram is not None else ram_gb()
    if ram < 15.0:  # nominal-16GB machines report ~17.2e9/1e9
        return {
            "ok": False,
            "ram_gb": round(ram, 1),
            "reason": (
                f"This machine has ~{ram:.0f} GB RAM — under the 16 GB "
                "floor for Ornith 9B. Suggestion: run a ~3B model via "
                "Ollama instead (Settings → Providers → Ollama), or use "
                "cloud rungs only."
            ),
        }
    for min_gb, model, quant, ctx, extras in _TIERS:
        if ram >= min_gb - 1.0:  # tolerate 15.x/23.x reporting
            fname, weights_gb = MODELS[model]["files"][quant]
            ctx_options = [{
                "ctx": ctx,
                "est_gb": _est_total_gb(model, quant, ctx),
                "recommended": True,
            }] + [{
                "ctx": c,
                "est_gb": _est_total_gb(model, quant, c),
                "recommended": False,
                "experimental": True,
            } for c in extras]
            return {
                "ok": True,
                "ram_gb": round(ram, 1),
                "model": model,
                "model_label": MODELS[model]["label"],
                "repo": MODELS[model]["repo"],
                "quant": quant,
                "file": fname,
                "weights_gb": weights_gb,
                "ctx": ctx,
                "ctx_options": ctx_options,
                "kv_quant": "q8_0",
                "est_gb": _est_total_gb(model, quant, ctx),
            }
    return {"ok": False, "ram_gb": round(ram, 1), "reason": "unplannable"}


# ── Config + paths ─────────────────────────────────────────────────


def _config_path() -> Path:
    return workspaces.config_dir() / "localllm.json"


def models_dir() -> Path:
    return statedir.state_root() / "models"


def server_log_path() -> Path:
    """Default/Ornith llama-server log (legacy slot key ``default``).

    Watch and spawn must use ``watch_log_path`` / ``server_log_path_for``
    so an MLX slot is not mistaken for this file.
    """
    return statedir.state_root() / "llama-server.log"


def server_process_label(
    cfg: dict[str, Any] | None = None,
    *,
    candidate_id: str | None = None,
) -> str:
    """Short name for the managed process (log header, Watch thread)."""
    cid = str(candidate_id or (cfg or {}).get("candidate_id") or "").strip()
    backend = str((cfg or {}).get("backend") or "")
    if cid.startswith("mlx:") or backend == "mlx":
        return "mlx-server"
    return "llama-server"


def watch_log_path(
    cfg: dict[str, Any] | None = None,
    candidate_id: str | None = None,
) -> Path:
    """Log file Settings → Watch server should tail.

    Spawn writes ``server_log_path_for(_slot_key(cfg))``. Watch used to
    always open ``llama-server.log`` (the Ornith default slot), so an
    MLX model serving on another port showed a leftover llama.cpp
    bind-fail instead of ``mlx_lm.server``.
    """
    key = str(candidate_id or "").strip()
    if not key:
        if cfg is None:
            cfg = load_config()
        key = _slot_key(cfg) if cfg else "default"
    return server_log_path_for(key)


# ── Model harness (silent for casual users, editable for power users) ─
# A small operating-rules block appended to the system prompt for the
# models listed in its `applies_to` frontmatter (default: the local
# llama.cpp model). Ornith is capable but, being smaller, loops when a
# tool errors or no-ops: it starts INTROSPECTING ("I called the wrong
# tool" → "why did I call the wrong tool" → …) and spirals instead of
# moving on. The harness is deliberately anti-introspective — it frames
# the model as an executor, forbids self-analysis, and biases hard
# toward "do something different or STOP". Measured (Session 33) to cut
# a delete-tool loop ~3x and make the model self-terminate + report
# rather than run out the turn cap. This beats reasoning-OFF, which
# threw away the model's actual capability. It lives in an editable
# Markdown file so a power user can tune it (Settings → advanced) and
# apply it to more models; it also AUTO-TUNES (harness_append_rule) and
# is periodically consolidated by a strong model once it grows large
# (see the daemon's refine path).

DEFAULT_HARNESS = """\
---
applies_to: llamacpp mlx
---

You are an executor. Act; do not describe, rate, or explain yourself.

Each step: make ONE tool call, or give the final answer. If a call
errors or changes nothing, immediately do something different — or STOP
and answer with what you have. Never repeat a call. Do not analyze your
own tool choices and never call a tool "wrong": reason only about the
task in front of you, not about yourself.

STOP as soon as the goal is met, and answer plainly.
Write only what your sources or the task give you. Do NOT invent
specific numbers, dates, equations, definitions, or named methods — if
you are unsure of a specific, leave it out or mark it unverified rather
than guess. (This is about the content you output, not a cue to
re-examine yourself.)
For the knowledge base, use the wiki tools directly (search_wiki,
read_wiki_page, wiki_neighbors).
To curate, call ce_epoch_summary once, then search_wiki / read
pages, then propose_wiki_page with scaffold=true (light outline
for Reviews — not a finished encyclopedia). Do not run a full
sweep or invent facts. Skills: load_skill(name) returns
frontmatter + headings; then section="Heading" one chapter.
Never request detail=full. Reviews is a backlog.
"""

# The judge-refine ceiling: once the harness passes this many lines the
# daemon runs a strong model to consolidate + tighten it (dedupe,
# merge, drop stale rules). Deduped appends keep day-to-day growth slow;
# this is the backstop against unbounded, unoptimized drift. Kept small
# (pi-agent minimalism) so the harness stays high-signal.
HARNESS_REFINE_LINES = 150
_HARNESS_HARD_CAP = 40_000  # absolute safety cap (chars) on any write


def harness_path() -> Path:
    return workspaces.config_dir() / "model-harness.md"


def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Return ({key: value}, body) from a leading `--- ... ---` block."""
    meta: dict[str, str] = {}
    body = text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            block = text[3:end].strip()
            body = text[end + 4:].lstrip("\n")
            for line in block.splitlines():
                if ":" in line:
                    k, _, v = line.partition(":")
                    meta[k.strip().lower()] = v.strip()
    return meta, body


def read_harness() -> str:
    """The harness text as load_harness returns it, without writing the
    default file when none exists. For read-only requests."""
    try:
        txt = harness_path().read_text(encoding="utf-8").strip()
    except OSError:
        return DEFAULT_HARNESS
    return txt or DEFAULT_HARNESS


def load_harness() -> str:
    """The full harness file (frontmatter + rules), for editing. Seeds
    DEFAULT_HARNESS on first read. Never raises."""
    p = harness_path()
    try:
        if p.is_file():
            txt = p.read_text(encoding="utf-8").strip()
            if txt:
                return txt
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(DEFAULT_HARNESS, encoding="utf-8")
    except OSError:
        pass
    return DEFAULT_HARNESS


def save_harness(text: str) -> None:
    """Persist an edited harness (power-user editor / judge refine)."""
    p = harness_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text[:_HARNESS_HARD_CAP], encoding="utf-8")


LOCAL_PROVIDER_IDS = frozenset({"mlx", "llamacpp", "ollama"})


def is_local_provider(provider_id: str) -> bool:
    """On-device HTTP backends that need the RAM-scaled tool desk.

    Independent of the harness ``applies_to`` list — that list only
    controls whether the anti-loop rules are appended. A seeded
    harness that still says ``applies_to: llamacpp`` must not send
    the full 65-tool rail prompt to a 4B MLX model (~15k prefill).
    """
    return str(provider_id or "") in LOCAL_PROVIDER_IDS


def harness_applies_to(provider_id: str) -> bool:
    """Whether the harness targets `provider_id` (its `applies_to`
    frontmatter — a space/comma list; default every local backend)."""
    meta, _ = _split_frontmatter(load_harness())
    raw = meta.get("applies_to", "llamacpp mlx ollama")
    ids = {t.strip() for t in raw.replace(",", " ").split() if t.strip()}
    if provider_id in ids:
        return True
    # Pre-MLX seed files listed only llamacpp. Still attach the
    # harness to the other on-device providers.
    return ids <= {"llamacpp"} and is_local_provider(provider_id)


def harness_body() -> str:
    """Just the rules (frontmatter stripped) — what goes in the prompt."""
    _, body = _split_frontmatter(load_harness())
    return body.strip()


def harness_line_count() -> int:
    return len(load_harness().splitlines())


def harness_append_rule(rule: str) -> bool:
    """Auto-tune: append one concise `- ...` rule, deduped. Returns True
    if added. Dedupe (on a normalized prefix) plus the daemon's judge-
    refine at HARNESS_REFINE_LINES keep it from drifting unbounded."""
    rule = " ".join(rule.split()).strip().lstrip("-").strip()
    if not rule:
        return False
    cur = load_harness()
    if rule.lower()[:60] in cur.lower():
        return False
    if len(cur) + len(rule) + 8 > _HARNESS_HARD_CAP:
        return False
    try:
        save_harness(cur.rstrip() + f"\n- {rule}\n")
        return True
    except OSError:
        return False


def load_config() -> dict[str, Any] | None:
    p = _config_path()
    if not p.is_file():
        return None
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(cfg, dict):
        return None
    if cfg.get("file"):
        return cfg
    # MLX configs have repo / local_path, never a GGUF `file`. Treating
    # them as missing made Settings show ACTIVE + "not responding"
    # (status never probed the port) and blocked boot respawn.
    if cfg.get("backend") == "mlx" and (cfg.get("repo") or cfg.get("local_path") or cfg.get("model")):
        return cfg
    return None


def save_config(cfg: dict[str, Any]) -> None:
    p = _config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    atomicio.write_json_atomic(p, cfg)


# ── Install pipeline (async; caller tracks progress via `rec`) ────


def server_binary() -> str | None:
    p = shutil.which("llama-server")
    if p:
        return p
    for cand in ("/opt/homebrew/bin/llama-server", "/usr/local/bin/llama-server"):
        if Path(cand).is_file():
            return cand
    return None


def _brew() -> str | None:
    p = shutil.which("brew")
    if p:
        return p
    for cand in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
        if Path(cand).is_file():
            return cand
    return None


async def ensure_llama_cpp(rec: dict[str, Any]) -> str:
    """llama-server on PATH, or install via Homebrew. Returns the
    binary path; raises RuntimeError with instructions otherwise."""
    binp = server_binary()
    if binp:
        return binp
    brew = _brew()
    if not brew:
        raise RuntimeError(
            "llama.cpp isn't installed and Homebrew wasn't found. "
            "Install Homebrew (https://brew.sh) or `llama.cpp` manually, "
            "then retry."
        )
    rec["step"] = "installing llama.cpp (brew)"
    proc = await asyncio.create_subprocess_exec(
        brew, "install", "llama.cpp",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out_b, _ = await asyncio.wait_for(proc.communicate(), 1800)
    if proc.returncode != 0:
        tail = out_b.decode(errors="replace").strip().splitlines()[-6:]
        raise RuntimeError("brew install llama.cpp failed:\n" + "\n".join(tail))
    binp = server_binary()
    if not binp:
        raise RuntimeError("brew finished but llama-server still isn't on PATH")
    return binp


async def _download_one(
    repo: str, rel: str, rec: dict[str, Any],
    *, expect_bytes: float, base_done: float, grand_total: float,
) -> Path:
    """Fetch one repo file to models_dir(), resumable via curl -C -.

    Progress is reported against the whole install (`base_done` bytes
    already fetched out of `grand_total`), so a split GGUF shows one
    monotonic bar rather than restarting per shard.
    """
    dest = models_dir() / rel.rsplit("/", 1)[-1]
    if dest.is_file() and dest.stat().st_size > expect_bytes * 0.97:
        return dest  # already downloaded
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    url = f"{_HF_BASE}/{repo}/resolve/main/{rel}"
    from . import http as sbhttp
    sbhttp.assert_egress(url)
    proc = await asyncio.create_subprocess_exec(
        "curl", "-L", "--fail", "-C", "-", "-o", str(part), url,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    while True:
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
            break
        except asyncio.TimeoutError:
            try:
                got = base_done + part.stat().st_size
                rec["percent"] = min(99, int(got / max(grand_total, 1.0) * 100))
            except OSError:
                pass
    if proc.returncode != 0:
        raise RuntimeError(
            f"download failed for {rel} (curl rc={proc.returncode}); it "
            "resumes from where it stopped — click Install again"
        )
    part.rename(dest)
    return dest


async def download_gguf(
    repo: str, fname: str, expect_gb: float, rec: dict[str, Any],
    *, parts: list[str] | None = None,
) -> Path:
    """Fetch a model's GGUF weights; return the path llama-server loads.

    `parts` carries the repo-relative paths to fetch. Large models are
    published as split GGUFs (`…-00001-of-00003.gguf`) — every shard has
    to land in the same directory, and llama-server is then pointed at
    the FIRST one, which reads its siblings. A single-file model is just
    the one-element case.
    """
    rel_paths = list(parts or [fname])
    total = expect_gb * 1e9
    if len(rel_paths) > 1:
        rec["step"] = (
            f"downloading {fname} ({expect_gb:.1f} GB, "
            f"{len(rel_paths)} parts)"
        )
    else:
        rec["step"] = f"downloading {fname} ({expect_gb:.1f} GB)"

    first: Path | None = None
    done_bytes = 0.0
    for rel in rel_paths:
        share = total / len(rel_paths)
        p = await _download_one(
            repo, rel, rec,
            expect_bytes=share, base_done=done_bytes, grand_total=total,
        )
        if first is None or rel.rsplit("/", 1)[-1] == fname:
            first = p
        try:
            done_bytes += p.stat().st_size
        except OSError:
            done_bytes += share
    rec["percent"] = 100
    assert first is not None
    return first


# ── Managed llama-server ───────────────────────────────────────────
# Multi-active: ``app["localllm_servers"]`` maps candidate_id →
# {proc, logf, cfg, port}. Legacy single ``localllm_proc`` is kept in
# sync with the *active* server for older call sites.


def server_url_for(cfg: dict[str, Any] | None = None) -> str:
    """OpenAI-compatible base URL for the active (or given) config."""
    if cfg is None:
        cfg = load_config() or {}
    port = int(cfg.get("port") or PORT)
    return f"http://127.0.0.1:{port}"


def server_args(binp: str, cfg: dict[str, Any]) -> list[str]:
    """Argv for the managed local server backing ``cfg``.

    Two shapes, both ending up on an OpenAI-compatible port so the
    gateway's streaming path is identical: `llama-server` for GGUF, and
    `mlx_lm.server` for MLX weights on Apple silicon (which loads from a
    HF repo id and manages its own weight cache — no `-m <file>`).
    """
    if cfg.get("backend") == "mlx":
        # Prefer a local snapshot (HF cache) so first start does not
        # hit the network. mlx_lm.server --model accepts a dir.
        model = (
            cfg.get("local_path")
            or cfg.get("repo")
            or cfg.get("model")
        )
        # 4B-class Metal OOM: default prompt cache is 10 sequences with
        # no byte cap (Watch showed 2.26 GB + weights), concurrency 8/32,
        # thinking ON. Cap cache, batching, and the thinking default.
        cache_bytes = str(cfg.get("prompt_cache_bytes") or "512MB")
        return [
            binp,
            "--host", "127.0.0.1",
            "--port", str(cfg.get("port") or PORT),
            "--model", str(model),
            "--prompt-cache-size", "2",
            "--prompt-cache-bytes", cache_bytes,
            "--prompt-concurrency", "1",
            "--decode-concurrency", "1",
            "--prefill-step-size", "1024",
            "--max-tokens", str(int(cfg.get("max_tokens") or MLX_MAX_TOKENS)),
            "--chat-template-args", json.dumps({"enable_thinking": False}),
        ]
    return [
        binp,
        "-m", str(cfg["file"]),
        "--host", "127.0.0.1",
        "--port", str(cfg.get("port") or PORT),
        "-c", str(cfg.get("ctx") or 32768),
        "--flash-attn", "on",
        "--cache-type-k", cfg.get("kv_quant") or "q8_0",
        "--cache-type-v", cfg.get("kv_quant") or "q8_0",
        "--jinja",
        "--alias", str(cfg.get("alias") or "ornith"),
    ]


def binary_for(cfg: dict[str, Any]) -> str | None:
    """The server binary this config needs, or None if not installed."""
    if cfg.get("backend") == "mlx":
        from . import local_models
        return local_models.mlx_binary()
    return server_binary()


def _servers(app: dict) -> dict[str, dict[str, Any]]:
    return app.setdefault("localllm_servers", {})


def _slot_key(cfg: dict[str, Any]) -> str:
    return str(
        cfg.get("candidate_id")
        or cfg.get("alias")
        or cfg.get("model")
        or "default"
    )


def _is_managed_server_cmd(cmd: str) -> bool:
    """True if ``cmd`` is a llama-server or mlx_lm.server we spawned."""
    return "llama-server" in cmd or "mlx_lm.server" in cmd


def _ps_pid_args() -> list[tuple[int, str]]:
    try:
        out = subprocess.check_output(
            ["ps", "-ax", "-o", "pid=", "-o", "args="],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return []
    rows: list[tuple[int, str]] = []
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        try:
            rows.append((int(parts[0]), parts[1]))
        except ValueError:
            continue
    return rows


def _cmd_targets_port(cmd: str, port: int) -> bool:
    token = str(int(port))
    return f"--port {token}" in cmd or f"--port={token}" in cmd


def mlx_cmd_max_tokens(cmd: str) -> int | None:
    """``--max-tokens`` from an mlx_lm.server command line, if present."""
    m = re.search(r"--max-tokens(?:=|\s+)(\d+)", cmd or "")
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def mlx_running_max_tokens(port: int) -> int | None:
    """Token cap of the mlx_lm.server currently aimed at ``port``."""
    for _pid, cmd in _ps_pid_args():
        if "mlx_lm.server" not in cmd:
            continue
        if not _cmd_targets_port(cmd, port):
            continue
        return mlx_cmd_max_tokens(cmd)
    return None


def mlx_needs_token_restart(port: int, *, want: int = MLX_MAX_TOKENS) -> bool:
    """True when a live MLX server is capped below the wiki-health budget."""
    cap = mlx_running_max_tokens(port)
    if cap is None:
        # An older server with no --max-tokens flag used the 512 default.
        for _pid, cmd in _ps_pid_args():
            if "mlx_lm.server" in cmd and _cmd_targets_port(cmd, port):
                return True
        return False
    return cap < int(want)


def _port_from_cmd(cmd: str) -> int | None:
    m = re.search(r"--port(?:=|\s+)(\d+)", cmd)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


def _pids_listening_on(port: int) -> set[int]:
    """PIDs with a TCP LISTEN socket on ``port`` (lsof)."""
    try:
        out = subprocess.check_output(
            ["lsof", "-nP", f"-iTCP:{int(port)}", "-sTCP:LISTEN", "-t"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return set()
    pids: set[int] = set()
    for line in out.split():
        try:
            pids.add(int(line))
        except ValueError:
            continue
    return pids


def _match_installed(
    cmd: str,
    port: int | None,
    installed: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Map a live llama/mlx process back to a registry row."""
    by_port: dict[str, Any] | None = None
    for meta in installed:
        if not isinstance(meta, dict):
            continue
        if port is not None and meta.get("port") is not None:
            try:
                if int(meta["port"]) == int(port):
                    by_port = meta
            except (TypeError, ValueError):
                pass
        path = str(meta.get("file") or meta.get("local_path") or "")
        if path and path in cmd:
            return meta
        alias = str(meta.get("alias") or "")
        if alias and f"--alias {alias}" in cmd:
            return meta
        repo = str(meta.get("repo") or "")
        if repo and repo in cmd:
            return meta
    return by_port


def _discover_managed_listeners(
    installed: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """llama-server / mlx_lm.server processes that currently hold a port.

    Daemon refresh orphans (``start_new_session``) are invisible in
    ``app["localllm_servers"]`` but still serve — Settings must list
    them so Stop is offered.
    """
    installed = installed or []
    rows: list[dict[str, Any]] = []
    seen_ports: set[int] = set()
    listen_cache: dict[int, set[int]] = {}
    for pid, cmd in _ps_pid_args():
        if pid == os.getpid() or not _is_managed_server_cmd(cmd):
            continue
        port = _port_from_cmd(cmd)
        if port is None or port in seen_ports:
            continue
        if port not in listen_cache:
            listen_cache[port] = _pids_listening_on(port)
        if pid not in listen_cache[port]:
            continue
        seen_ports.add(port)
        match = _match_installed(cmd, port, installed)
        backend = "mlx" if "mlx_lm.server" in cmd else "llamacpp"
        rows.append({
            "id": str((match or {}).get("id") or f"orphan:{port}"),
            "port": port,
            "alive": True,
            "pid": pid,
            "alias": (match or {}).get("alias"),
            "file": (match or {}).get("file"),
            "model_label": (match or {}).get("label") or (match or {}).get("model_label"),
            "backend": backend,
            "orphan": True,
        })
    return rows


def _managed_pids_for_port(port: int) -> list[int]:
    """llama-server / mlx_lm.server processes aimed at ``port``.

    Includes copies that failed to bind (daemon refresh orphans) so
    spawn can reap them, not only the listener lsof would see.
    """
    me = os.getpid()
    out: list[int] = []
    for pid, cmd in _ps_pid_args():
        if pid == me:
            continue
        if not _is_managed_server_cmd(cmd):
            continue
        if _cmd_targets_port(cmd, port):
            out.append(pid)
    return out


async def _free_managed_port(port: int) -> None:
    """Stop leftover managed servers still claiming ``port``.

    ``spawn_server`` uses ``start_new_session``, so a daemon refresh
    can orphan the previous mlx_lm.server / llama-server. The next
    spawn then fails to bind while ``/v1/models`` still hits the
    orphan — Watch looks like a bind-fail, curate looks like a
    server error against a process the daemon no longer owns.
    """
    pids = _managed_pids_for_port(port)
    if not pids:
        return
    log.info("freeing port %s: stopping leftover pids %s", port, pids)
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.time() + 8
    while time.time() < deadline:
        left = _managed_pids_for_port(port)
        if not left:
            return
        await asyncio.sleep(0.2)
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    for pid in _managed_pids_for_port(port):
        try:
            os.kill(pid, sigkill)
        except ProcessLookupError:
            pass


async def _stop_slot(app: dict, key: str) -> None:
    servers = _servers(app)
    slot = servers.pop(key, None)
    if not slot:
        return
    proc = slot.get("proc")
    logf = slot.get("logf")
    if proc is not None and proc.returncode is None:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), 10)
        except (asyncio.TimeoutError, ProcessLookupError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    if logf is not None:
        try:
            logf.close()
        except OSError:
            pass
    if app.get("localllm_proc") is proc:
        app["localllm_proc"] = None
        app["localllm_logf"] = None


async def ensure_mlx_token_budget(app: dict, cfg: dict[str, Any]) -> bool:
    """Restart a live MLX server whose ``--max-tokens`` is still the old 512 cap.

    Wiki-health asks for 700 tokens. A server left running from before
    the 1024 default answers ``/v1/models`` and looks healthy, then
    truncates the check. Returns True when a restart was started.
    """
    if str(cfg.get("backend") or "") != "mlx":
        return False
    port = int(cfg.get("port") or PORT)
    want = int(cfg.get("max_tokens") or MLX_MAX_TOKENS)
    if not mlx_needs_token_restart(port, want=want):
        return False
    log.info(
        "mlx server on port %s is capped below %s tokens; restarting",
        port, want,
    )
    await spawn_server(app, cfg)
    return True


async def spawn_server(app: dict, cfg: dict[str, Any]) -> None:
    """Start the managed local server for ``cfg`` (llama-server or
    ``mlx_lm.server``). Chat uses ``load_config``'s port, not a
    leftover process on another slot.

    If another server already owns this candidate_id, it is replaced.
    Other candidates keep running (multi-active). Call ``activate`` via
    local_models to retarget the ladder / config.
    """
    key = _slot_key(cfg)
    await _stop_slot(app, key)
    # Free port if another dead/stale slot holds the same port
    port = int(cfg.get("port") or PORT)
    for other_key, slot in list(_servers(app).items()):
        if int((slot.get("cfg") or {}).get("port") or 0) == port:
            await _stop_slot(app, other_key)
    # Orphans from a previous daemon (start_new_session) still occupy
    # the port; stop_slot only knows about *this* process's children.
    await _free_managed_port(port)

    binp = binary_for(cfg)
    if not binp:
        log.warning(
            "localllm configured (%s) but its server binary was not found",
            cfg.get("backend") or "llamacpp",
        )
        return
    logp = server_log_path_for(key)
    label = server_process_label(cfg, candidate_id=key)
    logp.parent.mkdir(parents=True, exist_ok=True)
    argv = server_args(binp, cfg)
    try:
        logf = logp.open("w", encoding="utf-8")
        logf.write(f"# {label} starting: {' '.join(argv)}\n")
        logf.flush()
    except OSError:
        logf = None
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=(logf or asyncio.subprocess.DEVNULL),
        stderr=(asyncio.subprocess.STDOUT if logf else asyncio.subprocess.DEVNULL),
        start_new_session=True,
    )
    _servers(app)[key] = {"proc": proc, "logf": logf, "cfg": dict(cfg), "port": port}
    # Legacy mirrors: active/primary process for status helpers
    active_id = str((load_config() or {}).get("candidate_id") or "")
    if not active_id or active_id == key or key in ("default", "ornith", "ornith-9b"):
        app["localllm_proc"] = proc
        app["localllm_logf"] = logf
    log.info(
        "%s started key=%s pid=%d port=%s ctx=%s backend=%s",
        label, key, proc.pid, port, cfg.get("ctx"),
        cfg.get("backend") or "llamacpp",
    )
    if str(cfg.get("backend") or "") == "mlx":
        asyncio.create_task(_remember_mlx_when_ready(dict(cfg)))


async def _remember_mlx_when_ready(cfg: dict[str, Any]) -> None:
    """Record the id MLX actually serves once the port answers."""
    try:
        if await wait_healthy(port=int(cfg.get("port") or PORT)):
            await remember_mlx_served_model(cfg)
    except Exception:  # noqa: BLE001
        log.debug("could not record MLX served model", exc_info=True)


async def stop_server(
    app: dict,
    candidate_id: str | None = None,
    *,
    port: int | None = None,
) -> None:
    """Stop one server (by id) or all managed servers.

    ``port`` is required to reap a leftover llama-server / mlx_lm.server
    this daemon did not spawn (refresh orphan). ``_stop_slot`` alone
    no-ops when the process is not in ``app["localllm_servers"]``.
    """
    if candidate_id:
        slot = _servers(app).get(candidate_id)
        if port is None and slot:
            try:
                port = int(
                    slot.get("port")
                    or (slot.get("cfg") or {}).get("port")
                    or 0,
                ) or None
            except (TypeError, ValueError):
                port = None
        await _stop_slot(app, candidate_id)
        if port:
            await _free_managed_port(int(port))
        return
    ports: set[int] = set()
    for key, slot in list(_servers(app).items()):
        try:
            p = int(slot.get("port") or (slot.get("cfg") or {}).get("port") or 0)
        except (TypeError, ValueError):
            p = 0
        if p:
            ports.add(p)
        await _stop_slot(app, key)
    # Legacy single-proc leftover
    proc = app.get("localllm_proc")
    if proc is not None and proc.returncode is None:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), 10)
        except (asyncio.TimeoutError, ProcessLookupError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    app["localllm_proc"] = None
    for p in ports:
        await _free_managed_port(p)


def running_servers(
    app: dict,
    installed: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Tracked slots plus leftover managed listeners (orphans)."""
    out: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    by_port: dict[int, dict[str, Any]] = {}
    for key, slot in _servers(app).items():
        proc = slot.get("proc")
        cfg = slot.get("cfg") or {}
        alive = proc is not None and proc.returncode is None
        port = slot.get("port") or cfg.get("port")
        try:
            port_i = int(port) if port is not None else None
        except (TypeError, ValueError):
            port_i = None
        row: dict[str, Any] = {
            "id": key,
            "port": port_i if port_i is not None else port,
            "alive": alive,
            "pid": getattr(proc, "pid", None) if alive else None,
            "alias": cfg.get("alias"),
            "file": cfg.get("file"),
            "model_label": cfg.get("model_label"),
            "backend": cfg.get("backend") or "llamacpp",
            "orphan": False,
        }
        out.append(row)
        by_id[key] = row
        if port_i is not None:
            by_port[port_i] = row
    for found in _discover_managed_listeners(installed):
        port_i = found.get("port")
        existing = by_id.get(str(found.get("id") or ""))
        if existing is None and port_i is not None:
            existing = by_port.get(int(port_i))
        if existing is not None:
            tracked_pid = existing.get("pid")
            existing["alive"] = True
            existing["pid"] = found.get("pid")
            existing["orphan"] = tracked_pid != found.get("pid")
            if found.get("backend"):
                existing["backend"] = found["backend"]
            continue
        out.append(found)
        by_id[str(found["id"])] = found
        if port_i is not None:
            by_port[int(port_i)] = found
    return out


def server_log_path_for(key: str = "default") -> Path:
    if key in ("default", "ornith", "ornith-9b", ""):
        return server_log_path()
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", key)[:48]
    return statedir.state_root() / f"llama-server-{safe}.log"


async def list_served_models(port: int | None = None) -> list[str]:
    """Model ids advertised on ``GET /v1/models``, or []."""
    import aiohttp
    p = int(port or (load_config() or {}).get("port") or PORT)
    timeout = aiohttp.ClientTimeout(total=3)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(f"http://127.0.0.1:{p}/v1/models") as resp:
                if resp.status != 200:
                    return []
                body = await resp.json(content_type=None)
    except Exception:  # noqa: BLE001
        return []
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for row in data:
        if isinstance(row, dict):
            mid = str(row.get("id") or "").strip()
            if mid:
                out.append(mid)
    return out


async def server_healthy(port: int | None = None) -> bool:
    import aiohttp
    p = int(port or (load_config() or {}).get("port") or PORT)
    timeout = aiohttp.ClientTimeout(total=3)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as s:
            try:
                async with s.get(f"http://127.0.0.1:{p}/health") as resp:
                    if resp.status == 200:
                        return True
            except Exception:  # noqa: BLE001
                pass
            # mlx_lm.server is OpenAI-compat and often has no /health.
            async with s.get(f"http://127.0.0.1:{p}/v1/models") as resp:
                if resp.status != 200:
                    return False
                try:
                    body = await resp.json(content_type=None)
                except Exception:  # noqa: BLE001
                    return True
                data = body.get("data") if isinstance(body, dict) else None
                # An empty catalogue is a bound port, not a loaded model.
                if isinstance(data, list):
                    return any(
                        isinstance(row, dict) and row.get("id")
                        for row in data
                    )
                return True
    except Exception:  # noqa: BLE001
        return False


_WARMUP_S = 120


async def remember_mlx_served_model(cfg: dict[str, Any]) -> dict[str, Any]:
    """Persist the id mlx_lm.server actually lists, so chat never
    sends a Switch Bay alias that 404s as model-not-found."""
    if str(cfg.get("backend") or "") != "mlx":
        return cfg
    port = int(cfg.get("port") or PORT)
    listed = await list_served_models(port)
    local = str(cfg.get("local_path") or "").strip()
    repo = str(cfg.get("repo") or "").strip()
    pick = next((c for c in (local, repo) if c and c in listed), "")
    if not pick and local:
        try:
            resolved = str(Path(local).resolve())
        except OSError:
            resolved = ""
        if resolved and resolved in listed:
            pick = resolved
    out = dict(cfg)
    out["served_model"] = pick or "default_model"
    save_config(out)
    return out


async def wait_healthy(
    timeout_s: float = _WARMUP_S, port: int | None = None,
) -> bool:
    """A 30 GB model takes a while to mmap + warm — poll /health."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if await server_healthy(port):
            return True
        await asyncio.sleep(2)
    return False
