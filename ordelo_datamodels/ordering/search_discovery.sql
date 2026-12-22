-- =============================================================================================
-- ordelo_datamodels/ordering/search_discovery.sql
-- Search and food discovery: dish classifications, delivery areas, and versioned editorial copy for public pages.
-- =============================================================================================
-- LIVE CHECK    Applied and verified 22 Dec 2026 (tables, grants, switch 'true', first release batch launch-2026-12).
-- OBJECTS       table  discovery_term
--                   Cuisines and food types ('cuisine/south-indian', 'food/dosa') with search synonyms and a parent.
--               table  discovery_item
--                   Which terms a dish belongs to, keyed by restaurant and menu_item_key(title). Never holds a price.
--               table  discovery_area
--                   A town's delivery areas with the coverage evidence and whether the area earns its own page.
--               table  discovery_doc
--                   Editorial copy: a restaurant profile or a landing page, with one draft and one published version.
--               table  discovery_doc_version
--                   Every publication change of a doc (publish, rollback, enable, disable). Append only.
--               table  discovery_release
--                   One row per initial release batch, so a retried launch cannot publish over later decisions.
--               fn     discovery_doc_error(p_doc_key text, p_content jsonb) -> text
--                   Why this content cannot be published, or NULL when it is valid.
--               fn     discovery_public(p_town text, p_rest_refs text[], p_paths_only boolean) -> jsonb
--                   Published fields only, for the website. result: ok | off.
--               fn     discovery_doc_set(p_doc_key, p_action, p_expected_revision, p_actor, p_content, p_version) -> jsonb
--                   One audited editorial change with a stale-edit check.
--               fn     discovery_item_set(p_rest_ref, p_item_key, p_terms, p_expected_revision, p_actor) -> jsonb
--                   A manual classification. Later syncs keep it.
--               fn     discovery_sync(p_payload jsonb, p_actor text, p_initial_batch text, p_dry_run boolean) -> jsonb
--                   The ordelo-seo skill's one transaction: terms, items, areas and proposed copy.
--               fn     discovery_admin(p_rest_ref text) -> jsonb
--                   Everything the System Admin queue shows, including drafts, sources and one restaurant's dishes.
--               fn     discovery_doc_history(p_doc_key text) -> jsonb
--                   A doc's publication history, newest first.
-- REQUIRES      core/ordelo_config.sql, ordering/menu_item_visibility.sql (menu_item_key)
-- HOW TO RUN    Supabase SQL editor, whole file. Safe to re-run: CREATE ... IF NOT EXISTS / CREATE OR REPLACE.
--               Apply before deploying the route and pages that call it. No BEGIN/COMMIT: each statement stands alone.
-- SIDE EFFECTS  Creates six empty tables and sets ordelo_config DISCOVERY_ENABLED to 'true' when the key is missing. A re-run
--                 never turns it back on after an emergency off. Nothing is public until the first discovery_sync publishes docs.
-- HOW IT FITS   The menu tables stay the only source of dishes, prices, photos and availability. The website joins these
--                 classifications to the menu it is already showing, by menu_item_key(title), because menu rows are
--                 bulk-replaced on refresh and their ids are not durable (the reason menu_item_hidden uses the same key).
--               Two dishes with one title in one restaurant (a meal and its on-its-own version) share a classification.
--               A page is served while it is published and enabled. A closed restaurant, a failed menu request or an
--                 expired coverage check never removes a page; only an editorial change does.
-- LIFECYCLE     RESULT VOCABULARY (jsonb {result, ...})
--                 discovery_public:      ok | off (switch not 'true')
--                 discovery_doc_set:     ok (revision, version) | stale (revision) | not_found | bad_action |
--                                        invalid (detail) | nothing_to_publish | no_version
--                 discovery_item_set:    ok (revision) | stale (revision) | not_found | unknown_term
--                 discovery_sync:        ok (counts, skipped) | already_released | bad_payload (detail)
--                 discovery_admin:       ok
--                 discovery_doc_history: ok
--               DOCS  draft NULL = nothing pending. review says why a person should look ('new', 'changed', 'stale: ...').
--                 published_version 0 = never published. revision goes up on every change and is the stale-edit check.
--               ROLL BACK EVERYTHING  set ordelo_config DISCOVERY_ENABLED to 'false': the site drops the pages, links and
--                 menu markup within its one-minute cache. Menus and orders are not involved.
-- CALLED BY     discovery_public:
--                 python    utils_common/web_ordering/discovery.py published() (POST /web/discovery)
--               discovery_doc_set, discovery_item_set, discovery_admin, discovery_doc_history:
--                 frontend  restaurant-frontend/app/api/sys-admin/seo/ (System Admin SEO page)
--               discovery_sync:
--                 python    .claude/skills/ordelo-seo/scripts/seo.py sync
-- PYTHON MODEL  none
-- SECURITY      Tables: RLS on, no policies, REVOKE ALL FROM anon, authenticated. Functions: REVOKE ALL FROM PUBLIC, anon,
--               authenticated; granted to service_role. discovery_public never returns drafts, sources, reasons or actors.
-- TESTS         tests/sql/test_search_discovery_sql.py
-- GOTCHAS       p_actor is the caller's word: the frontend derives it from the session, the skill passes 'skill:ordelo-seo'.
--                 A draft last touched by any other actor is a person's work and discovery_sync will not replace it.
--               The function checks shape and references, not prose. Claims are checked by the skill and by the reviewer.
-- SEE ALSO      docs/search-discovery.md, ordering/menu_item_visibility.sql, core/menus.sql
-- =============================================================================================

CREATE TABLE IF NOT EXISTS public.discovery_term (
    term text PRIMARY KEY CHECK (term ~ '^(cuisine|food)/[a-z0-9]+(-[a-z0-9]+)*$'),
    name text NOT NULL CHECK (length(name) BETWEEN 2 AND 60),
    synonyms text[] NOT NULL DEFAULT '{}',
    parent text REFERENCES public.discovery_term (term), -- cuisine/south-indian sits under cuisine/indian
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.discovery_item (
    rest_ref text NOT NULL CHECK (rest_ref = upper(rest_ref)),
    item_key text NOT NULL, -- menu_item_key(title)
    title text NOT NULL,
    terms text[] NOT NULL DEFAULT '{}',
    variant text NOT NULL, -- size variants of one dish share it, so three sizes count as one dish
    fingerprint text NOT NULL, -- of the classifier's input; unchanged = no reclassification
    confidence numeric(3, 2) NOT NULL DEFAULT 1 CHECK (confidence BETWEEN 0 AND 1),
    review text, -- why a person should look; such an item is not public
    manual boolean NOT NULL DEFAULT FALSE, -- set by a person; syncs leave it alone
    revision int NOT NULL DEFAULT 1,
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (rest_ref, item_key)
);

CREATE TABLE IF NOT EXISTS public.discovery_area (
    town text NOT NULL,
    slug text NOT NULL CHECK (slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    name text NOT NULL,
    aliases text[] NOT NULL DEFAULT '{}',
    coverage jsonb NOT NULL DEFAULT '{}', -- {"CHAI": {"status": "full|partial|none|unknown", "covered": 18, "sampled": 20}}
    decision text NOT NULL CHECK (decision IN ('page', 'town_only')),
    reason text NOT NULL,
    checked_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL, -- recheck reminder for the queue; never hides the area
    PRIMARY KEY (town, slug)
);

CREATE TABLE IF NOT EXISTS public.discovery_doc (
    doc_key text PRIMARY KEY CHECK (doc_key ~ '^(restaurant/[A-Z0-9]{4}|page/[a-z-]+/(cuisine|food|area)/[a-z0-9]+(-[a-z0-9]+)*)$'),
    draft jsonb,
    published jsonb,
    proposed jsonb, -- the skill's last proposal, so an unchanged sync never re-proposes copy a person replaced or discarded
    enabled boolean NOT NULL DEFAULT TRUE,
    published_version int NOT NULL DEFAULT 0,
    revision int NOT NULL DEFAULT 1,
    review text,
    updated_by text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.discovery_doc_version (
    doc_key text NOT NULL REFERENCES public.discovery_doc (doc_key),
    version int NOT NULL,
    action text NOT NULL CHECK (action IN ('publish', 'rollback', 'enable', 'disable')),
    content jsonb,
    actor text NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (doc_key, version)
);

CREATE TABLE IF NOT EXISTS public.discovery_release (
    batch text PRIMARY KEY,
    actor text NOT NULL,
    at timestamptz NOT NULL DEFAULT now(),
    summary jsonb NOT NULL
);

ALTER TABLE public.discovery_term ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.discovery_item ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.discovery_area ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.discovery_doc ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.discovery_doc_version ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.discovery_release ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.discovery_term, public.discovery_item, public.discovery_area, public.discovery_doc,
    public.discovery_doc_version, public.discovery_release FROM anon, authenticated;
GRANT ALL ON TABLE public.discovery_term, public.discovery_item, public.discovery_area, public.discovery_doc,
    public.discovery_doc_version, public.discovery_release TO service_role;

-- On from the first release (owner, 22 Dec 2026): the key is an emergency off switch, not a release gate.
INSERT INTO public.ordelo_config (config_key, config_value, description)
    VALUES ('DISCOVERY_ENABLED', 'true', 'Search and food discovery pages, dish search and restaurant profiles. false = emergency off')
ON CONFLICT (config_key) DO NOTHING;

-- Why content cannot be published, or NULL. Checks shape, lengths and references; reads discovery_term and discovery_area.
--   restaurant: short, full, meta_title, meta_description; cuisines (known terms); specialities (dish titles, optional);
--               address {street, locality, postcode} (optional).
--   page:       heading, intro, meta_title, meta_description; the term, or an area whose decision is 'page', must exist.
--   both:       sources [{url, checked_at}] is required for a restaurant unless ai_fallback is true.
CREATE OR REPLACE FUNCTION public.discovery_doc_error (p_doc_key text, p_content jsonb)
    RETURNS text
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_rest boolean := p_doc_key LIKE 'restaurant/%';
    v_parts text[] := string_to_array(p_doc_key, '/');
    f record;
BEGIN
    IF p_content IS NULL OR jsonb_typeof(p_content) <> 'object' THEN
        RETURN 'content must be an object';
    END IF;
    FOR f IN
    SELECT * FROM (VALUES ('short', 20, 200, v_rest), ('full', 80, 1500, v_rest), ('heading', 5, 90, NOT v_rest),
                          ('intro', 80, 1200, NOT v_rest), ('meta_title', 10, 70, TRUE), ('meta_description', 50, 170, TRUE))
            AS x (name, lo, hi, needed)
    WHERE needed LOOP
        IF jsonb_typeof(p_content -> f.name) IS DISTINCT FROM 'string'
            OR length(btrim(p_content ->> f.name)) NOT BETWEEN f.lo AND f.hi THEN
            RETURN format('%s must be %s to %s characters', f.name, f.lo, f.hi);
        END IF;
    END LOOP;
    FOR f IN SELECT unnest(ARRAY['cuisines', 'specialities', 'sources']) AS name LOOP
        IF p_content ? f.name AND jsonb_typeof(p_content -> f.name) <> 'array' THEN
            RETURN f.name || ' must be a list';
        END IF;
    END LOOP;
    IF EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(p_content -> 'sources', '[]')) s
               WHERE coalesce(s ->> 'url', '') !~ '^https://[^\s]+$') THEN
        RETURN 'every source needs an https url';
    END IF;
    IF v_rest THEN
        IF EXISTS (SELECT 1 FROM jsonb_array_elements_text(coalesce(p_content -> 'cuisines', '[]')) c
                   WHERE c !~ '^cuisine/' OR NOT EXISTS (SELECT 1 FROM discovery_term WHERE term = c)) THEN
            RETURN 'cuisines has an unknown term';
        END IF;
        IF jsonb_array_length(coalesce(p_content -> 'sources', '[]')) = 0
            AND p_content -> 'ai_fallback' IS DISTINCT FROM 'true'::jsonb THEN
            RETURN 'sources are required unless ai_fallback is true';
        END IF;
        IF p_content ? 'address' AND (coalesce(p_content #>> '{address,street}', '') = ''
            OR coalesce(p_content #>> '{address,locality}', '') = ''
            OR coalesce(p_content #>> '{address,postcode}', '') !~ '^[A-Z]{1,2}[0-9][A-Z0-9]? [0-9][A-Z]{2}$') THEN
            RETURN 'address needs street, locality and a full postcode';
        END IF;
    ELSIF v_parts[3] = 'area' THEN
        IF NOT EXISTS (SELECT 1 FROM discovery_area WHERE town = v_parts[2] AND slug = v_parts[4] AND decision = 'page') THEN
            RETURN 'the area has no coverage decision for a page';
        END IF;
    ELSIF NOT EXISTS (SELECT 1 FROM discovery_term WHERE term = v_parts[3] || '/' || v_parts[4]) THEN
        RETURN 'unknown term';
    END IF;
    RETURN NULL;
END;
$$;

-- The website's read. p_town limits pages and areas; p_rest_refs limits profiles and classified dishes (NULL = all of each).
--   {result:'ok', pages:[{town, kind, slug, meta_title, meta_description, heading, intro}], and unless p_paths_only:
--    terms:[{term, name, synonyms, parent}], areas:[{town, slug, name, aliases, page, coverage:{REF: status}}],
--    restaurants:{REF: {short, full, specialities, cuisines, meta_title, meta_description, address}},
--    items:{REF: [{key, terms, variant}]}}
--   With p_paths_only a page is {town, kind, slug} (the sitemap).
CREATE OR REPLACE FUNCTION public.discovery_public (p_town text DEFAULT NULL, p_rest_refs text[] DEFAULT NULL, p_paths_only boolean DEFAULT FALSE)
    RETURNS jsonb
    LANGUAGE plpgsql
    STABLE
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_pages jsonb;
BEGIN
    IF lower(btrim(coalesce((SELECT config_value FROM ordelo_config WHERE config_key = 'DISCOVERY_ENABLED'), ''))) <> 'true' THEN
        RETURN jsonb_build_object('result', 'off');
    END IF;
    SELECT coalesce(jsonb_agg(jsonb_build_object('town', k.p[2], 'kind', k.p[3], 'slug', k.p[4])
                              || CASE WHEN p_paths_only THEN '{}'::jsonb
                                 ELSE jsonb_build_object('meta_title', d.published -> 'meta_title', 'meta_description', d.published -> 'meta_description',
                                                         'heading', d.published -> 'heading', 'intro', d.published -> 'intro') END
                              ORDER BY d.doc_key), '[]')
    INTO v_pages
    FROM discovery_doc d
    CROSS JOIN LATERAL (SELECT string_to_array(d.doc_key, '/')) AS k (p)
    WHERE d.doc_key LIKE 'page/%' AND d.enabled AND d.published IS NOT NULL AND (p_town IS NULL OR k.p[2] = p_town);
    IF p_paths_only THEN
        RETURN jsonb_build_object('result', 'ok', 'pages', v_pages);
    END IF;
    RETURN jsonb_build_object('result', 'ok', 'pages', v_pages,
        'terms', (SELECT coalesce(jsonb_agg(jsonb_build_object('term', term, 'name', name, 'synonyms', synonyms, 'parent', parent) ORDER BY term), '[]')
                  FROM discovery_term),
        'areas', (SELECT coalesce(jsonb_agg(jsonb_build_object('town', a.town, 'slug', a.slug, 'name', a.name, 'aliases', a.aliases,
                      'page', EXISTS (SELECT 1 FROM discovery_doc d WHERE d.doc_key = 'page/' || a.town || '/area/' || a.slug
                                      AND d.enabled AND d.published IS NOT NULL),
                      'coverage', (SELECT coalesce(jsonb_object_agg(c.key, c.value ->> 'status'), '{}') FROM jsonb_each(a.coverage) c))
                      ORDER BY a.town, a.slug), '[]')
                  FROM discovery_area a WHERE p_town IS NULL OR a.town = p_town),
        'restaurants', (SELECT coalesce(jsonb_object_agg(split_part(d.doc_key, '/', 2),
                      (SELECT coalesce(jsonb_object_agg(e.key, e.value), '{}') FROM jsonb_each(d.published) e
                       WHERE e.key IN ('short', 'full', 'specialities', 'cuisines', 'meta_title', 'meta_description', 'address'))), '{}')
                  FROM discovery_doc d WHERE d.doc_key LIKE 'restaurant/%' AND d.enabled AND d.published IS NOT NULL
                    AND (p_rest_refs IS NULL OR split_part(d.doc_key, '/', 2) = ANY (p_rest_refs))),
        'items', (SELECT coalesce(jsonb_object_agg(x.rest_ref, x.items), '{}')
                  FROM (SELECT rest_ref, jsonb_agg(jsonb_build_object('key', item_key, 'terms', terms, 'variant', variant) ORDER BY item_key) AS items
                        FROM discovery_item
                        WHERE review IS NULL AND cardinality(terms) > 0 AND (p_rest_refs IS NULL OR rest_ref = ANY (p_rest_refs))
                        GROUP BY rest_ref) x));
END;
$$;

-- One editorial change to a doc. Locks the row; a wrong p_expected_revision changes nothing and returns the current one.
--   save      p_content becomes the draft (validated)          publish   the draft goes live as a new version
--   discard   drops the draft                                  rollback  the content of p_version goes live as a new version
--   enable / disable  shows or hides the published page        reviewed  clears the review note, nothing else
CREATE OR REPLACE FUNCTION public.discovery_doc_set (p_doc_key text, p_action text, p_expected_revision int, p_actor text, p_content jsonb DEFAULT NULL, p_version int DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    d discovery_doc;
    v_content jsonb;
    v_error text;
BEGIN
    IF p_action IS NULL OR p_action NOT IN ('save', 'publish', 'discard', 'rollback', 'enable', 'disable', 'reviewed')
        OR coalesce(btrim(p_actor), '') = '' THEN
        RETURN jsonb_build_object('result', 'bad_action');
    END IF;
    SELECT * INTO d FROM discovery_doc WHERE doc_key = p_doc_key FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF d.revision IS DISTINCT FROM p_expected_revision THEN
        RETURN jsonb_build_object('result', 'stale', 'revision', d.revision);
    END IF;
    IF p_action IN ('save', 'publish', 'rollback') THEN
        v_content := CASE p_action WHEN 'save' THEN p_content WHEN 'publish' THEN d.draft
                     ELSE (SELECT content FROM discovery_doc_version WHERE doc_key = p_doc_key AND version = p_version) END;
        IF v_content IS NULL AND p_action = 'publish' THEN
            RETURN jsonb_build_object('result', 'nothing_to_publish');
        ELSIF v_content IS NULL AND p_action = 'rollback' THEN
            RETURN jsonb_build_object('result', 'no_version');
        END IF;
        v_error := discovery_doc_error (p_doc_key, v_content);
        IF v_error IS NOT NULL THEN
            RETURN jsonb_build_object('result', 'invalid', 'detail', v_error);
        END IF;
    END IF;
    IF p_action IN ('publish', 'rollback', 'enable', 'disable') THEN
        INSERT INTO discovery_doc_version (doc_key, version, action, content, actor)
        VALUES (p_doc_key, d.published_version + 1, p_action, coalesce(v_content, d.published), p_actor);
        d.published_version := d.published_version + 1;
    END IF;
    UPDATE discovery_doc
    SET draft = CASE p_action WHEN 'save' THEN v_content WHEN 'publish' THEN NULL WHEN 'discard' THEN NULL ELSE draft END,
        published = CASE WHEN p_action IN ('publish', 'rollback') THEN v_content ELSE published END,
        enabled = CASE p_action WHEN 'enable' THEN TRUE WHEN 'disable' THEN FALSE ELSE enabled END,
        review = CASE WHEN p_action IN ('publish', 'discard', 'reviewed') THEN NULL ELSE review END,
        published_version = d.published_version, revision = d.revision + 1, updated_by = p_actor, updated_at = now()
    WHERE doc_key = p_doc_key;
    RETURN jsonb_build_object('result', 'ok', 'revision', d.revision + 1, 'version', d.published_version);
END;
$$;

-- A person's classification of one dish. Marks it manual, clears its review note and survives later syncs.
CREATE OR REPLACE FUNCTION public.discovery_item_set (p_rest_ref text, p_item_key text, p_terms text[], p_expected_revision int, p_actor text)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    v_revision int;
    v_terms text[] := ARRAY (SELECT DISTINCT t FROM unnest(coalesce(p_terms, '{}')) t ORDER BY t);
BEGIN
    SELECT revision INTO v_revision FROM discovery_item WHERE rest_ref = p_rest_ref AND item_key = p_item_key FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('result', 'not_found');
    END IF;
    IF v_revision IS DISTINCT FROM p_expected_revision THEN
        RETURN jsonb_build_object('result', 'stale', 'revision', v_revision);
    END IF;
    IF EXISTS (SELECT 1 FROM unnest(v_terms) t WHERE t IS NULL OR NOT EXISTS (SELECT 1 FROM discovery_term WHERE term = t)) THEN
        RETURN jsonb_build_object('result', 'unknown_term');
    END IF;
    UPDATE discovery_item
    SET terms = v_terms, manual = TRUE, confidence = 1, review = NULL, revision = v_revision + 1, updated_by = p_actor, updated_at = now()
    WHERE rest_ref = p_rest_ref AND item_key = p_item_key;
    RETURN jsonb_build_object('result', 'ok', 'revision', v_revision + 1);
END;
$$;

-- The skill's sync, all or nothing. p_payload (every part optional):
--   terms:[{term, name, synonyms, parent}]                      parents first
--   items:[{rest_ref, title, terms, variant, fingerprint, confidence, review}]
--   areas:[{town, slug, name, aliases, coverage, decision, reason, checked_at, expires_at}]
--   docs: [{doc_key, content}]                                  proposed copy
--   stale:[{doc_key, reason}]                                   asks for a review; the published copy stays
-- Writes only what differs, so an unchanged payload changes nothing. Manual dishes and drafts a person edited are kept.
-- p_initial_batch: also publishes each valid doc that has never been published, once per batch name.
-- p_dry_run: runs the same statements, rolls them back and returns the same counts.
CREATE OR REPLACE FUNCTION public.discovery_sync (p_payload jsonb, p_actor text, p_initial_batch text DEFAULT NULL, p_dry_run boolean DEFAULT FALSE)
    RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path = public, pg_temp
    AS $$
DECLARE
    c_terms int := 0; c_items int := 0; c_kept int := 0; c_areas int := 0; c_drafts int := 0; c_published int := 0; c_stale int := 0;
    n int;
    r record;
    d discovery_doc;
    v_error text;
    v_skipped jsonb := '[]';
    v_out jsonb;
BEGIN
    IF jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR coalesce(btrim(p_actor), '') = '' THEN
        RETURN jsonb_build_object('result', 'bad_payload', 'detail', 'payload must be an object and an actor is required');
    END IF;
    -- one sync at a time, so two releases cannot both see an unused batch name
    PERFORM pg_advisory_xact_lock(hashtext('discovery_sync'));
    IF p_initial_batch IS NOT NULL AND EXISTS (SELECT 1 FROM discovery_release WHERE batch = p_initial_batch) THEN
        RETURN jsonb_build_object('result', 'already_released', 'batch', p_initial_batch);
    END IF;
    BEGIN
        FOR r IN SELECT x.*, coalesce(x.synonyms, '{}') AS syn
            FROM jsonb_to_recordset(coalesce(p_payload -> 'terms', '[]')) AS x (term text, name text, synonyms text[], parent text) LOOP
            INSERT INTO discovery_term AS t (term, name, synonyms, parent) VALUES (r.term, r.name, r.syn, r.parent)
            ON CONFLICT (term) DO UPDATE SET name = excluded.name, synonyms = excluded.synonyms, parent = excluded.parent, updated_at = now()
            WHERE (t.name, t.synonyms, t.parent) IS DISTINCT FROM (excluded.name, excluded.synonyms, excluded.parent);
            GET DIAGNOSTICS n = ROW_COUNT;
            c_terms := c_terms + n;
        END LOOP;

        FOR r IN SELECT upper(x.rest_ref) AS rest_ref, menu_item_key (x.title) AS item_key, btrim(x.title) AS title,
                ARRAY (SELECT DISTINCT t FROM unnest(coalesce(x.terms, '{}')) t ORDER BY t) AS terms,
                coalesce(nullif(x.variant, ''), menu_item_key (x.title)) AS variant, x.fingerprint, coalesce(x.confidence, 1) AS confidence, x.review
            FROM jsonb_to_recordset(coalesce(p_payload -> 'items', '[]'))
                AS x (rest_ref text, title text, terms text[], variant text, fingerprint text, confidence numeric, review text) LOOP
            IF EXISTS (SELECT 1 FROM unnest(r.terms) t WHERE NOT EXISTS (SELECT 1 FROM discovery_term WHERE term = t)) THEN
                RAISE EXCEPTION 'unknown term for % / %', r.rest_ref, r.title USING ERRCODE = 'check_violation';
            END IF;
            INSERT INTO discovery_item AS i (rest_ref, item_key, title, terms, variant, fingerprint, confidence, review, updated_by)
            VALUES (r.rest_ref, r.item_key, r.title, r.terms, r.variant, r.fingerprint, r.confidence, r.review, p_actor)
            ON CONFLICT (rest_ref, item_key) DO UPDATE
            SET title = excluded.title, terms = excluded.terms, variant = excluded.variant, fingerprint = excluded.fingerprint,
                confidence = excluded.confidence, review = excluded.review, revision = i.revision + 1,
                updated_by = excluded.updated_by, updated_at = now()
            WHERE NOT i.manual AND (i.title, i.terms, i.variant, i.fingerprint, i.confidence, i.review)
                IS DISTINCT FROM (excluded.title, excluded.terms, excluded.variant, excluded.fingerprint, excluded.confidence, excluded.review);
            GET DIAGNOSTICS n = ROW_COUNT;
            c_items := c_items + n;
            IF n = 0 AND EXISTS (SELECT 1 FROM discovery_item WHERE rest_ref = r.rest_ref AND item_key = r.item_key AND manual) THEN
                c_kept := c_kept + 1;
            END IF;
        END LOOP;

        INSERT INTO discovery_area AS a (town, slug, name, aliases, coverage, decision, reason, checked_at, expires_at)
        SELECT x.town, x.slug, x.name, coalesce(x.aliases, '{}'), coalesce(x.coverage, '{}'), x.decision, x.reason, x.checked_at, x.expires_at
        FROM jsonb_to_recordset(coalesce(p_payload -> 'areas', '[]')) AS x (town text, slug text, name text, aliases text[],
            coverage jsonb, decision text, reason text, checked_at timestamptz, expires_at timestamptz)
        ON CONFLICT (town, slug) DO UPDATE SET name = excluded.name, aliases = excluded.aliases, coverage = excluded.coverage,
            decision = excluded.decision, reason = excluded.reason, checked_at = excluded.checked_at, expires_at = excluded.expires_at
        WHERE (a.name, a.aliases, a.coverage, a.decision, a.reason, a.checked_at, a.expires_at) IS DISTINCT FROM
            (excluded.name, excluded.aliases, excluded.coverage, excluded.decision, excluded.reason, excluded.checked_at, excluded.expires_at);
        GET DIAGNOSTICS c_areas = ROW_COUNT;

        FOR r IN SELECT * FROM jsonb_to_recordset(coalesce(p_payload -> 'docs', '[]')) AS x (doc_key text, content jsonb) LOOP
            v_error := discovery_doc_error (r.doc_key, r.content);
            IF v_error IS NOT NULL THEN
                v_skipped := v_skipped || jsonb_build_object('doc_key', r.doc_key, 'reason', v_error);
                CONTINUE;
            END IF;
            SELECT * INTO d FROM discovery_doc WHERE doc_key = r.doc_key FOR UPDATE;
            IF NOT FOUND THEN
                INSERT INTO discovery_doc (doc_key, draft, proposed, review, updated_by) VALUES (r.doc_key, r.content, r.content, 'new', p_actor) RETURNING * INTO d;
                c_drafts := c_drafts + 1;
            ELSIF d.proposed IS NOT DISTINCT FROM r.content THEN
                NULL; -- nothing new; a first release may still publish it below
            ELSIF d.draft IS NOT NULL AND d.updated_by <> p_actor THEN
                v_skipped := v_skipped || jsonb_build_object('doc_key', r.doc_key, 'reason', 'a person edited the draft');
                CONTINUE;
            ELSE
                UPDATE discovery_doc SET draft = r.content, proposed = r.content, review = CASE WHEN d.published IS NULL THEN 'new' ELSE 'changed' END,
                    revision = d.revision + 1, updated_by = p_actor, updated_at = now()
                WHERE doc_key = r.doc_key RETURNING * INTO d;
                c_drafts := c_drafts + 1;
            END IF;
            IF p_initial_batch IS NOT NULL AND d.published_version = 0 AND d.draft IS NOT NULL AND d.updated_by = p_actor THEN
                v_out := discovery_doc_set (r.doc_key, 'publish', d.revision, p_actor);
                IF v_out ->> 'result' <> 'ok' THEN
                    RAISE EXCEPTION 'could not publish %: %', r.doc_key, v_out USING ERRCODE = 'check_violation';
                END IF;
                c_published := c_published + 1;
            END IF;
        END LOOP;

        UPDATE discovery_doc AS t SET review = 'stale: ' || x.reason, revision = t.revision + 1, updated_at = now()
        FROM jsonb_to_recordset(coalesce(p_payload -> 'stale', '[]')) AS x (doc_key text, reason text)
        WHERE t.doc_key = x.doc_key AND t.review IS DISTINCT FROM 'stale: ' || x.reason;
        GET DIAGNOSTICS c_stale = ROW_COUNT;

        v_out := jsonb_build_object('result', 'ok', 'dry_run', p_dry_run, 'terms', c_terms, 'items', c_items, 'manual_kept', c_kept,
                                    'areas', c_areas, 'drafts', c_drafts, 'published', c_published, 'stale', c_stale, 'skipped', v_skipped);
        IF p_dry_run THEN
            RAISE EXCEPTION USING ERRCODE = 'ORDRY';
        END IF;
        IF p_initial_batch IS NOT NULL THEN
            INSERT INTO discovery_release (batch, actor, summary) VALUES (p_initial_batch, p_actor, v_out);
        END IF;
    EXCEPTION
        WHEN SQLSTATE 'ORDRY' THEN
            RETURN v_out;
        WHEN integrity_constraint_violation OR data_exception THEN
            RETURN jsonb_build_object('result', 'bad_payload', 'detail', SQLERRM);
    END;
    RETURN v_out;
END;
$$;

-- The System Admin page: every doc, the dishes waiting for review, areas, terms and releases. With p_rest_ref, `items` holds
-- all of that restaurant's dishes instead, for corrections.
CREATE OR REPLACE FUNCTION public.discovery_admin (p_rest_ref text DEFAULT NULL)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT jsonb_build_object('result', 'ok',
        'enabled', lower(btrim(coalesce((SELECT config_value FROM ordelo_config WHERE config_key = 'DISCOVERY_ENABLED'), ''))) = 'true',
        'docs', (SELECT coalesce(jsonb_agg(to_jsonb(d) ORDER BY d.review IS NULL, d.doc_key), '[]') FROM discovery_doc d),
        'items', (SELECT coalesce(jsonb_agg(to_jsonb(i) - 'fingerprint' ORDER BY i.review IS NULL, i.rest_ref, i.title), '[]') FROM discovery_item i
                  WHERE CASE WHEN p_rest_ref IS NULL THEN i.review IS NOT NULL ELSE i.rest_ref = upper(p_rest_ref) END),
        'areas', (SELECT coalesce(jsonb_agg(to_jsonb(a) || jsonb_build_object('expired', a.expires_at < now()) ORDER BY a.town, a.slug), '[]') FROM discovery_area a),
        'terms', (SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY t.term), '[]') FROM discovery_term t),
        'releases', (SELECT coalesce(jsonb_agg(to_jsonb(r) ORDER BY r.at DESC), '[]') FROM discovery_release r))
$$;

CREATE OR REPLACE FUNCTION public.discovery_doc_history (p_doc_key text)
    RETURNS jsonb
    LANGUAGE sql
    STABLE
    SET search_path = public, pg_temp
    AS $$
    SELECT jsonb_build_object('result', 'ok', 'versions', coalesce(jsonb_agg(to_jsonb(v) - 'doc_key' ORDER BY v.version DESC), '[]'))
    FROM discovery_doc_version v WHERE v.doc_key = p_doc_key
$$;

REVOKE ALL ON FUNCTION public.discovery_doc_error (text, jsonb), public.discovery_public (text, text[], boolean),
    public.discovery_doc_set (text, text, int, text, jsonb, int), public.discovery_item_set (text, text, text[], int, text),
    public.discovery_sync (jsonb, text, text, boolean), public.discovery_admin (text), public.discovery_doc_history (text)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.discovery_doc_error (text, jsonb), public.discovery_public (text, text[], boolean),
    public.discovery_doc_set (text, text, int, text, jsonb, int), public.discovery_item_set (text, text, text[], int, text),
    public.discovery_sync (jsonb, text, text, boolean), public.discovery_admin (text), public.discovery_doc_history (text)
    TO service_role;
