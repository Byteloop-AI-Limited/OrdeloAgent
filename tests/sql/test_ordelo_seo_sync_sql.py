"""The ordelo-seo skill's `sync` command against the isolated Postgres: a dry run writes nothing, apply writes once, a repeat writes nothing."""

import json

import pytest

from tests.skills.test_ordelo_seo import entry, inp_for, menu, page_copy, profile, seo, terms

from .conftest import URI


@pytest.fixture
def sd(db):
    db.execute("TRUNCATE discovery_doc_version, discovery_doc, discovery_item, discovery_area, discovery_term, discovery_release")
    return db


@pytest.fixture
def skill_data(tmp_path):
    saved, data = tmp_path / "menus", tmp_path / "data"
    (data / "items").mkdir(parents=True)
    saved.mkdir()
    (saved / "chai.json").write_text(json.dumps(menu(*[(t, "Mains") for t in "ABC"])))
    (data / "terms.json").write_text(json.dumps(terms()))
    (data / "items/CHAI.json").write_text(json.dumps(
        {"rest_ref": "CHAI", "items": [entry(t, ["food/dosa"], inp=inp_for(t)) for t in "ABC"]}))
    (data / "restaurants.json").write_text(json.dumps({"CHAI": profile()}))
    (data / "pages.json").write_text(json.dumps({"page/orpington/food/dosa": page_copy()}))
    return ["--data", str(data), "sync", "--from", str(saved)]


def counts(db):
    return [db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("discovery_term", "discovery_item", "discovery_doc")]


def last_json(out):
    return json.loads(out[out.index("{"):])


def test_sync_dry_run_writes_nothing_apply_writes_once_and_repeat_writes_nothing(sd, skill_data, monkeypatch, capsys):
    monkeypatch.setenv("ORDELO_SEO_DB_URI", URI)
    assert seo.main(skill_data) == 0
    out = capsys.readouterr().out
    assert "database: local" in out and "DRY RUN" in out and last_json(out)["items"] == 3
    assert counts(sd) == [0, 0, 0]

    assert seo.main([*skill_data, "--apply"]) == 0
    first = last_json(capsys.readouterr().out)
    assert (first["terms"], first["items"], first["drafts"]) == (4, 3, 2) and counts(sd) == [4, 3, 2]

    assert seo.main([*skill_data, "--apply"]) == 0
    again = last_json(capsys.readouterr().out)
    assert (again["terms"], again["items"], again["drafts"], again["stale"]) == (0, 0, 0, 0)


def test_initial_release_publishes_once(sd, skill_data, monkeypatch, capsys):
    monkeypatch.setenv("ORDELO_SEO_DB_URI", URI)
    assert seo.main([*skill_data, "--apply", "--initial", "launch"]) == 0
    assert last_json(capsys.readouterr().out)["published"] == 2
    assert seo.main([*skill_data, "--apply", "--initial", "launch"]) == 2  # already_released
    assert "already_released" in capsys.readouterr().out
    assert sd.execute("SELECT count(*) FROM discovery_doc WHERE published_version = 1").fetchone()[0] == 2
