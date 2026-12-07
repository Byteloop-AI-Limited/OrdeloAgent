"""
Ordelo WhatsApp aggregator (ORDELO_WA) contracts, S0.1.

Pure, unwired contracts for the Ordelo WhatsApp peer app
(plans/archive/ordelo-whatsapp-aggregator/technical-implementation.md). Nothing in
production imports this package yet; S1 wires it behind flags.

Modules:
  . keys - literal app key, peer thread ID format/parse, scoped profile key
           and the positive message-recipient guard
  . peer_command - internally authenticated peer -> OrdeloAgent command
                   envelope verifier with replay and idempotency rules

Database objects: none (S0 adds no production schema).
"""
