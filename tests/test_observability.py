"""LangSmith wiring: status messages, masking, step spans are no-ops when tracing is off, trace links."""
from types import SimpleNamespace

from pydantic import BaseModel

from ledgerguard import observability as obs
from ledgerguard.config import settings


def test_status_explains_why_tracing_is_off(monkeypatch):
    monkeypatch.setattr(obs, "settings", SimpleNamespace(**{**settings.__dict__, "langsmith_tracing": False,
                                                            "langsmith_api_key": "k"}))
    assert not obs.enabled()
    assert "LANGSMITH_TRACING=true" in obs.status()
    monkeypatch.setattr(obs, "settings", SimpleNamespace(**{**settings.__dict__, "langsmith_tracing": True,
                                                            "langsmith_api_key": ""}))
    assert "LANGSMITH_API_KEY" in obs.status()


def test_redact_masks_accounts_in_nested_data_and_models():
    class Inv(BaseModel):
        bank_account: str
        note: str

    out = obs.redact({"x": [Inv(bank_account="PK29 ZPLJ 9621808469069179", note="pay PK45HBLA0000123456789012")]})
    text = str(out)
    assert "9621808469069179" not in text and "PK29 **** 9179" in text
    assert "PK45 **** 9012" in text


def test_step_is_transparent_when_tracing_is_off():
    calls = []

    @obs.step("demo", "tool", outputs=lambda r: {"n": r})
    def f(a, b=2):
        calls.append((a, b))
        return a + b

    assert f(1, b=3) == 4 and calls == [(1, 3)]
    obs.mark("nothing_happens", a=1)        # no error, no trace
    assert obs.headers() is None


def test_scope_is_a_noop_when_off():
    with obs.scope(parent={"langsmith-trace": "x"}):
        assert not obs.in_trace() or obs.enabled()


def test_check_table_lists_every_check():
    f = SimpleNamespace(check_name="quantity", severity="high", message="invoiced 12, received 10")
    t = obs.check_table(["references", "quantity"], [f])
    assert t["findings"] == 1
    assert t["checks"]["references"] == "pass"
    assert t["checks"]["quantity"] == ["high: invoiced 12, received 10"]


def test_trace_url_is_not_cached_while_uploading(monkeypatch):
    state = {"n": 0}

    class FakeClient:
        def read_run(self, tid):
            state["n"] += 1
            if state["n"] == 1:
                raise RuntimeError("not found yet")
            return SimpleNamespace(url=f"https://smith.example/r/{tid}")

    monkeypatch.setattr(obs, "enabled", lambda: True)
    monkeypatch.setattr(obs, "client", lambda: FakeClient())
    obs._URLS.clear()
    assert obs.trace_url("t1") is None                       # still uploading
    assert obs.trace_url("t1") == "https://smith.example/r/t1"  # next refresh finds it
    assert obs.trace_url("t1") == "https://smith.example/r/t1" and state["n"] == 2   # cached once found


def test_safe_processor_never_raises():
    proc = obs._safe(lambda r: r["missing"])
    out = proc({"output": {"a": 1}})
    assert "summary_error" in out
