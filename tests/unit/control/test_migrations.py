"""The migration runner: the baseline revision and the ones after it, kept in
`stateous_version`."""

import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, create_engine, inspect, select, text
from sqlalchemy.exc import OperationalError

from stateous import ControlPlane
from stateous.control.store import ForeignDatabase, Store, migrations, tables
from stateous.control.store.migrations import (
    BASELINE,
    VERSION_TABLE,
    head,
    migrate,
    upgrade_from_empty,
)
from stateous.control.store.store import open_engine
from stateous.model.wire import Outcome

from .support import TICKET, sdlc


def sqlite_url(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


def version_of(url: str) -> str | None:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection, opts={"version_table": VERSION_TABLE})
            return context.get_current_revision()
    finally:
        engine.dispose()


def table_names(url: str) -> list[str]:
    engine = create_engine(url)
    try:
        return sorted(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def token_columns(url: str) -> set[str]:
    engine = create_engine(url)
    try:
        return {column["name"] for column in inspect(engine).get_columns("tokens")}
    finally:
        engine.dispose()


def control_plane_ids(url: str) -> list[int]:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            return list(connection.execute(text("SELECT id FROM control_plane")).scalars())
    finally:
        engine.dispose()


SECOND_REVISION = '''"""A test revision: tokens get a note."""

import sqlalchemy as sa
from alembic import op

revision = "9990"
down_revision = "{down}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("tokens") as batch_op:
        batch_op.add_column(sa.Column("note", sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tokens") as batch_op:
        batch_op.drop_column("note")
'''


FAILING_SECOND_REVISION = '''"""A test revision that fails after it changed the schema."""

import sqlalchemy as sa
from alembic import op

revision = "9990"
down_revision = "{down}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("tokens", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("note", sa.String(length=64), nullable=True))
    op.create_table("extra", sa.Column("id", sa.Integer(), primary_key=True))
    op.execute("SELECT * FROM no_such_table")


def downgrade() -> None:
    pass
'''


def with_a_second_revision(
    tmp_path: Path, source: str = SECOND_REVISION, name: str = "migrations"
) -> Path:
    """A copy of the package's migrations, with revision 9990 on top of its newest."""
    copy = tmp_path / name
    shutil.copytree(
        migrations.HERE, copy, ignore=shutil.ignore_patterns("__pycache__", "__init__.py")
    )
    (copy / "versions" / "9990_note.py").write_text(
        source.replace("{down}", head()), encoding="utf-8"
    )
    return copy


def insert_a_token(url: str) -> None:
    engine = open_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tokens (token, state, status, visit, context, entered_at, labels) "
                "VALUES ('T-1', 'coding', 'active', 1, '{}', '2026-10-06 09:00:00', '{}')"
            )
        )
    engine.dispose()


def test_the_baseline_is_the_first_revision_kept_in_its_own_table() -> None:
    assert (BASELINE, VERSION_TABLE) == ("0001", "stateous_version")
    assert head() == "0003"


def test_a_new_database_is_made_at_the_newest_revision(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "s.db")

    Store(url).close()

    assert version_of(url) == head()
    assert table_names(url) == [
        "claims", "control_plane", "holders", "ledger", "lock_queue", "locks", "memory",
        "notices", "quiet_marks", "released_holders", "replicas", "start_keys",
        "stateous_version", "tasks", "timers", "token_labels", "tokens",
    ]  # fmt: skip


def test_a_new_database_has_notices_off(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "s.db")

    Store(url).close()

    engine = create_engine(url)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT notices FROM control_plane")).scalars().all() == [0]
    engine.dispose()


# SQLite cannot reflect an expression index, so the comparison skips `tokens_folded`
# and says so. The next test checks that index. On Postgres the comparison sees it.
@pytest.mark.filterwarnings("ignore:Skipped unsupported reflection of expression-based index")
@pytest.mark.filterwarnings("ignore:autogenerate skipping metadata-specified expression-based")
def test_the_migrations_build_exactly_the_tables_the_code_declares(tmp_path: Path) -> None:
    engine = create_engine(sqlite_url(tmp_path / "m.db"))

    upgrade_from_empty(engine)
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"version_table": VERSION_TABLE, "compare_server_default": True}
        )
        differences = compare_metadata(context, tables.Base.metadata)
    engine.dispose()

    assert differences == []


def test_the_migrations_build_the_index_that_compares_token_ids_without_case(
    tmp_path: Path,
) -> None:
    engine = create_engine(sqlite_url(tmp_path / "m.db"))

    upgrade_from_empty(engine)
    with engine.connect() as connection:
        sql = connection.scalar(
            text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'tokens_folded'")
        )
    engine.dispose()

    assert sql is not None
    assert "lower(token)" in sql.replace('"', "")
    assert sql.startswith("CREATE UNIQUE INDEX")  # two ids that differ only in case: refused


def test_both_ways_to_make_a_database_give_it_one_control_plane_row(tmp_path: Path) -> None:
    made = sqlite_url(tmp_path / "made.db")
    Store(made).close()
    Store(made).close()
    migrated = sqlite_url(tmp_path / "migrated.db")
    engine = create_engine(migrated)
    upgrade_from_empty(engine)
    engine.dispose()

    assert control_plane_ids(made) == [1]
    assert control_plane_ids(migrated) == [1]


def test_a_database_behind_the_newest_revision_is_upgraded_keeping_its_rows(
    tmp_path: Path,
) -> None:
    url = sqlite_url(tmp_path / "behind.db")
    Store(url).close()
    insert_a_token(url)
    engine = open_engine(url)

    migrate(engine, script_location=with_a_second_revision(tmp_path))
    engine.dispose()

    assert version_of(url) == "9990"
    assert "note" in token_columns(url)
    engine = create_engine(url)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT token FROM tokens")).scalars().all() == ["T-1"]
    engine.dispose()


@pytest.mark.filterwarnings("ignore:Skipped unsupported reflection of expression-based index")
def test_a_failed_upgrade_leaves_the_database_as_it_was_and_can_be_tried_again(
    tmp_path: Path,
) -> None:
    url = sqlite_url(tmp_path / "failing.db")
    Store(url).close()
    insert_a_token(url)
    before = table_names(url)
    engine = open_engine(url)

    with pytest.raises(OperationalError, match="no_such_table"):
        migrate(engine, script_location=with_a_second_revision(tmp_path, FAILING_SECOND_REVISION))

    assert version_of(url) == head()
    assert table_names(url) == before
    assert "note" not in token_columns(url)
    migrate(engine, script_location=with_a_second_revision(tmp_path, name="fixed"))
    engine.dispose()
    assert version_of(url) == "9990"


def test_a_database_at_a_revision_this_version_does_not_know_is_refused_untouched(
    tmp_path: Path,
) -> None:
    url = sqlite_url(tmp_path / "ahead.db")
    Store(url).close()
    engine = open_engine(url)
    migrate(engine, script_location=with_a_second_revision(tmp_path))
    engine.dispose()

    with pytest.raises(ForeignDatabase, match="another version of Stateous"):
        Store(url)

    assert version_of(url) == "9990"


def test_a_database_with_our_tables_but_no_version_is_refused_untouched(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "foreign.db")
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE tokens (token VARCHAR(256) PRIMARY KEY)"))
    engine.dispose()

    with pytest.raises(ForeignDatabase, match="no version"):
        Store(url)

    assert table_names(url) == ["tokens"]


def test_a_database_that_lost_a_table_is_refused(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "broken.db")
    Store(url).close()
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE memory"))
    engine.dispose()

    with pytest.raises(ForeignDatabase, match="memory"):
        Store(url)


def test_a_new_database_that_fails_to_be_stamped_is_left_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = sqlite_url(tmp_path / "unstamped.db")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the disk is full")

    monkeypatch.setattr(MigrationContext, "stamp", fail)

    with pytest.raises(RuntimeError, match="the disk is full"):
        Store(url)

    assert table_names(url) == []


def test_another_apps_alembic_version_is_not_read_or_written(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "shared.db")
    other = create_engine(url)
    with other.begin() as connection:
        connection.execute(
            text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        )
        connection.execute(text("INSERT INTO alembic_version VALUES ('a1b2c3d4e5f6')"))
    other.dispose()

    Store(url).close()
    Store(url).close()

    assert version_of(url) == head()
    engine = create_engine(url)
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    engine.dispose()
    assert rows == ["a1b2c3d4e5f6"]


def test_opening_a_database_twice_changes_nothing(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "twice.db")
    Store(url).close()
    before = table_names(url)

    Store(url).close()

    assert table_names(url) == before
    assert version_of(url) == head()


def sqlite_sql(url: str, table: str) -> str:
    engine = create_engine(url)
    with engine.connect() as connection:
        sql = connection.scalar(
            text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :t"), {"t": table}
        )
    engine.dispose()
    return str(sql)


@pytest.mark.filterwarnings("ignore:Skipped unsupported reflection of expression-based index")
def test_0002_never_gives_a_deleted_tasks_id_again_and_keeps_the_tasks(tmp_path: Path) -> None:
    """On SQLite a table without AUTOINCREMENT gives the id of its last row again once
    that row is deleted. A purge deletes tasks; a new task must not take the id of a
    purged one, whose supervisor can still report on it."""
    url = sqlite_url(tmp_path / "old.db")
    engine = create_engine(url)
    upgrade_from_empty(engine, revision=BASELINE)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tasks (id, token, state, visit, status, attempt, queued_at) "
                "VALUES (7, 'T-1', 'coding', 1, 'done', 1, '2026-10-06 09:00:00')"
            )
        )
    assert "AUTOINCREMENT" not in sqlite_sql(url, "tasks")

    migrate(engine)
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM tasks WHERE id = 7"))
        connection.execute(
            text(
                "INSERT INTO tasks (token, state, visit, status, attempt, queued_at) "
                "VALUES ('T-2', 'coding', 1, 'queued', 0, '2026-10-06 09:00:00')"
            )
        )
        ids = connection.execute(text("SELECT id FROM tasks")).scalars().all()
        indexes = connection.execute(text("PRAGMA index_list('tasks')")).all()
    engine.dispose()

    assert version_of(url) == head()
    assert "AUTOINCREMENT" in sqlite_sql(url, "tasks")
    assert ids == [8]
    assert "tasks_queue" in {row[1] for row in indexes}


def test_a_new_sqlite_database_never_gives_a_deleted_tasks_id_again(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "new.db")
    Store(url).close()

    assert "AUTOINCREMENT" in sqlite_sql(url, "tasks")


def test_0002_can_be_undone_on_sqlite(tmp_path: Path) -> None:
    from alembic import command

    url = sqlite_url(tmp_path / "down.db")
    engine = create_engine(url)
    upgrade_from_empty(engine, revision="0002")
    with engine.begin() as connection:
        command.downgrade(
            migrations._config(migrations.HERE, connection),  # pyright: ignore[reportPrivateUsage]
            BASELINE,
        )
    engine.dispose()

    assert version_of(url) == BASELINE
    assert "AUTOINCREMENT" not in sqlite_sql(url, "tasks")


def insert_old_task(
    connection: Connection, token: str, status: str, attempt: int, claimed_by: str | None
) -> None:
    connection.execute(
        text(
            "INSERT INTO tasks (token, state, visit, status, attempt, claimed_by, queued_at) "
            "VALUES (:token, 'coding', 1, :status, :attempt, :by, '2026-12-01 09:00:00')"
        ),
        {"token": token, "status": status, "attempt": attempt, "by": claimed_by},
    )


def task_rows(url: str) -> dict[str, Any]:
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            rows = connection.execute(text("SELECT * FROM tasks")).mappings().all()
        return {row["token"]: dict(row) for row in rows}
    finally:
        engine.dispose()


NEW_TABLES = {"holders", "quiet_marks", "locks", "lock_queue", "released_holders"}


def test_0003_adds_the_columns_and_tables_and_keeps_the_tasks(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "old.db")
    engine = create_engine(url)
    upgrade_from_empty(engine, revision="0002")
    with engine.begin() as connection:
        insert_old_task(connection, "T-queued", "queued", 2, None)
        insert_old_task(connection, "T-claimed", "claimed", 2, "w-1")
        insert_old_task(connection, "T-waiting", "waiting", 1, "w-1")
        insert_old_task(connection, "T-done", "done", 1, "w-1")

    migrate(engine)
    engine.dispose()

    rows = task_rows(url)
    assert version_of(url) == "0003" == head()
    assert len(rows) == 4
    assert rows["T-claimed"]["holder"] == rows["T-claimed"]["claimed_by"] == "w-1"
    assert rows["T-claimed"]["failures"] == 1
    assert rows["T-waiting"]["failures"] == 0
    assert rows["T-queued"]["failures"] == 2
    assert rows["T-queued"]["holder"] is None
    assert rows["T-done"]["failures"] == 1
    for row in rows.values():
        assert row["kind"] == "state"
        assert row["claimed_at"] is None
        assert row["reserved_for"] is None
        assert row["event"] is None
        assert row["payload"] is None
    assert set(table_names(url)) >= NEW_TABLES
    engine = create_engine(url)
    with engine.connect() as connection:
        for table in NEW_TABLES:
            assert connection.scalar(text(f"SELECT count(*) FROM {table}")) == 0
    engine.dispose()


def test_0003_copies_a_supervisor_name_that_is_not_a_holder_id_into_holder(
    tmp_path: Path,
) -> None:
    url = sqlite_url(tmp_path / "old.db")
    engine = create_engine(url)
    upgrade_from_empty(engine, revision="0002")
    long_name = "n" * 200
    with engine.begin() as connection:
        insert_old_task(connection, "T-1", "claimed", 1, "my laptop")
        insert_old_task(connection, "T-2", "claimed", 1, long_name)

    migrate(engine)
    engine.dispose()

    rows = task_rows(url)
    assert rows["T-1"]["holder"] == "my laptop"
    assert rows["T-2"]["holder"] == long_name


def test_0003_keeps_the_holder_of_a_done_task(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "old.db")
    engine = create_engine(url)
    upgrade_from_empty(engine, revision="0002")
    with engine.begin() as connection:
        insert_old_task(connection, "T-done", "done", 1, "w-1")
        insert_old_task(connection, "T-never", "queued", 0, None)

    migrate(engine)
    engine.dispose()

    rows = task_rows(url)
    assert rows["T-done"]["holder"] == "w-1"
    assert rows["T-never"]["holder"] is None


def test_0003_cannot_be_downgraded(tmp_path: Path) -> None:
    from alembic import command

    url = sqlite_url(tmp_path / "up.db")
    engine = create_engine(url)
    upgrade_from_empty(engine)
    with engine.begin() as connection, pytest.raises(NotImplementedError, match="one-way"):
        command.downgrade(
            migrations._config(migrations.HERE, connection),  # pyright: ignore[reportPrivateUsage]
            "0002",
        )
    engine.dispose()

    assert set(table_names(url)) >= NEW_TABLES
    assert version_of(url) == "0003"


def test_purging_a_token_removes_its_marks_queue_rows_and_lock_row(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "p.db")
    store = Store(url)
    when = datetime(2026, 12, 1, 9, 0, 0)
    with store.transaction(when) as tx:
        session = tx._session  # pyright: ignore[reportPrivateUsage]
        for token in ("T-1", "T-2"):
            session.add(tables.QuietMark(holder="h", token=token, since=when))
            session.add(tables.LockWait(scope="", name="n", key=f"k-{token}", token=token, at=when))
            session.add(tables.Lock(scope="", name="n", key=f"k-{token}", token=token, since=when))
        tx.purge(["T-1"], family="T-1")

    with store.transaction(when) as tx:
        session = tx._session  # pyright: ignore[reportPrivateUsage]
        marks = session.scalars(select(tables.QuietMark.token)).all()
        waits = session.scalars(select(tables.LockWait.token)).all()
        locks = session.scalars(select(tables.Lock.token)).all()
    store.close()

    assert marks == waits == locks == ["T-2"]


def test_a_task_claimed_before_0003_is_reported_after_it(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path / "live.db")
    engine = create_engine(url)
    upgrade_from_empty(engine, revision="0002")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tokens (token, state, status, visit, context, entered_at, labels) "
                "VALUES ('T-1', 'coding', 'active', 1, :context, '2026-12-01 09:00:00', '{}')"
            ),
            {"context": json.dumps(TICKET)},
        )
        insert_old_task(connection, "T-1", "claimed", 1, "w-1")
        connection.execute(
            text("UPDATE tasks SET lease_until = '2999-01-01 00:00:00' WHERE token = 'T-1'")
        )
    engine.dispose()

    with ControlPlane(sdlc(), database=url, migrate=True) as plane:
        task = task_rows(url)["T-1"]
        assert task["failures"] == 0 and task["holder"] == "w-1"
        plane.report(task["id"], Outcome(kind="event", event="done"), supervisor="w-1", attempt=1)

    engine = create_engine(url)
    with engine.connect() as connection:
        statuses = connection.execute(text("SELECT state, status FROM tasks ORDER BY id")).all()
    engine.dispose()
    assert [tuple(row) for row in statuses] == [("coding", "done"), ("testing", "queued")]
    with ControlPlane(sdlc(), database=url) as plane:
        assert plane.get("T-1").state == "testing"
