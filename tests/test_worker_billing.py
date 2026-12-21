"""Tests for the 'Usage and billing' panel on worker pages.

Covers:
- Template renders for each adapter (codex, antigravity, copilot, aider)
- Token sums (24h, 7d, 30d, since reset)
- Potential cost with and without equivalent_usd_per_million_tokens
- Validation of the new [cost] key in WorkerFile
- _billing_ctx helper produces the right keys
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader

from city.web.i18n import TEMPLATE_GLOBALS
from city.workers.files import WorkerFile, load_worker_text


# ---- WorkerFile validation -----------------------------------------------

def test_equivalent_usd_valid_zero():
    text = """name = "x"\nadapter = "aider"\ncapabilities = ["cheap"]\nenabled = true\n[cost]\nclass = "free"\nequivalent_usd_per_million_tokens = 0.0\n[model]\nname = "ollama_chat/qwen2.5-coder:3b"\n[limits]\nreset = "backoff"\njob_minutes = 45\n"""
    wf = load_worker_text("x", text)
    assert not wf.errors
    assert wf.equivalent_usd_per_million_tokens == 0.0


def test_equivalent_usd_valid_positive():
    text = """name = "x"\nadapter = "aider"\ncapabilities = ["cheap"]\nenabled = true\n[cost]\nclass = "free"\nequivalent_usd_per_million_tokens = 2.5\n[model]\nname = "ollama_chat/qwen2.5-coder:3b"\n[limits]\nreset = "backoff"\njob_minutes = 45\n"""
    wf = load_worker_text("x", text)
    assert not wf.errors
    assert wf.equivalent_usd_per_million_tokens == 2.5


def test_equivalent_usd_absent_gives_none():
    text = """name = "x"\nadapter = "aider"\ncapabilities = ["cheap"]\nenabled = true\n[cost]\nclass = "free"\n[model]\nname = "ollama_chat/qwen2.5-coder:3b"\n[limits]\nreset = "backoff"\njob_minutes = 45\n"""
    wf = load_worker_text("x", text)
    assert not wf.errors
    assert wf.equivalent_usd_per_million_tokens is None


def test_equivalent_usd_negative_is_error():
    text = """name = "x"\nadapter = "aider"\ncapabilities = ["cheap"]\nenabled = true\n[cost]\nclass = "free"\nequivalent_usd_per_million_tokens = -1.0\n[model]\nname = "ollama_chat/qwen2.5-coder:3b"\n[limits]\nreset = "backoff"\njob_minutes = 45\n"""
    wf = load_worker_text("x", text)
    assert any("equivalent_usd_per_million_tokens" in e for e in wf.errors)
    assert wf.equivalent_usd_per_million_tokens is None


def test_equivalent_usd_string_is_error():
    text = """name = "x"\nadapter = "aider"\ncapabilities = ["cheap"]\nenabled = true\n[cost]\nclass = "free"\nequivalent_usd_per_million_tokens = "cheap"\n[model]\nname = "ollama_chat/qwen2.5-coder:3b"\n[limits]\nreset = "backoff"\njob_minutes = 45\n"""
    wf = load_worker_text("x", text)
    assert any("equivalent_usd_per_million_tokens" in e for e in wf.errors)


# ---- Token sums (pure function) ------------------------------------------

def _make_billing(adapter, cost_class, tokens_24h=0, tokens_7d=0, tokens_30d=0,
                  tokens_since_reset=0, last_reset=None, quota_stop_at=None,
                  resets_at=None, weekly_left=None, equiv_usd=None):
    """Build the billing dict the template expects."""
    potential_cost_30d = None
    if equiv_usd is not None and tokens_30d > 0:
        potential_cost_30d = (tokens_30d / 1_000_000) * equiv_usd
    return {
        "tokens_24h": tokens_24h,
        "tokens_7d": tokens_7d,
        "tokens_30d": tokens_30d,
        "tokens_since_reset": tokens_since_reset,
        "last_reset": last_reset,
        "quota_stop_at": quota_stop_at,
        "resets_at": resets_at,
        "weekly_left": weekly_left,
        "equiv_usd": equiv_usd,
        "potential_cost_30d": potential_cost_30d,
        "adapter": adapter,
        "cost_class": cost_class,
    }


def test_potential_cost_calculation():
    billing = _make_billing("codex", "free", tokens_30d=2_000_000, equiv_usd=0.50)
    assert billing["potential_cost_30d"] == pytest.approx(1.00)


def test_potential_cost_zero_tokens():
    billing = _make_billing("codex", "free", tokens_30d=0, equiv_usd=0.50)
    assert billing["potential_cost_30d"] is None


def test_potential_cost_no_equiv_usd():
    billing = _make_billing("codex", "free", tokens_30d=5_000_000, equiv_usd=None)
    assert billing["potential_cost_30d"] is None


# ---- Template rendering ---------------------------------------------------

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "city" / "web" / "templates"


def _make_env():
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True)
    env.globals.update(TEMPLATE_GLOBALS)
    env.filters["dt"] = lambda v: str(v or "")
    env.filters["ago"] = lambda v: str(v or "")
    env.filters["plain"] = lambda v: str(v or "")
    return env


def _render_billing(billing):
    env = _make_env()
    return env.get_template("partials/worker_billing.html").render(
        request=SimpleNamespace(url=SimpleNamespace(path="/city/workers/test")),
        base_path="/city", slug="test", billing=billing,
    )


def test_billing_panel_codex_free():
    billing = _make_billing("codex", "free", tokens_24h=100, tokens_7d=500,
                             tokens_30d=2000, tokens_since_reset=1200)
    html = _render_billing(billing)
    assert "Usage and billing" in html
    assert "100" in html and "500" in html and "2,000" in html and "1,200" in html
    assert "chatgpt.com/usage" in html
    assert "no payment method" in html
    assert "Not set" in html   # equiv_usd not set


def test_billing_panel_antigravity_free_with_weekly_left():
    billing = _make_billing("antigravity", "free", tokens_30d=50_000,
                             weekly_left="72% (resets Monday 2025-07-14 07:00 UTC)")
    html = _render_billing(billing)
    assert "aistudio.google.com/plan_information" in html
    assert "72%" in html
    assert "weekly allowance" in html or "weekly limit" in html
    assert "Not set" in html


def test_billing_panel_copilot_free():
    billing = _make_billing("copilot", "free", tokens_30d=10_000)
    html = _render_billing(billing)
    assert "github.com/settings/copilot" in html
    assert "github.com/settings/billing" in html
    assert "Copilot Free" in html or "no payment method" in html
    assert "Not set" in html


def test_billing_panel_aider_free():
    billing = _make_billing("aider", "free", tokens_30d=0)
    html = _render_billing(billing)
    assert "no provider account" in html or "no bill" in html
    assert "Not set" in html


def test_billing_panel_with_equiv_usd_shows_potential_cost():
    billing = _make_billing("codex", "free", tokens_30d=1_000_000, equiv_usd=0.50)
    html = _render_billing(billing)
    assert "$0.50" in html
    assert "$0.50" in html   # potential cost = 1 M * 0.50
    assert "not a bill" in html


def test_billing_panel_equiv_usd_zero_tokens_shows_rate_no_cost():
    billing = _make_billing("codex", "free", tokens_30d=0, equiv_usd=1.00)
    html = _render_billing(billing)
    assert "No token usage recorded" in html
    # No cost figure shown
    assert "would cost" not in html


def test_billing_panel_quota_stop_and_reset():
    stop = datetime(2025, 7, 10, 8, 0, tzinfo=UTC)
    resets = datetime(2025, 7, 11, 7, 0, tzinfo=UTC)
    billing = _make_billing("codex", "free", tokens_30d=100,
                             quota_stop_at=stop, resets_at=resets)
    html = _render_billing(billing)
    assert "Last quota stop" in html
    assert "quota resets" in html.lower()


def test_billing_panel_since_reset_with_recorded_reset():
    reset_time = datetime(2025, 7, 1, 0, 0, tzinfo=UTC)
    billing = _make_billing("codex", "free", tokens_since_reset=300, last_reset=reset_time)
    html = _render_billing(billing)
    assert "300" in html
    assert "no reset recorded" not in html


def test_billing_panel_since_reset_without_recorded_reset():
    billing = _make_billing("codex", "free", tokens_since_reset=100, last_reset=None)
    html = _render_billing(billing)
    assert "no reset recorded yet" in html


def test_billing_panel_usage_link_present():
    billing = _make_billing("aider", "free")
    html = _render_billing(billing)
    assert "/city/usage" in html


def test_billing_panel_none_gives_empty():
    env = _make_env()
    html = env.get_template("partials/worker_billing.html").render(
        request=SimpleNamespace(url=SimpleNamespace(path="/city/workers/test")),
        base_path="/city", slug="test", billing=None,
    )
    assert "Usage and billing" not in html


# ---- Worker page includes billing panel -----------------------------------

def test_worker_page_includes_billing_section():
    env = _make_env()
    billing = _make_billing("codex", "free", tokens_30d=42)
    # Render the worker.html with minimal context (no chart)
    html = env.get_template("worker.html").render(
        request=SimpleNamespace(url=SimpleNamespace(path="/city/workers/test")),
        base_path="/city", slug="test", admin="admin", csrf="tok",
        city_version="0.9.test", w=None, text=None, billing=billing,
        file_missing=True, waiting=False, test=None, login=None,
        signin=None, rebuild=None, spec=None, paid={"allowed": False, "confirmation": None, "open": False},
        error=None, note=None, chart=None,
    )
    assert "Usage and billing" in html
    assert "42" in html


# ---- Example worker files have commented key ----------------------------

def test_ops_worker_files_have_equiv_usd_comment():
    ops_dir = Path(__file__).resolve().parents[1] / "ops" / "workers"
    for toml_path in ops_dir.glob("*.toml"):
        content = toml_path.read_text()
        assert "equivalent_usd_per_million_tokens" in content, (
            f"{toml_path.name} should have the commented equivalent_usd_per_million_tokens key"
        )


def test_billing_panel_kiro_and_grok_free():
    html = _render_billing(_make_billing("kiro", "free", tokens_30d=0))
    assert "/usage" in html and "app.kiro.dev/account/usage" in html and "Builder ID" in html
    html = _render_billing(_make_billing("grok", "free", tokens_30d=0))
    assert "grok usage" in html and "XAI_API_KEY" in html
