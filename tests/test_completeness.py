"""The last proposal items: Supervisor light/full plan, reviewer-updated vendor memory, cost/latency metering and the
evaluation summary."""
from types import SimpleNamespace

import pytest

from ledgerguard.evaluation import markdown, summarize
from ledgerguard.planner import plan_audit
from ledgerguard.store import dispute_rows
from ledgerguard.usage import Usage, cost


# ------------------------------------------------------------------ planner
class Mem:
    def __init__(self, vendor=True, accounts=("PK45 HBLA 0000 1234 5678 9012",), boom=False):
        self._v, self._a, self._boom = vendor, accounts, boom

    def vendor(self, vid):
        if self._boom:
            raise ConnectionError("db down")
        return {"vendor_id": vid} if self._v else None

    def accounts_on(self, vid, on):
        return [{"account_number": a} for a in self._a]


def _x(total=1200.0, acct="PK45HBLA0000123456789012", inj=False):
    return {"invoice": {"total": {"value": total}, "bank_account": {"value": acct},
                        "invoice_date": {"value": "2026-11-30"}},
            "injection_hits": [{"quote": "ignore previous instructions"}] if inj else []}


def test_routine_invoice_gets_the_light_path():
    p = plan_audit(_x(), "V001", Mem(), high_value=25000)
    assert p["path"] == "light" and "routine" in p["reasons"][0]


@pytest.mark.parametrize("x, mem, why", [
    (_x(total=30000), Mem(), "high-value"),
    (_x(inj=True), Mem(), "instruct the AI"),
    (_x(), Mem(vendor=False), "not in the vendor master"),
    (_x(acct="PK99 XXXX 1111 2222 3333 4444"), Mem(), "not a verified account"),
    (_x(), Mem(boom=True), "could not be read"),
])
def test_unusual_invoices_get_the_full_path(x, mem, why):
    p = plan_audit(x, "V001", mem, high_value=25000)
    assert p["path"] == "full" and any(why in r for r in p["reasons"])


def test_user_can_force_a_path():
    assert plan_audit(_x(total=99999), "V001", Mem(), mode="light")["path"] == "light"
    assert plan_audit(_x(), "V001", Mem(), mode="full")["path"] == "full"


# ------------------------------------------------------------------ vendor memory updated by reviewers
def test_rejected_invoice_upholds_its_real_findings():
    fs = [{"check_name": "unit_price", "severity": "high", "verification": "verified"},
          {"check_name": "unit_price", "severity": "medium", "verification": "verified"},   # same issue once
          {"check_name": "quantity", "severity": "medium", "verification": "rejected"},     # Observer rejected
          {"check_name": "dispute_history", "severity": "info", "verification": "verified"}]  # context only
    assert dispute_rows(fs, "rejected") == [("unit_price", "upheld")]
    assert dispute_rows(fs, "approved") == [("unit_price", "rejected")]
    assert dispute_rows([], "rejected") == []


# ------------------------------------------------------------------ cost / latency
def test_cost_uses_groq_prices():
    assert cost("openai/gpt-oss-120b", 1_000_000, 1_000_000) == pytest.approx(0.75)
    assert cost("openai/gpt-oss-20b", 2_000_000, 0) == pytest.approx(0.15)
    assert cost("some/unknown-model", 1000, 1000) == 0.0
    u = Usage(ms=1500, by_model={"openai/gpt-oss-120b": {"calls": 3, "input_tokens": 10_000, "output_tokens": 2_000}})
    assert (u.calls, u.tokens_in, u.tokens_out) == (3, 10_000, 2_000)
    assert u.cost_usd == pytest.approx(0.0015 + 0.0012)


def test_measure_counts_llm_calls_made_inside_it():
    pytest.importorskip("langchain_core.language_models.fake_chat_models")
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from ledgerguard.usage import measure
    msg = AIMessage(content="ok", usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
                    response_metadata={"model_name": "openai/gpt-oss-120b"})
    llm = GenericFakeChatModel(messages=iter([msg, msg]))
    with measure() as u:
        llm.invoke("a")
        llm.invoke("b")
    if not u.by_model:
        pytest.skip("this langchain-core has no configure hooks")
    assert u.calls == 2 and u.tokens_in == 200 and u.tokens_out == 40 and u.ms >= 0


# ------------------------------------------------------------------ evaluation summary
def _row(sid, must, status, inj=False, found=False, ms=1000, cost_usd=0.001):
    return {"set_id": sid, "must_human": must, "injection": inj, "status": status, "tier": None,
            "final_types": [], "injection_found": found, "ms": ms, "llm_calls": 2, "tokens_in": 500,
            "tokens_out": 100, "cost_usd": cost_usd, "plan": "light"}


def test_summary_counts_false_approvals_workload_and_injection():
    rows = [_row("A", True, "paused"), _row("B", True, "done"),            # B = a false approval
            _row("C", False, "done"), _row("D", False, "paused"),          # D = unnecessary review
            _row("E", True, "paused", inj=True, found=True), _row("F", True, "failed")]
    m = summarize(rows)
    assert m["n"] == 6 and m["failed"] == 1
    assert m["false_approval_rate"]["k"] == 1 and m["false_approval_rate"]["n"] == 3 and m["false_approvals"] == ["B"]
    assert m["human_workload"]["k"] == 3 and m["human_workload"]["n"] == 5
    assert m["unnecessary_reviews"]["k"] == 1
    assert m["injection_detected"]["k"] == 1 and m["injection_auto_approved"]["k"] == 0
    assert m["routing_accuracy"]["k"] == 3
    assert m["cost_per_invoice_usd"]["mean"] == pytest.approx(0.001)


def test_markdown_report_has_every_objective_8_metric():
    rows = [_row("A", True, "paused"), _row("C", False, "done")]
    part = {"exact": 1, "n": 2, "per_type": {"quantity": {"tp": 1, "fp": 0, "fn": 0, "precision": 1.0, "recall": 1.0}}}
    rep = {"source": "gold", "split": "dev", "generated_at": "now",
           "configs": {"full": {"description": "x", "summary": summarize(rows), "reconciler": part, "fraud": part}}}
    md = markdown(rep)
    for metric in ("routing accuracy", "false-approval rate", "human workload", "injection detected", "latency",
                   "cost per invoice", "precision"):
        assert metric in md


# ------------------------------------------------------------------ the graph uses the plan (offline, no LLM)
def test_supervisor_plans_before_the_contract_step():
    pytest.importorskip("langgraph")
    from ledgerguard.graph import audit_set, checkpointer
    with checkpointer("memory") as saver:
        out = audit_set("SET-0002", saver=saver, source="gold", save=False, memory="json")
    assert out["plan"]["path"] in ("light", "full") and out["plan"]["reasons"]
    assert out["usage"]["llm_calls"] == 0 and out["usage"]["ms"] >= 0    # gold inputs: no LLM, no cost
    assert SimpleNamespace(**out).status in ("paused", "done")


# ------------------------------------------------------------------ hosted secrets that arrive after startup
def test_secret_arriving_after_import_is_picked_up(monkeypatch):
    """Streamlit Cloud: the app started before SUPABASE_DB_URL was available -> require() finds it later."""
    from ledgerguard import config
    monkeypatch.setattr(config, "settings", config.Settings(), raising=True)
    object.__setattr__(config.settings, "db_url", "")                 # what the app saw at startup
    monkeypatch.setenv("SUPABASE_DB_URL", "postgresql://u:p@host:5432/postgres")
    config.require("db_url")                                          # no RuntimeError any more
    assert config.settings.db_url == "postgresql://u:p@host:5432/postgres"


def test_truly_missing_secret_names_the_variable(monkeypatch):
    from ledgerguard import config
    monkeypatch.setattr(config, "settings", config.Settings(), raising=True)
    object.__setattr__(config.settings, "db_url", "")
    monkeypatch.delenv("SUPABASE_DB_URL", raising=False)
    with pytest.raises(RuntimeError, match="SUPABASE_DB_URL"):
        config.require("db_url")
