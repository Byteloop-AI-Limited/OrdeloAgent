# Ordelo WhatsApp pre-launch interactions verification

Verified on 10 December 2026 in the local Ordelo environment and against live Ordelo Postgres. The migration is applied and the live campaign starts at zero. The Fly application release is pending.

- Local port 3101 and the existing restaurant-agent tunnel returned `ORDELO_WA` from `/identity`. The local storefront tunnel returned HTTP 200 for `/town/orpington?via=wa`.
- The local PyWA webhook exercised signed messages and a bad signature. Two distinct fixture numbers produced two rows in a rollback transaction against live Postgres. A repeat message filled the first sender's missing display name. A later name change and a provider replay left the count at two. The second sender received the named Orpington menu card through the stubbed WhatsApp sender.
- Live PostgREST denied anonymous RPC execution and returned `overwatch` for an allowlisted number using the service role. A live catalog query verified RLS and service-only RPC execution, with direct service-role table reads denied. No fixture rows persisted.
- The stock whole-schema drift check stopped before comparison because the local scratch Postgres lacks `pgvector`. The focused tests and live catalog verification cover the new table and function.

No customer messages were sent over Meta during the rehearsal. The local webhook fixtures used a test signing key and stubbed outgoing sends. No shared routing, Meta webhook registration, or running services were changed. After peer deployment, the remaining check is a real inbound message from a non-Overwatch WhatsApp number and a fresh count query.

[SQL and count query](../../ordelo_datamodels/ordering/ordelo_wa_hold_interaction.sql) · [Peer runbook](../../../restaurant-agents/apps/ordelo_agg/DEPLOYMENT.md#whatsapp-public-hold)
