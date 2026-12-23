---
name: ordelo-restaurant-onboarding
description: Prepare or carry out Ordelo restaurant onboarding with restaurant_master records, restaurant-specific ordelo_config, menu table and seed SQL, backend/frontend registration, and launch verification. Use when adding a new restaurant or preparing its onboarding plan and SQL bundle; supports web-only onboarding and identifies extra WhatsApp-agent setup when requested.
---

# Ordelo Restaurant Onboarding

Produce a restaurant-specific plan and reviewable SQL/code changes from the current
implementation. Last verified 2026-12-15 (CHAI). The CHAI bundle is a starting point, not a set of defaults for
every restaurant. Creating an onboarding skill or SQL bundle does not authorize
running that SQL, deploying services, changing Meta settings, or enabling checkout.
Respect any execution authorization already supplied by the user.

## Establish scope and facts

Read the repository's `agents.md`/`AGENTS.md` and inspect git status. Determine
whether the request is plan-only, implementation, or authorized execution, and
whether the restaurant is web-only or also needs a WhatsApp agent. Ask only for
missing consequential inputs; continue independent preparation while waiting.

Read [the onboarding procedure](references/onboarding.md) for required inputs,
SQL deliverables, menu creation, service dependencies, and launch checks. It maps the CHAI bundle and distinguishes the historical CRDO/CRMS examples.
Read the current consumers before copying configuration keys or changing routing.

For database reads/writes, use the sibling
[database-operations skill](../database-operations/SKILL.md). For actual order
testing, use [ordelo-local-automatic-orders](../ordelo-local-automatic-orders/SKILL.md)
and `docs/test-orders.md`. Do not rerun SQL the user has already executed unless
they request it; verify existing state instead.

## Prepare the onboarding bundle

Unless the user chooses other paths, write a new `plans/onboard-{slug}-plan.md`
and `notebooks/db_queries/restaurant_queries/onboarding_{slug}/`. Include read-only
preflight, `restaurant_master` insertion, per-restaurant configuration, **`core/menus.sql`
to create `public.{slug}_menu`**, supplied menu seed data, test-window/go-live SQL,
and scoped rollback. Add the new table to shared `ordelo_datamodels/core/menus.sql` as well as the bundle, regenerate the database guide and run the drift check after authorized live changes.

Use standalone statements with `RETURNING` or verification `SELECT`s for manual
SQL. Do not copy the CRMS transaction wrappers or routine `DO` blocks. Clearly
label incomplete drafts; never execute unresolved values. Check whether existing
rows/table/data belong to this restaurant before proposing an import.

A first `restaurant_master` INSERT seeds regular hours, regular city and admin memberships.
Explicitly insert new restaurants in `closed` with their real admins, hours and city; the column defaults to `live`. After the row exists, add its tester with `python .claude/skills/ordelo-restaurant-update/scripts/rest_update.py admin-tester --rest-ref NEW --phone 447448440754 --set on --by operator:NAME` (with approval). Create its menu table before switching: then `ordelo_env` can switch from closed to test and upsert TEST3100. `ordelo_env` reads restaurants from the database, so there is no `config/environments.yaml` entry to add. Direct test-mode insertion is permitted, but cannot itself create the required prior membership because of the restaurant FK and does not perform the switch side effects. On an existing restaurant, an `ON CONFLICT DO UPDATE`
that changes `admins`, `service_hours_json` or `city` is refused. Do not re-run that
upsert. Use the sys-admin page or `admin_membership_add` / `admin_membership_remove`
for the regular roster and the settings writers for hours and city. In `test`, edits
to hours and city are temporary; use `live` or `closed` to change the regular values.
After onboarding, use the `ordelo-restaurant-update` skill for admin, city, hours and acceptance changes.

Implement backend/frontend registration only within the requested scope. Keep
`towns` empty until the TEST3100 storefront rehearsal or launch; a non-empty `towns` lists the restaurant. Keep the restaurant closed until the authorised test switch, and use live mode only when readiness is confirmed. Web-only restaurants have no `{REF}_APP_URL` and
need no restaurant-agents app.

To refresh or re-price an onboarded menu against Deliveroo (Deliveroo price as the struck-through price, items no longer
sold marked out of stock, new items inserted, missing images copied to `s3://ordelo-restaurants/<ref>/`), use the
[ordelo-menu-refresh](../ordelo-menu-refresh/SKILL.md) skill.

Once the restaurant's menu table is loaded and the owner has confirmed the menu, run the incremental workflow of the
[ordelo-seo](../ordelo-seo/SKILL.md) skill (research the profile, classify the dishes, `check`, dry-run `sync`). A failure there never
blocks onboarding; report it and carry on.

## Report the outcome

Link the plan, SQL bundle, and changed code. Distinguish generated from executed
SQL, local checks from deployed evidence, and closed or test setup from live onboarding.
Record missing inputs, external dependencies, and the next concrete launch gate.
Skill validation or passing frontend tests alone does not prove order/payment
readiness.
