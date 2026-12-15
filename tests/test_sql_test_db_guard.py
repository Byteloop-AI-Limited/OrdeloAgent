"""The SQL suite drops schemas, so its URI guard must judge the parameters libpq really uses (branch review 12 Dec).
No database connection is made here."""

import pytest

from tests.sql.conftest import _assert_local


@pytest.mark.parametrize("uri", [
    "postgresql://postgres@localhost:5544/postgres",
    "postgresql://postgres@127.0.0.1:5544/postgres",
    "host=localhost port=5544 dbname=postgres user=postgres",
])
def test_disposable_cluster_accepted(uri, monkeypatch):
    monkeypatch.delenv("PGTEST_PORT", raising=False)
    _assert_local(uri)


@pytest.mark.parametrize("uri", [
    "postgresql://postgres@localhost:5544/postgres?host=db.example.com",   # query host overrides the authority
    "postgresql://postgres@localhost:5544/postgres?port=5432",            # query port overrides the authority
    "postgresql://postgres@localhost,remote:5544,5544/postgres",          # host list
    "postgresql://postgres@localhost:5544/postgres?hostaddr=10.0.0.1",
    "postgresql://postgres@localhost:5544/postgres?service=prod",
    "postgresql://postgres@localhost:5432/postgres",
    "postgresql://postgres@localhost/postgres",                            # no explicit port
])
def test_ambiguous_or_everyday_targets_refused(uri, monkeypatch):
    monkeypatch.delenv("PGTEST_PORT", raising=False)
    with pytest.raises(RuntimeError):
        _assert_local(uri)


def test_pgtest_port_cannot_name_5432(monkeypatch):
    monkeypatch.setenv("PGTEST_PORT", "5432")
    with pytest.raises(RuntimeError):
        _assert_local("postgresql://postgres@localhost:5432/postgres")
