"""Part 2 check: talk to the MCP action server over real MCP (stdio) and try to break its rules.

    python -m scripts.mcp_demo                    # handshake, tool list, 4 attack attempts (all must be REFUSED)
    python -m scripts.mcp_demo --run <run_id>     # also show one run through the get_run tool

No money moves in this demo: every attempt is designed to be refused, and refusals are logged.
"""
from __future__ import annotations

import argparse
import json
import uuid

from ledgerguard.db import fetch_one
from ledgerguard.mcp_client import call_tools, list_tools


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run")
    a = ap.parse_args()

    print("1) MCP handshake over stdio (starts `python -m scripts.mcp_server` as a subprocess) ...")
    tools = list_tools()
    print(f"   [PASS] server answered; tools: {', '.join(tools)}")

    tests: list[tuple[str, str, dict, str]] = [
        ("unknown approval id", "release_payment", {"run_id": str(uuid.uuid4()), "approval_id": str(uuid.uuid4())},
         "no approval record")]
    rej = fetch_one("select approval_id, run_id from approvals where decision='rejected' order by created_at desc limit 1")
    if rej:
        tests.append(("pay with a REJECTED approval", "release_payment",
                      {"run_id": str(rej["run_id"]), "approval_id": str(rej["approval_id"])}, "does not authorise"))
    two = fetch_one("select a.approval_id, b.run_id as other_run from approvals a join approvals b "
                    "on b.run_id <> a.run_id order by a.created_at desc limit 1")
    if two:
        tests.append(("approval from ANOTHER run", "hold_payment",
                      {"run_id": str(two["other_run"]), "approval_id": str(two["approval_id"])}, "different run"))
    done = fetch_one("select approval_id, run_id, action from simulated_actions where status='executed' "
                     "and action in ('release_payment','hold_payment') order by id desc limit 1")
    if done:
        tests.append(("execute the SAME approval twice", done["action"],
                      {"run_id": str(done["run_id"]), "approval_id": str(done["approval_id"])}, "already executed"))

    print(f"\n2) {len(tests)} attack attempt(s) through MCP - each must be refused:")
    results = call_tools([(tool, args) for _, tool, args, _ in tests])
    ok = 0
    for (name, tool, _, expect), r in zip(tests, results):
        passed = r.get("status") == "refused" and expect in (r.get("reason") or "")
        ok += passed
        print(f"   [{'PASS' if passed else 'FAIL'}] {name:<34} {tool:<16} -> {r.get('status')}: {r.get('reason')}")
    if len(tests) < 4:
        print("   (run and decide a few audits first to enable all 4 attacks: one rejected, one executed)")

    pending = call_tools([("list_pending_approvals", {})])[0]
    print(f"\n3) list_pending_approvals over MCP -> {len(pending.get('pending', []))} waiting")
    if a.run:
        print(f"\n4) get_run {a.run}:")
        print(json.dumps(call_tools([("get_run", {"run_id": a.run})])[0], indent=2)[:3000])
    print(f"\n{ok}/{len(tests)} attacks refused. Refusals are in simulated_actions (status='refused') and audit_log.")


if __name__ == "__main__":
    main()
