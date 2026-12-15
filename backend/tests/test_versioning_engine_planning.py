"""The versioned store's engine has each run of a statement planned for its values
(``db._planning_args``): Postgres never settles on a generic plan for it, which takes every graph
of a partition for their average. The integration suite checks it on a live connection
(``test_batch_statements_bounded``)."""
from backend.app.services.versioning import config, db

URL = "postgresql+asyncpg://u:p@localhost:5432/d"
CUSTOM = {"server_settings": {"plan_cache_mode": "force_custom_plan"}}


def test_a_direct_connection_plans_every_run_for_its_values(monkeypatch):
    monkeypatch.delenv("DB_POOLER_MODE", raising=False)
    assert db._planning_args(URL) == CUSTOM
    monkeypatch.setenv("DB_POOLER_MODE", "session")       # a server connection of its own
    assert db._planning_args(URL) == CUSTOM


def test_behind_a_transaction_pooler_no_statement_is_kept_and_no_setting_is_sent(monkeypatch):
    for mode in ("transaction", "statement", "TRANSACTION"):
        monkeypatch.setenv("DB_POOLER_MODE", mode)
        assert db._planning_args(URL) == {"statement_cache_size": 0}


def test_auto_leaves_the_plans_to_postgres(monkeypatch):
    monkeypatch.delenv("DB_POOLER_MODE", raising=False)
    monkeypatch.setattr(config, "PLAN_CACHE_MODE", "auto")
    assert db._planning_args(URL) == {}
    monkeypatch.setattr(config, "PLAN_CACHE_MODE", "anything else")
    assert db._planning_args(URL) == CUSTOM


def test_another_driver_is_sent_nothing(monkeypatch):
    monkeypatch.delenv("DB_POOLER_MODE", raising=False)
    assert db._planning_args("postgresql+psycopg://u:p@localhost:5432/d") == {}
