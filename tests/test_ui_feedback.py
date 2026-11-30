"""UI feedback: error explanations and the background audit job (no browser needed)."""
import time

import pytest

pytest.importorskip("streamlit")

from ui import feedback  # noqa: E402


@pytest.mark.parametrize("err, expect", [
    (Exception('could not translate host name "db.x.supabase.co"'), "Can't reach the database"),
    (Exception("connection to server at 1.2.3.4 failed: Connection refused"), "connection dropped"),
    (Exception('relation "agent_registry" does not exist'), "missing a table"),
    (RuntimeError("Groq rate limit: gave up after repeated waits."), "rate-limiting"),
    (Exception("Rate limit reached for model on tokens per day (TPD)"), "daily limit"),
    (Exception("Error code: 401 - invalid_api_key"), "API key"),
    (RuntimeError("No contract chunks in Supabase for vendor V007."), "not indexed"),
    (FileNotFoundError("data/docs/UPL-0009/invoice.pdf"), "file is missing"),
    (ValueError("vendor id must look like V001"), "check the input"),
    (KeyError("x"), "Something went wrong"),
])
def test_explain(err, expect):
    title, fix = feedback.explain(err)
    assert expect.lower() in title.lower() and fix


def test_explain_agent_states():
    from ledgerguard.registry import AgentDisabled, CircuitOpen
    assert "switched off" in feedback.explain(AgentDisabled("agent extractor is disabled"))[0]
    assert "circuit breaker" in feedback.explain(CircuitOpen("agent extractor failed 3 times"))[0]


def test_audit_job_runs_in_background_and_collects_progress(monkeypatch):
    from ledgerguard import app_service
    from ledgerguard.progress import say

    def fake_run(set_id, opts, on_step):
        on_step("supervisor", {"next": "extract"}, 0.1)
        say("  [extractor] reading invoice (3/3) with the LLM")
        time.sleep(0.3)
        on_step("extract", {"extraction": {}}, 0.3)
        return {"set_id": set_id, "status": "done"}

    monkeypatch.setattr(app_service, "run_audit", fake_run)
    job = feedback.AuditJob("UPL-0001", {}).start()
    assert job.running                     # the page is free while the audit runs
    job.thread.join(5)
    assert not job.running and job.error is None
    assert job.result["status"] == "done"
    assert [s["node"] for s in job.steps] == ["extract"]
    assert any("reading invoice" in m for _, m in job.notes)


def test_audit_job_keeps_the_error(monkeypatch):
    from ledgerguard import app_service

    def boom(*a):
        raise RuntimeError("Groq rate limit: gave up")

    monkeypatch.setattr(app_service, "run_audit", boom)
    job = feedback.AuditJob("UPL-0001", {}).start()
    job.thread.join(5)
    assert isinstance(job.error, RuntimeError)
