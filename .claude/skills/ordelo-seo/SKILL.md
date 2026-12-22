---
name: ordelo-seo
description: Keep Ordelo's search and food discovery pages accurate - research restaurant profiles, classify dishes into cuisine and food terms offline, find the pages the menus support, check copy, run the delivery-coverage audit, sync it all to the database (dry run first, one explicit first release), print the Google Business Profile ordering links and report Search Console results. Use after a confirmed menu change, when asked to publish or refresh discovery pages, classify new dishes, recheck delivery areas, roll discovery back, or report on search traffic.
---

# Ordelo SEO (search and food discovery)

Product and rules: `plans/ordelo-search-discovery.md`. Database: `ordelo_datamodels/ordering/search_discovery.sql` (`discovery_sync`). Pages are published to customers only when `ordelo_config.DISCOVERY_ENABLED` is `'true'`.

The skill's record lives in `.claude/skills/ordelo-seo/data/` (tracked): `terms.json`, `items/<REF>.json` (every dish of a restaurant, with terms and the accepted `input` hash), `restaurants.json`, `pages.json`, `overrides.json` (`include` / `exclude` lists of `{doc_key, reason}`), `links.json`, `coverage.json`. The menus stay the only source of dishes and prices.

Shell (runbook `docs/local-testing-runbook.md`): `source .venv/bin/activate; export PYTHONPATH="$PWD"; envLoad`, then `S=.claude/skills/ordelo-seo/scripts/seo.py`. Every command takes `--data DIR`; those that read menus take `--from DIR` (saved by `inventory --save DIR`) to work offline. Exit codes: 0 ok, 1 error, 2 check errors or refused, 3 no credentials.

## Rules

- **You classify; there is no model call in the scripts.** Use title, section, description and restaurant context. Several labels are fine. Never label a cuisine from the restaurant name alone. Unsure: set `review` to a short reason (the dish stays out of public pages) or leave the label off.
- Terms are `food/dosa`, `cuisine/south-indian`; parents come before children in `terms.json` and a page for a parent includes its children. Size variants of one dish share `variant`; leave it `null` otherwise.
- Copy: British English, plain and factual, 60 to 80 words of intro for a page. No "best", "number one", awards, dietary, allergy, halal or certification claims, no prices, no delivery promise, nothing invented. Restaurant profiles prefer the owner's own words, with `sources` (https URL, `checked_at`, `facts`); with none usable write from verified menu facts and set `ai_fallback: true`. `check` enforces lengths and bans.
- Hidden titles and TEST3100 never enter. If the hidden-title lookup fails, `inventory` stops; do not work around it.
- Public approvals happen in System Admin → SEO. **First release** publishes validated copy once (`--initial`); after that, new pages and copy changes wait there as drafts, while facts, classifications and page membership refresh by themselves. Manual corrections and a draft a person edited are never overwritten.
- **Live writes need the owner's go:** `sync --apply` on the live database (also needs `--confirm-live`) and switching `DISCOVERY_ENABLED`. Dry runs, `inventory`, `todo`, `candidates`, `check`, `links`, `report` and a trial `coverage` only read.

## Workflows

**1. Research a new restaurant.** Check its Google Business Profile, own site and Deliveroo listing against name, address and phone (plan section 1 table). Write its entry in `restaurants.json` (`short`, `full`, `meta_title`, `meta_description`, `cuisines`, `specialities` as exact menu titles, `address`, `sources`). A listing you cannot open is an unresolved check: say so in `note`, never fill it in. Conflicting branch details: stop and ask.

**2. Classify changed dishes (incremental).**
```
python $S inventory --save /tmp/seo-menus      # live menus + hidden titles (saves them for offline work)
python $S todo --from /tmp/seo-menus           # prints "[new|changed|unaccepted] title | section | description"
```
Edit `items/<REF>.json` for each listed dish: `{"title","category","terms":[...],"variant":null,"confidence":0.9,"review":null}`; for a changed dish drop its old `input`. Then `python $S accept --from /tmp/seo-menus` stamps the current input hash (sha of `rest_ref|title|category|description`) so unchanged dishes are never reclassified; `[gone]` entries only need deleting if retired for good.

**3. Candidates and copy.**
```
python $S candidates --from /tmp/seo-menus
INCLUDE  page/orpington/food/dosa   5 dosa ... 5 distinct dishes at 2 restaurant(s)
exclude  page/orpington/cuisine/south-indian  merged into page/orpington/food/dosa (same dishes, overlap 0.92)
```
A page needs at least 3 distinct dishes (variants and rows count once; dishes under review or without terms do not count; out-of-stock dishes count, but a page of only out-of-stock dishes is excluded). Pages with overlap of 0.8 or more merge into the one with more dishes. Add `overrides.json` entries to force or drop a page (an include still needs a real dish). Write copy in `pages.json` for every INCLUDE and only for those. Then `python $S check --from /tmp/seo-menus`: it must end `0 errors`; warnings (changed dishes, expired coverage, copy for excluded pages) need a look, not a fix.

**4. Sync.**
```
python $S sync --from /tmp/seo-menus                       # dry run: database class, then the counts
```
Prints `database: local|live (host)`, `DRY RUN (nothing written)` and `{"result":"ok","terms":..,"items":..,"areas":..,"drafts":..,"published":..,"stale":..,"skipped":[..]}`. `skipped` lists docs the database refused or a person's edit it kept; `stale` counts restaurant profiles whose published specialities left the menu (flagged for review, the live copy stays). An unchanged repeat run reports zeros. After the owner's go: add `--apply` (live also `--confirm-live`). Failure: `bad_payload` names the problem, fix the data and re-run; a failed sync changes nothing. Menu errors never block menu work.

**5. First release.** Only once, after the SQL is applied, `coverage.json` exists, `check` is clean and the owner has approved the inventory. `python $S sync --from DIR --initial launch-2026-12` is a dry run; with `--apply` it also publishes each valid never-published doc and records the batch, so a retry says `already_released` and cannot overwrite later approvals. Done on 22 December 2026 (`launch-2026-12`). `DISCOVERY_ENABLED` is `'true'` from that release and is only an emergency off.

**6. Coverage recheck.** After delivery rules change, new restaurants, or when `check` warns it expired (every 90 days):
```
python $S coverage --limit-samples 2      # trial: prints decisions, writes nothing
python $S coverage                        # 20 postcodes per area; writes data/coverage.json
```
It samples real postcodes (postcodes.io), calls the pricing service per restaurant (not `eligibility`, so a closed kitchen is not out of range), and records only postcode district and sector. Per restaurant: full, partial, none, or unknown (over 20% inconclusive, e.g. pricing outage); an area gets its own page when at least 2 restaurants are full or partial, else it is shown on the town page. The BR1 and SP1 controls must be out of range. Run it low and slow; re-run on failure, never edit decisions by hand. Sync it afterwards.

**7. Rollback and emergency off.** Everything off, instantly: `ordelo_config.DISCOVERY_ENABLED` = `'false'` (owner's go; the site drops pages within its one-minute cache; menus and orders untouched). One page or restaurant: System Admin → SEO (disable, or roll back to a version). Do not delete rows.

**8. Owner's Google Business Profile links.** `python $S links` prints each restaurant's `https://ordelo.app/town/<town>/<slug>` and the steps (Food ordering → Add a link). Slugs live in `data/links.json` (copied from restaurant-frontend `config/restaurants.ts`); update it with a new restaurant. Track what each owner confirmed; this is separate from deployment.

**9. Report.**
```
python $S report                  # latest complete 28 days against the 28 before
python $S report --from r.json    # a recorded response; --save r.json records one
```
Needs a read-only service account: path in `ORDELO_GSC_CREDENTIALS` (or `GOOGLE_APPLICATION_CREDENTIALS`), JSON kept outside Git and its email added as a user of the property (`ORDELO_GSC_PROPERTY`, default `sc-domain:ordelo.app`). Without it: `error: no Search Console credentials` and exit 3; nothing else is affected. Output: per page and per query, grouped brand / restaurant / dish / cuisine / town, with clicks, impressions, CTR, average position, missing data (empty ranges, withheld queries) and suggested actions. Query wording is not a precise location.

## After a menu change

`ordelo-menu-refresh` and `ordelo-restaurant-onboarding` end by running workflow 2 and, if `todo` found nothing, stop; otherwise 3 and 4 as a dry run. If it fails, report it and carry on: the pages keep their last published state.
