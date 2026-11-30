"""Agent2Agent (A2A) protocol layer for LedgerGuard: every registered agent is reachable as an A2A agent.

Implements the core of the A2A specification (JSON-RPC 2.0 binding):
  * Agent Card discovery      GET  /agents/<name>/.well-known/agent-card.json   (root card = supervisor)
  * message/send, tasks/get, tasks/cancel                POST /agents/<name>
  * Task lifecycle: submitted -> working -> completed | failed | rejected | canceled | input-required
  * Parts: TextPart {"kind":"text"} and DataPart {"kind":"data"}
Not implemented (declared false in the cards): streaming (message/stream), push notifications.
"""
