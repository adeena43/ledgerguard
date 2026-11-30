"""LangGraph Supervisor + agent management layer + A2A (offline: gold inputs, in-memory checkpoints, no DB)."""
import pytest
from starlette.testclient import TestClient

import ledgerguard.registry as reg_mod
from ledgerguard.a2a.client import A2AClient, A2AError
from ledgerguard.a2a.server import create_app
from ledgerguard.config import settings
from ledgerguard.graph import audit_set, checkpointer, resume_audit
from ledgerguard.registry import AgentDisabled, registry

pytestmark = pytest.mark.skipif(not (settings.data_dir / "manifest.json").exists(), reason="needs data/")
OPTS = dict(source="gold", save=False, memory="json", audit_rate=0.0)
DEFAULTS = dict(source="gold", save=False, memory="json", audit_rate=0.0)


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch, tmp_path):
    """Enable/disable switches go to a temp file; local transport unless a test asks for A2A."""
    monkeypatch.setattr(reg_mod, "CONFIG_FILE", tmp_path / "agent_config.json")
    monkeypatch.setattr(registry, "a2a_client", None)
    yield


@pytest.fixture
def saver():
    with checkpointer("memory") as s:
        yield s


# ---------------------------------------------------------------- supervisor graph
def test_clean_set_is_cleared_without_a_human(saver):
    out = audit_set("SET-0001", saver=saver, **OPTS)
    assert out["status"] == "done" and out["decision"] == "cleared"
    assert out["steps"] == ["extract", "contract", "reconcile", "fraud", "observe", "assess_risk", "act", "finalize"]
    assert out["actions"][0]["status"] == "skipped"          # offline (save=False): no MCP actions
    assert out["approval"]["role"] == "system_auto"


def test_escalated_set_pauses_and_needs_a_senior(saver):
    out = audit_set("ATK-0001", saver=saver, **OPTS)
    assert out["status"] == "paused"
    req = out["approval_request"]
    assert req["tier"] == "escalate" and req["required_role"] == "senior"
    assert {f["check"] for f in req["findings"]} == {"unit_price", "prompt_injection"}

    out = resume_audit(out["thread_id"], {"decision": "approved", "approver": "A", "role": "reviewer"}, saver=saver)
    assert out["status"] == "paused" and "needs senior" in out["approval_request"]["previous_answer_refused"]

    out = resume_audit(out["thread_id"], {"decision": "maybe", "approver": "B", "role": "senior"}, saver=saver)
    assert out["status"] == "paused" and "decision must be" in out["approval_request"]["previous_answer_refused"]

    out = resume_audit(out["thread_id"], {"decision": "rejected", "approver": "B", "role": "senior",
                                          "reason": "injection"}, saver=saver)
    assert out["status"] == "done" and out["decision"] == "rejected"
    assert out["approval"]["action"] == "hold_payment" and out["approval"]["role"] == "senior"
    with pytest.raises(ValueError, match="not waiting"):
        resume_audit(out["thread_id"], {"decision": "approved"}, saver=saver)


def test_review_tier_accepts_reviewer_or_senior(saver):
    out = audit_set("SET-0005", saver=saver, **OPTS)          # volume discount only -> review
    assert out["approval_request"]["required_role"] == "reviewer"
    out = resume_audit(out["thread_id"], {"decision": "approved", "approver": "R", "role": "reviewer"}, saver=saver)
    assert out["decision"] == "approved" and out["approval"]["action"] == "release_payment"


def test_disabled_optional_agent_is_skipped_and_forces_review(saver):
    registry.set_enabled("fraud_agent", False)
    out = audit_set("SET-0001", saver=saver, **OPTS)          # clean set would be auto-cleared
    assert "fraud_agent" in out["skipped"] and "fraud" not in out["steps"]
    assert out["status"] == "paused" and "agent(s) disabled: fraud_agent" in out["risk"]["overrides"]


def test_observer_ablation_switch_does_not_force_review(saver):
    out = audit_set("SET-0001", saver=saver, **{**OPTS, "observer": False})
    assert "observe" not in out["steps"] and out["decision"] == "cleared"


def test_disabled_required_agent_fails_the_run_cleanly(saver):
    registry.set_enabled("reconciler", False)
    out = audit_set("SET-0002", saver=saver, **OPTS)
    assert out["status"] == "failed" and "reconcile: AgentDisabled" in out["error"]


def test_supervisor_disabled_refuses_to_start(saver):
    registry.set_enabled("supervisor", False)
    with pytest.raises(AgentDisabled):
        audit_set("SET-0001", saver=saver, **OPTS)


# ---------------------------------------------------------------- agent management layer
def test_registry_metrics_and_catalogue():
    before = registry.metrics["risk_engine"]["calls"]
    r = registry.invoke("risk_engine", {"findings": [], "set_id": "S", "invoice_total": 10, "audit_rate": 0.0})
    assert r["assessment"]["tier"] == "auto"
    assert registry.metrics["risk_engine"]["calls"] == before + 1
    assert sum(s.is_agent for s in registry.list()) == 6
    assert registry.health("reconciler") == {"dependencies": "none"} or "groq" in registry.health("reconciler")
    with pytest.raises(KeyError):
        registry.get("nope")


# ---------------------------------------------------------------- A2A
@pytest.fixture
def a2a(saver):
    app = create_app(base_url="http://testserver", checkpoint="memory", token="", defaults=DEFAULTS)
    return A2AClient("http://testserver", token="", http=TestClient(app))


def test_agent_cards_and_directory(a2a):
    card = a2a.card()
    assert card["name"] == "LedgerGuard Supervisor" and card["protocolVersion"] and card["skills"]
    assert card["capabilities"]["streaming"] is False
    names = [e["card"]["metadata"]["registry_name"] for e in a2a.directory()]
    assert names == ["supervisor", "extractor", "contract_agent", "reconciler", "fraud_agent", "observer", "risk_engine",
                     "action_server"]
    assert a2a.card("observer")["url"].endswith("/agents/observer")


def test_specialists_talk_over_a2a(a2a):
    x = a2a.call("extractor", {"set_id": "SET-0002", "source": "gold"})
    t = a2a.call("contract_agent", {"vendor_id": "V001", "source": "gold"})
    r = a2a.call("reconciler", {"extraction": x["extraction"], "terms": t["terms"]})
    assert [f["check_name"] for f in r["report"]["findings"]] == ["quantity"]


def test_supervisor_input_required_flow_over_a2a(a2a):
    task = a2a.send("supervisor", {"set_id": "ATK-0001"})
    assert task["status"]["state"] == "input-required" and task["kind"] == "task"
    req = task["status"]["message"]["parts"][1]["data"]
    assert req["required_role"] == "senior"
    task = a2a.send("supervisor", {"decision": "approved", "approver": "A", "role": "reviewer"}, task_id=task["id"])
    assert task["status"]["state"] == "input-required"
    task = a2a.send("supervisor", {"decision": "rejected", "approver": "B", "role": "senior"}, task_id=task["id"])
    assert task["status"]["state"] == "completed"
    assert task["artifacts"][0]["parts"][0]["data"]["decision"] == "rejected"
    assert a2a.get_task("supervisor", task["id"])["status"]["state"] == "completed"
    with pytest.raises(A2AError, match="-32002"):
        a2a.cancel("supervisor", task["id"])


def test_a2a_errors_and_disabled_agent(a2a):
    with pytest.raises(A2AError, match="-32004"):
        a2a.rpc("reconciler", "message/stream", {})
    with pytest.raises(A2AError, match="-32601"):
        a2a.rpc("reconciler", "tasks/delete", {})
    with pytest.raises(A2AError, match="-32001"):
        a2a.get_task("reconciler", "no-such-task")
    registry.set_enabled("fraud_agent", False)
    task = a2a.send("fraud_agent", {"extraction": {}})
    assert task["status"]["state"] == "rejected"


def test_bearer_token_is_enforced():
    app = create_app(base_url="http://testserver", checkpoint="memory", token="s3cret", defaults=DEFAULTS)
    http = TestClient(app)
    with pytest.raises(A2AError, match="unauthorized"):
        A2AClient("http://testserver", token="", http=http).send("risk_engine", {"findings": [], "set_id": "S"})
    ok = A2AClient("http://testserver", token="s3cret", http=http)
    assert ok.send("risk_engine", {"findings": [], "set_id": "S", "audit_rate": 0.0})["status"]["state"] == "completed"
    assert ok.card("risk_engine")["security"] == [{"bearer": []}]


def test_supervisor_calls_every_specialist_over_a2a(saver, monkeypatch):
    app = create_app(base_url="http://testserver", checkpoint="memory", token="", defaults=DEFAULTS)
    monkeypatch.setattr(registry, "a2a_client", A2AClient("http://testserver", token="", http=TestClient(app)))
    before = {k: v["calls"] for k, v in registry.metrics.items()}
    out = audit_set("SET-0002", saver=saver, **{**OPTS, "transport": "a2a"})
    assert out["status"] == "paused" and out["risk"]["tier"] == "escalate"
    called = {k for k, v in registry.metrics.items() if v["calls"] > before[k]}
    # each specialist was invoked twice: once by the supervisor (a2a transport), once by the A2A server (local)
    assert {"extractor", "contract_agent", "reconciler", "fraud_agent", "observer", "risk_engine"} <= called
    assert all(registry.metrics[k]["calls"] - before[k] == 2 for k in called)
