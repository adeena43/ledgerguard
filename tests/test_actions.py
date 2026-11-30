"""MCP action server: approval rules, masking, result parsing, tool catalogue. Offline (no DB, no network)."""
from __future__ import annotations

import asyncio
import types

import pytest

from ledgerguard.actions import check_approval, mask
from ledgerguard.mcp_client import _parse

RUN = "11111111-1111-1111-1111-111111111111"


def approval(**kw) -> dict:
    base = dict(run_id=RUN, run_status="paused", tier="escalate", role="senior", action="release_payment",
                decision="approved", amount=100.0, vendor_id="V001")
    return {**base, **kw}


def test_valid_approvals_pass():
    assert check_approval(approval(), RUN, "release_payment") is None
    assert check_approval(approval(action="hold_payment", decision="rejected"), RUN, "hold_payment") is None
    assert check_approval(approval(tier="auto", role="system_auto"), RUN, "release_payment") is None
    assert check_approval(approval(tier="review", role="reviewer"), RUN, "release_payment") is None
    assert check_approval(approval(action="hold_payment", decision="rejected"), RUN, "notify_vendor") is None


@pytest.mark.parametrize("row,action,reason", [
    (None, "release_payment", "no approval record"),
    (approval(run_id="22222222-2222-2222-2222-222222222222"), "release_payment", "different run"),
    (approval(run_status="failed"), "release_payment", "run failed"),
    (approval(tier=None), "release_payment", "no risk tier"),
    (approval(role="reviewer"), "release_payment", "needs senior"),                    # escalate needs senior
    (approval(tier="review", role="system_auto"), "release_payment", "needs reviewer"),
    (approval(action="hold_payment", decision="rejected"), "release_payment", "does not authorise"),
    (approval(), "hold_payment", "does not authorise"),                                # approved != hold
    (approval(amount=None), "release_payment", "no approved amount"),
    (approval(vendor_id=None), "release_payment", "no vendor"),
])
def test_unauthorised_actions_are_refused(row, action, reason):
    assert reason in check_approval(row, RUN, action)


def test_account_numbers_are_masked():
    assert mask("PK29 ZRTQ 5555 6666 7777 8888") == "****8888"
    assert mask(None) == "****" and mask("12") == "****"


def test_client_parses_tool_results():
    ok = types.SimpleNamespace(content=[types.SimpleNamespace(text='{"status": "executed", "action": "x"}')])
    assert _parse("x", ok)["status"] == "executed"
    bad = types.SimpleNamespace(content=[types.SimpleNamespace(text="Error executing tool x")])
    assert _parse("x", bad) == {"status": "error", "action": "x", "reason": "Error executing tool x"}


def test_server_exposes_the_six_tools():
    from ledgerguard.mcp_server import server
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"release_payment", "hold_payment", "notify_vendor", "list_pending_approvals", "get_run",
                     "vendor_profile"}
