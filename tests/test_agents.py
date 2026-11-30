"""Agent management layer: settings, per-agent model override, circuit breaker, redaction. Offline (file store)."""
from __future__ import annotations

import pytest

import ledgerguard.registry as reg_mod
from ledgerguard import llm
from ledgerguard.observability import redact
from ledgerguard.registry import AgentDisabled, AgentRegistry, AgentSpec, CircuitOpen, Skill


@pytest.fixture(autouse=True)
def file_store(monkeypatch, tmp_path):
    monkeypatch.setattr(reg_mod, "CONFIG_FILE", tmp_path / "agent_config.json")
    monkeypatch.setattr(AgentRegistry, "_store", lambda self: "file")


def spec(name, handler, uses_llm=False, required=True):
    return AgentSpec(name, name.title(), "test agent", "llm" if uses_llm else "code", "1.0.0", handler,
                     [Skill("s", "s", "s")], uses_llm=uses_llm, required=required)


def test_enable_disable_is_persisted_and_refused():
    reg = AgentRegistry([spec("a", lambda p: {"ok": 1})])
    reg.set_enabled("a", False, by="tester")
    assert not reg.is_enabled("a") and reg.settings_for("a")["updated_by"] == "tester"
    with pytest.raises(AgentDisabled):
        reg.invoke("a", {})
    reg.set_enabled("a", True)
    assert reg.invoke("a", {}) == {"ok": 1}


def test_model_override_applies_only_inside_the_agent_call():
    seen = {}
    reg = AgentRegistry([spec("x", lambda p: seen.setdefault("m", llm.model_name()) and {}, uses_llm=True)])
    reg.set_model("x", "qwen/qwen3.6-27b")
    reg.invoke("x", {})
    assert seen["m"] == "qwen/qwen3.6-27b" and llm.model_name() != "qwen/qwen3.6-27b"
    assert reg.effective_model("x") == "qwen/qwen3.6-27b"
    reg.set_model("x", None)
    assert reg.model_for("x") is None
    with pytest.raises(ValueError):
        AgentRegistry([spec("c", lambda p: {})]).set_model("c", "m")      # code agents have no model


def test_circuit_breaker_opens_half_opens_and_resets():
    def boom(p):
        raise ValueError("upstream 500")
    reg = AgentRegistry([spec("f", boom, required=False)])
    for _ in range(3):
        with pytest.raises(ValueError):
            reg.invoke("f", {})
    assert reg.breaker_state("f") == "open" and not reg.is_available("f")
    with pytest.raises(CircuitOpen, match="3 times in a row"):
        reg.invoke("f", {})
    reg.metrics["f"]["opened_at"] -= reg_mod.BREAKER_COOLDOWN_S + 1
    assert reg.breaker_state("f") == "half-open" and reg.is_available("f")
    with pytest.raises(ValueError):                       # failed trial call -> open again
        reg.invoke("f", {})
    assert reg.breaker_state("f") == "open"
    reg.reset_breaker("f")
    assert reg.breaker_state("f") == "closed"


def test_breaker_threshold_setting_and_success_resets_count():
    calls = {"n": 0}

    def flaky(p):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("once")
        return {"ok": True}
    reg = AgentRegistry([spec("g", flaky)])
    reg.set_breaker_threshold("g", 1)
    with pytest.raises(ValueError):
        reg.invoke("g", {})
    assert reg.breaker_state("g") == "open"
    reg.reset_breaker("g")
    assert reg.invoke("g", {}) == {"ok": True} and reg.metrics["g"]["consecutive_failures"] == 0


def test_account_numbers_are_redacted_but_other_ids_are_not():
    out = redact({"t": "Remit to: Indus Commerce Bank, Account PK45 INDB 0000 1234 5678 9012",
                  "l": ["PK68 HDNJ 8513000042575663", "INV-CPS-00202 PO-2026-0202 1,969.58"]})
    assert out["t"].endswith("PK45 **** 9012") and out["l"][0] == "PK68 **** 5663"
    assert out["l"][1] == "INV-CPS-00202 PO-2026-0202 1,969.58"
