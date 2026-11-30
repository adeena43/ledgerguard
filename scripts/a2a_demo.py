"""A2A client demo: discover the agents, call a specialist, run an audit and answer the approval over A2A.

Start the server first (another terminal):   python -m scripts.a2a_server [--offline]
    python -m scripts.a2a_demo --set ATK-0001 --decision rejected --role senior --approver "Muneeb"
    python -m scripts.a2a_demo --offline        # when the server runs with --offline (no Groq / DB)
"""
from __future__ import annotations

import argparse
import json

from ledgerguard.a2a.client import A2AClient


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=None)
    ap.add_argument("--set", default="ATK-0001")
    ap.add_argument("--decision", default="rejected", choices=["approved", "rejected"])
    ap.add_argument("--role", default="senior", choices=["reviewer", "senior"])
    ap.add_argument("--approver", default="a2a-demo-user")
    ap.add_argument("--offline", action="store_true", help="gold inputs + vendors.json memory (no Groq / DB)")
    a = ap.parse_args()
    extra = {"source": "gold"} if a.offline else {}
    c = A2AClient(a.url)

    print("1. Discovery (Agent Cards)")
    root = c.card()
    print(f"   root agent: {root['name']} v{root['version']} (protocol {root['protocolVersion']}) at {root['url']}")
    for entry in c.directory():
        card = entry["card"]
        print(f"   - {card['metadata']['registry_name']:<15} skills={[s['id'] for s in card['skills']]} "
              f"enabled={entry['enabled']}")

    print(f"\n2. Agent-to-agent call: extractor -> fraud_agent for {a.set}")
    x = c.call("extractor", {"set_id": a.set, **extra})
    fr = c.call("fraud_agent", {"extraction": x["extraction"], **({"memory": "json"} if a.offline else {})})
    print("   fraud signals:", [f["check_name"] for f in fr["report"]["findings"]])

    print(f"\n3. Supervisor audit over A2A ({a.set})")
    task = c.send("supervisor", {"set_id": a.set})
    print(f"   task {task['id']} state = {task['status']['state']}")
    while task["status"]["state"] == "input-required":
        parts = task["status"]["message"]["parts"]
        print("   agent says:", parts[0]["text"])
        answer = {"decision": a.decision, "approver": a.approver, "role": a.role, "reason": "decided via A2A demo"}
        print(f"   client answers on the same task: {answer}")
        task = c.send("supervisor", answer, task_id=task["id"])
        print(f"   task state = {task['status']['state']}")
        if task["status"]["state"] == "input-required" and a.role != "senior":
            a.role = "senior"   # reviewer refused for an escalate case -> escalate to a senior
    if task["status"]["state"] == "completed":
        res = task["artifacts"][0]["parts"][0]["data"]
        print(f"\n   RESULT: decision={res['decision']} tier={res['risk']['tier']} approval={json.dumps(res['approval'])}")


if __name__ == "__main__":
    main()
