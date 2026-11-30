"""User feedback for slow work and errors: the app must never look frozen, and every error says what happened and
what to do next (technical details folded away).

* explain(e)        -> (title, what to do) for the errors this app really meets: database unreachable / not
                       migrated, Groq limits / keys / timeouts, Jina, Unstructured, disabled agents, open breakers,
                       missing contract index, MCP, missing files ...
* show_error(e, doing)  the error box (+ technical details expander, + a line in data/logs/ledgerguard.jsonl)
* busy(label)       spinner with elapsed time for anything slower than a blink
* AuditJob          runs the LangGraph audit in a background thread; the page polls it twice a second and shows the
                    current agent, elapsed time, what that step usually takes, live messages (Groq waits, retries)
                    and every finished step. Clicking around or leaving the page does not stop the audit.
"""
from __future__ import annotations

import contextlib
import threading
import time
import traceback
from typing import Any, Callable, Iterator

import streamlit as st

# ------------------------------------------------------------------ error explanations
_RULES: list[tuple[tuple[str, ...], str, str]] = [
    (("missing settings",),
     "A required key is not set",
     "The message below names the missing key. Locally: add it to `.env`. Deployed app: add it to the app's "
     "Secrets (Streamlit Cloud: My apps → ⋮ → Settings → Secrets), save, then **Reboot app**."),
    (("getaddrinfo", "could not translate host name", "network is unreachable", "name or service not known",
      "nodename nor servname"),
     "Can't reach the database (Supabase) - no internet or DNS problem",
     "Check your internet connection. If other sites work, set your DNS to 1.1.1.1 or 8.8.8.8 and try again. "
     "Also check that the Supabase project is not paused (supabase.com dashboard)."),
    (("connection refused", "connection timed out", "timeout expired", "server closed the connection",
      "connection to server", "ssl syscall error", "terminating connection", "consuming input failed"),
     "The database connection dropped or timed out",
     "Usually a short network hiccup: wait a few seconds and press **R** (rerun) or click again. If it keeps "
     "happening, check your internet and that the Supabase project is running."),
    (("password authentication failed", "tenant or user not found"),
     "The database rejected the login",
     "Check the password and project reference in `SUPABASE_DB_URL` in `.env` (Session pooler string, port 5432)."),
    (("undefinedtable", "undefinedcolumn", 'relation "'),
     "The database is missing a table or column",
     "Run `python -m scripts.migrate` in the project folder, then reload the page."),
    (("daily limit", "tokens per day", "requests per day", "(tpd)", "(rpd)"),
     "Groq's daily limit is used up",
     "Wait until the limit resets (see console.groq.com/settings/limits), or set `GROQ_FALLBACK_MODEL` in `.env`. "
     "Cached sets and vendors still work without new LLM calls."),
    (("groq rate limit", "rate_limit", "rate limit", "429", "too many requests"),
     "Groq is rate-limiting the requests",
     "The app already waited and retried. Wait a minute and run again, or turn off *LLM support judge* and "
     "*LLM explanations* to use fewer calls."),
    (("invalid_api_key", "invalid api key", "401", "unauthorized", "authentication"),
     "An API key was rejected",
     "Check the keys in `.env` (GROQ_API_KEY, JINA_API_KEY, UNSTRUCTURED_API_KEY, LANGSMITH_API_KEY), then restart "
     "the app (keys are read at start)."),
    (("timed out", "timeout", "read operation timed out"),
     "An external service didn't answer in time",
     "Groq / Jina may be slow right now. Try again in a minute; nothing was saved half-way."),
    (("jina",),
     "The embedding service (Jina) failed",
     "Check `JINA_API_KEY` and your Jina token balance (jina.ai/api-dashboard), then try again."),
    (("unstructured",),
     "The contract chunking service (Unstructured) failed",
     "Check `UNSTRUCTURED_API_KEY`. The contract can also be indexed with the built-in PDF parser."),
    (("no contract chunks",),
     "This vendor's contract is not indexed",
     "Upload the contract on **Vendors & contracts → Contracts & amendments** (or run "
     "`python -m scripts.index_contracts --missing`)."),
    (("mcp",),
     "The MCP action server failed",
     "Check that the `mcp` package is installed (`pip install mcp`) and look at data/logs/ledgerguard.jsonl. "
     "The decision itself is recorded; actions can be re-run."),
]


def explain(e: BaseException) -> tuple[str, str]:
    name = type(e).__name__
    msg = f"{name}: {e}".lower()
    try:
        from ledgerguard.registry import AgentDisabled, CircuitOpen
        if isinstance(e, CircuitOpen):
            return ("An agent is paused after repeated failures (circuit breaker)",
                    f"{e}. Fix the cause shown in its last error on the **Agents** page, then press *Reset breaker*.")
        if isinstance(e, AgentDisabled):
            return "A required agent is switched off", f"{e}. Enable it on the **Agents** page."
    except Exception:  # noqa: BLE001
        pass
    if isinstance(e, FileNotFoundError):
        return "A file is missing on this computer", f"{e}. Upload the documents again on **Ingest documents**."
    for needles, title, fix in _RULES:
        if any(n in msg for n in needles):
            return title, fix
    if isinstance(e, ValueError):
        return "Please check the input", str(e)
    return f"Something went wrong ({name})", "Try again. If it repeats, the technical details below show the cause."


def show_error(e: BaseException, doing: str = "") -> None:
    title, fix = explain(e)
    st.error(f"**{title}**" + (f" while {doing}." if doing else ".") + f"\n\n{fix}", icon=":material/error:")
    with st.expander("Technical details"):
        st.code("".join(traceback.format_exception(type(e), e, e.__traceback__))[-4000:], language=None)
    try:
        from ledgerguard.logs import log
        log("ui_error", doing=doing, error=f"{type(e).__name__}: {str(e)[:300]}", title=title)
    except Exception:  # noqa: BLE001
        pass


@contextlib.contextmanager
def busy(label: str) -> Iterator[None]:
    """Spinner with a running timer (older Streamlit: plain spinner)."""
    try:
        ctx = st.spinner(label, show_time=True)
    except TypeError:
        ctx = st.spinner(label)
    with ctx:
        yield


def guarded(fn: Callable[[], Any], doing: str = "loading data", label: str | None = None, stop: bool = True) -> Any:
    """Run fn with a spinner; on failure show an explained error and stop the page (or return None)."""
    try:
        with busy(label or f"{doing[0].upper()}{doing[1:]} …"):
            return fn()
    except Exception as e:  # noqa: BLE001
        show_error(e, doing)
        if stop:
            st.stop()
        return None


# ------------------------------------------------------------------ the audit in a background thread
STEP_HINT = {
    "supervisor": ("Supervisor", "planning the next step", 5),
    "extract": ("Extractor agent", "reading the PO, goods receipt and invoice with the LLM (20-90 s, seconds if "
                                   "this set was read before)", 90),
    "contract": ("Contract agent", "reading the vendor's contract and amendments with its tools (30-120 s, seconds "
                                   "if cached)", 120),
    "reconcile": ("Reconciler agent", "comparing PO, receipt, invoice and contract line by line (seconds)", 20),
    "fraud": ("Fraud agent", "checking vendor identity, bank-account history, duplicates and injection (seconds)", 20),
    "observe": ("Observer agent", "verifying every finding against the documents (seconds; longer with the LLM "
                                  "judge)", 60),
    "assess_risk": ("Risk engine", "scoring the risk and choosing the tier", 10),
    "request_approval": ("Approval request", "preparing the case for a human reviewer", 10),
    "act": ("MCP action server", "executing the decision (payment / hold / e-mail draft) over MCP (5-20 s)", 30),
    "finalize": ("Finalize", "saving the result", 10),
    "fail": ("Failure handler", "recording what went wrong", 10),
}
EXPECTED_STEPS = 8


class AuditJob:
    """One audit running in a background thread. Only plain data is shared with the page (no st.* in the thread)."""

    def __init__(self, set_id: str, opts: dict):
        self.set_id, self.opts = set_id, opts
        self.started = time.time()
        self.current = "supervisor"
        self.step_started = self.started
        self.steps: list[dict] = []
        self.notes: list[tuple[float, str]] = []
        self.result: dict | None = None
        self.error: BaseException | None = None
        self.thread = threading.Thread(target=self._run, name=f"audit-{set_id}", daemon=True)

    # -- thread side
    def _on_step(self, node: str, upd: dict, secs: float) -> None:
        now = time.time()
        if node == "supervisor":
            if upd.get("plan"):
                p = upd["plan"]
                self._note(f"Supervisor planned a {p.get('path', '?').upper()} audit: {'; '.join(p.get('reasons', []))}")
            nxt = upd.get("next")
            if nxt and nxt != "supervisor_again":
                self.current, self.step_started = nxt, now
            return
        self.steps.append({"node": node, "secs": secs, "upd": upd, "error": bool(upd.get("error"))})
        self.current, self.step_started = "supervisor", now

    def _note(self, msg: str) -> None:
        self.notes.append((time.time(), msg))

    def _run(self) -> None:
        from ledgerguard import app_service as svc
        from ledgerguard.progress import listening
        try:
            with listening(self._note):
                self.result = svc.run_audit(self.set_id, self.opts, self._on_step)
        except BaseException as e:  # noqa: BLE001
            self.error = e

    def start(self) -> "AuditJob":
        self.thread.start()
        return self

    @property
    def running(self) -> bool:
        return self.thread.is_alive()

    # -- page side
    def render(self, step_summary: Callable[[str, dict], str]) -> None:
        now = time.time()
        total, in_step = now - self.started, now - self.step_started
        label, hint, usual = STEP_HINT.get(self.current, (self.current, "working", 60))
        with st.container(border=True):
            st.markdown(f"**Auditing {self.set_id}** · running for **{int(total)} s**")
            st.progress(min(len(self.steps) / EXPECTED_STEPS, 0.95),
                        text=f"{label}: {hint} · {int(in_step)} s")
            plan = next((m for _, m in self.notes if m.startswith("Supervisor planned")), None)
            if plan:
                st.caption(f"🧭 {plan}")
            recent = [m for t, m in self.notes if t >= self.step_started - 1 and m != plan][-3:]
            for m in recent:
                st.caption(f"↳ {m}")
            if in_step > usual * 1.5:
                st.info("This step is taking longer than usual. That is normally Groq rate-limiting: the app waits "
                        "and retries by itself, nothing is frozen. You can leave this page - the audit keeps running "
                        "and will appear under **Runs & audit log**.", icon=":material/hourglass_top:")
            for s in self.steps:
                icon = ":red[✖]" if s["error"] else ":green[✔]"
                st.markdown(f"{icon} **{STEP_HINT.get(s['node'], (s['node'],))[0]}** · {s['secs']:.1f} s · "
                            f"{step_summary(s['node'], s['upd'])}")

    def render_done(self, step_summary: Callable[[str, dict], str]) -> None:
        with st.expander(f"Steps of this audit ({len(self.steps)}, {int(time.time() - self.started)} s)"):
            for s in self.steps:
                icon = ":red[✖]" if s["error"] else ":green[✔]"
                st.markdown(f"{icon} **{STEP_HINT.get(s['node'], (s['node'],))[0]}** · {s['secs']:.1f} s · "
                            f"{step_summary(s['node'], s['upd'])}")
