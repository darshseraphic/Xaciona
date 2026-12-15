from __future__ import annotations

import sys
from collections import namedtuple
from types import SimpleNamespace

import pytest

from app.database.backends.postgresql import (
    PostgreSQLBackend,
    PostgreSQLConnection,
    PostgreSQLCursor,
    PostgreSQLRow,
    _translate_many_query,
    _translate_query,
    _translate_sqlite_compatibility,
    _is_insert_returning_id,
)
from app.database.config import load_database_settings
from app.database.contracts import DatabaseBackend, DatabaseConnection, DatabaseCursor, DatabaseRow
from app.database.errors import (
    DatabaseConfigurationError,
    DatabaseConnectionError,
    DatabaseInitializationError,
    DatabaseIntegrityError,
    DatabaseOperationalError,
    DatabaseTransactionError,
    normalize_database_error,
)


Column = namedtuple("Column", "name")


class FakeDriverError(Exception):
    pass


class FakeIntegrityError(FakeDriverError):
    pass


class FakeOperationalError(FakeDriverError):
    pass


class FakeConnectionException(FakeOperationalError):
    pass


class FakeProgrammingError(FakeDriverError):
    pass


class FakeTransactionRollback(FakeOperationalError):
    pass


class FakeCursor:
    def __init__(self, results=(), description=(), rowcount=0):
        self.results = list(results)
        self.description = tuple(description)
        self.rowcount = rowcount
        self.executed = []
        self.executemany_call = None
        self.script_call = None

    def execute(self, sql, parameters=None, **kwargs):
        self.executed.append((sql, parameters, kwargs))
        if sql == "SELECT current_schema()":
            self.description = (Column("current_schema"),)
            self.results = [("xaciona",)]
        elif sql == "SELECT 1":
            self.description = (Column("?column?"),)
            self.results = [(1,)]
        elif "information_schema.columns" in sql:
            self.description = (Column("column_name"),)
            self.results = [("id",), ("display_name",)]
        self.rowcount = len(self.results)
        self.script_call = (sql, kwargs) if "prepare" in kwargs else self.script_call
        return self

    def executemany(self, sql, parameters):
        self.executemany_call = (sql, list(parameters))
        self.rowcount = len(self.executemany_call[1])
        return self

    def fetchone(self):
        return self.results.pop(0) if self.results else None

    def fetchall(self):
        results, self.results = self.results, []
        return results


class FakeRawConnection:
    def __init__(self, cursors=None):
        self.cursors = list(cursors or [FakeCursor()])
        self.calls = []
        self.closed = False
        self.committed = 0
        self.rolled_back = 0

    def cursor(self):
        cursor = self.cursors.pop(0) if len(self.cursors) > 1 else self.cursors[0]
        return cursor

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rolled_back += 1

    def close(self):
        self.closed = True


class FakeDriver:
    Error = FakeDriverError
    IntegrityError = FakeIntegrityError
    OperationalError = FakeOperationalError
    ProgrammingError = FakeProgrammingError
    InterfaceError = FakeDriverError
    errors = SimpleNamespace(
        TransactionRollback=FakeTransactionRollback,
        ConnectionException=FakeConnectionException,
    )

    def __init__(self, raw_connection=None, connect_error=None):
        self.raw_connection = raw_connection or FakeRawConnection()
        self.connect_error = connect_error
        self.connect_kwargs = None
        self.pool_instances = []

    def connect(self, **kwargs):
        self.connect_kwargs = kwargs
        if self.connect_error is not None:
            raise self.connect_error
        return self.raw_connection


def _fake_pool_module(driver):
    class FakeConnectionPool:
        def __init__(self, conninfo="", **kwargs):
            self.conninfo = conninfo
            self.options = kwargs
            self.raw_connection = driver.connect(**kwargs["kwargs"])
            self.opened = False
            self.closed = False
            self.checkouts = 0
            self.returns = 0
            self.open_args = None
            driver.pool_instances.append(self)

        @staticmethod
        def check_connection(connection):
            return None

        def open(self, *, wait=False, timeout=30.0):
            self.open_args = (wait, timeout)
            self.opened = True

        def getconn(self, *, timeout=None):
            if not self.opened or self.closed:
                raise FakeOperationalError("pool unavailable")
            self.checkouts += 1
            return self.raw_connection

        def putconn(self, connection):
            assert connection is self.raw_connection
            self.returns += 1

        def close(self, *, timeout=5.0):
            self.closed = True
            self.raw_connection.close()

    return SimpleNamespace(ConnectionPool=FakeConnectionPool)


@pytest.fixture
def fake_driver(monkeypatch):
    import app.database.backends.postgresql as pg_module

    driver = FakeDriver()
    monkeypatch.setitem(sys.modules, "psycopg", driver)
    monkeypatch.setitem(sys.modules, "psycopg_pool", _fake_pool_module(driver))
    monkeypatch.setattr(pg_module, "_DRIVER", None)
    monkeypatch.setattr(pg_module, "_DRIVER_ERRORS_REGISTERED", False)
    yield driver
    for pool in driver.pool_instances:
        if not pool.closed:
            pool.close()
    monkeypatch.setattr(pg_module, "_DRIVER", None)
    monkeypatch.setattr(pg_module, "_DRIVER_ERRORS_REGISTERED", False)


def _settings(tmp_path, **overrides):
    values = {
        "XACIONA_DB_BACKEND": "postgresql",
        "XACIONA_DB_HOST": "127.0.0.1",
        "XACIONA_DB_PORT": "5432",
        "XACIONA_DB_NAME": "xaciona",
        "XACIONA_DB_USER": "xaciona_app",
        "XACIONA_DB_PASSWORD": "test-password",
        "XACIONA_DB_SSL_MODE": "verify-full",
        "XACIONACHAT_DATA": str(tmp_path),
    }
    values.update(overrides)
    return load_database_settings(values)


def test_postgresql_backend_satisfies_shared_backend_contract(tmp_path):
    backend = PostgreSQLBackend(_settings(tmp_path))
    assert isinstance(backend, DatabaseBackend)
    assert backend.name == "postgresql"


def test_backend_rejects_wrong_backend_settings(tmp_path):
    settings = load_database_settings({"XACIONACHAT_DATA": str(tmp_path)})
    with pytest.raises(ValueError, match="requires PostgreSQL"):
        PostgreSQLBackend(settings)


def test_backend_requires_explicit_host_and_user(tmp_path):
    with pytest.raises(DatabaseConfigurationError, match="DATABASE_HOST"):
        PostgreSQLBackend(_settings(tmp_path, XACIONA_DB_HOST=""))
    with pytest.raises(DatabaseConfigurationError, match="DATABASE_USER"):
        PostgreSQLBackend(_settings(tmp_path, XACIONA_DB_USER=""))


def test_driver_connection_uses_keyword_parameters_and_fixed_application_search_path(
    tmp_path, fake_driver
):
    backend = PostgreSQLBackend(_settings(tmp_path))
    connection = backend.connect()
    assert isinstance(connection, PostgreSQLConnection)
    assert fake_driver.connect_kwargs == {
        "host": "127.0.0.1",
        "port": 5432,
        "dbname": "xaciona",
        "user": "xaciona_app",
        "password": "test-password",
        "connect_timeout": 10,
        "application_name": "xaciona",
        "options": "-c search_path=xaciona",
        "sslmode": "verify-full",
    }
    connection.close()
    pool = fake_driver.pool_instances[-1]
    assert pool.returns == 1
    assert fake_driver.raw_connection.closed is False
    assert pool.options["min_size"] == 2
    assert pool.options["max_size"] == 10
    assert pool.options["timeout"] == 10.0
    assert pool.options["max_waiting"] == 20
    assert pool.open_args == (True, 10.0)


def test_empty_ssl_mode_is_omitted_so_libpq_uses_its_default(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path, XACIONA_DB_SSL_MODE=""))
    connection = backend.connect()
    assert "sslmode" not in fake_driver.connect_kwargs
    connection.close()


def test_pool_checkout_failure_is_normalized_and_does_not_expose_password(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    pool = backend._get_pool()

    def fail_checkout(*, timeout=None):
        raise FakeOperationalError("pool is saturated")

    pool.getconn = fail_checkout
    with pytest.raises(DatabaseConnectionError) as captured:
        backend.connect()
    assert isinstance(captured.value.original, FakeOperationalError)
    assert "test-password" not in str(captured.value)


def test_postgresql_connection_release_callback_runs_once():
    raw = FakeRawConnection()
    returned = []
    connection = PostgreSQLConnection(raw, release_callback=returned.append)
    connection.close()
    connection.close()
    assert returned == [raw]
    assert raw.closed is False


def test_connection_failure_is_normalized_without_exposing_password(tmp_path, monkeypatch):
    import app.database.backends.postgresql as pg_module

    driver = FakeDriver(connect_error=FakeOperationalError("connection refused"))
    monkeypatch.setitem(sys.modules, "psycopg", driver)
    monkeypatch.setitem(sys.modules, "psycopg_pool", _fake_pool_module(driver))
    monkeypatch.setattr(pg_module, "_DRIVER", None)
    monkeypatch.setattr(pg_module, "_DRIVER_ERRORS_REGISTERED", False)
    backend = PostgreSQLBackend(_settings(tmp_path))

    with pytest.raises(DatabaseConnectionError) as captured:
        backend.connect()

    assert isinstance(captured.value.original, FakeOperationalError)
    assert "test-password" not in str(captured.value)


def test_qmark_translation_preserves_quoted_literals_comments_and_dollar_bodies():
    sql = (
        "SELECT ? AS value, '?' AS literal, \"?\" AS identifier, $$?%$$ AS body "
        "-- ?% comment\n/* nested /* ? */ comment */ WHERE label LIKE '%done%' AND payload ?? 'key'"
    )

    translated, parameters = _translate_query(sql, (7,))

    assert translated == (
        "SELECT %s AS value, '?' AS literal, \"?\" AS identifier, $$?%%$$ AS body "
        "-- ?%% comment\n/* nested /* ? */ comment */ WHERE label LIKE '%%done%%' AND payload ? 'key'"
    )
    assert parameters == (7,)


def test_qmark_translation_handles_escaped_string_literals_and_checks_parameter_count():
    translated, parameters = _translate_query("SELECT E'it\\'s ?' AS note, ? AS value", (12,))
    assert translated == "SELECT E'it\\'s ?' AS note, %s AS value"
    assert parameters == (12,)

    with pytest.raises(ValueError, match="contains 2 positional placeholders"):
        _translate_query("SELECT ? + ?", (1,))

    with pytest.raises(ValueError, match="contains 1 positional placeholders"):
        _translate_query("SELECT ?", ())


def test_query_without_bind_parameters_keeps_literal_percent_signs():
    sql, parameters = _translate_query("SELECT '100%' AS percentage", ())
    assert sql == "SELECT '100%' AS percentage"
    assert parameters is None

    escaped_sql, _ = _translate_query("SELECT E'\\%' AS escaped_percent", ())
    assert escaped_sql == "SELECT E'\\%' AS escaped_percent"


def test_named_psycopg_parameters_are_supported_and_literal_percents_are_escaped():
    sql, parameters = _translate_query(
        "SELECT %(value)s WHERE label LIKE '100%' AND state='ready'",
        {"value": 3},
    )
    assert sql == "SELECT %(value)s WHERE label LIKE '100%%' AND state='ready'"
    assert parameters == {"value": 3}


def test_execute_returns_contract_cursor_with_named_and_positional_row_access():
    raw_cursor = FakeCursor(
        results=[(41, "Sample User")],
        description=(Column("id"), Column("display_name")),
        rowcount=1,
    )
    connection = PostgreSQLConnection(FakeRawConnection([raw_cursor]))

    cursor = connection.execute("SELECT id, display_name FROM users WHERE id=?", (41,))

    assert isinstance(cursor, DatabaseCursor)
    assert raw_cursor.executed[0][0] == "SELECT id, display_name FROM users WHERE id=%s"
    assert raw_cursor.executed[0][1] == (41,)
    row = cursor.fetchone()
    assert isinstance(row, DatabaseRow)
    assert isinstance(row, PostgreSQLRow)
    assert row[0] == 41
    assert row["id"] == 41
    assert row[1] == "Sample User"
    assert row["display_name"] == "Sample User"
    assert row.keys() == ("id", "display_name")
    assert cursor.rowcount == 1
    assert cursor.lastrowid is None
    assert cursor.fetchone() is None


def test_postgresql_row_uses_first_duplicate_column_name_and_rejects_unknown_names():
    row = PostgreSQLRow(("id", "id"), (10, 20))
    assert row["id"] == 10
    assert row[1] == 20
    with pytest.raises(KeyError):
        _ = row["missing"]


def test_fetchall_returns_contract_rows():
    raw_cursor = FakeCursor(
        results=[(1,), (2,)], description=(Column("id"),), rowcount=2
    )
    cursor = PostgreSQLCursor(raw_cursor)
    rows = cursor.fetchall()
    assert [row["id"] for row in rows] == [1, 2]
    assert all(isinstance(row, DatabaseRow) for row in rows)


def test_cursor_iteration_matches_sqlite_cursor_semantics():
    raw_cursor = FakeCursor(
        results=[(1,), (2,)], description=(Column("id"),), rowcount=2
    )
    cursor = PostgreSQLCursor(raw_cursor)

    assert [row["id"] for row in cursor] == [1, 2]
    assert cursor.fetchone() is None


def test_cursor_iteration_includes_prefetched_returning_row_once():
    raw_cursor = FakeCursor(
        results=[(41,), (42,)], description=(Column("id"),), rowcount=2
    )
    cursor = PostgreSQLCursor(raw_cursor, lastrowid_from_returning=True)

    assert cursor.lastrowid == 41
    assert [row["id"] for row in cursor] == [41, 42]
    assert cursor.fetchone() is None


def test_executemany_translates_positional_placeholders_once_for_all_parameter_sets():
    raw_cursor = FakeCursor()
    connection = PostgreSQLConnection(FakeRawConnection([raw_cursor]))

    cursor = connection.executemany(
        "INSERT INTO audit_items (event_name, event_id) VALUES (?, ?)",
        (("login", 1), ("logout", 2)),
    )

    assert raw_cursor.executemany_call == (
        "INSERT INTO audit_items (event_name, event_id) VALUES (%s, %s)",
        [("login", 1), ("logout", 2)],
    )
    assert cursor.rowcount == 2


def test_executemany_supports_named_parameter_mappings():
    raw_cursor = FakeCursor()
    connection = PostgreSQLConnection(FakeRawConnection([raw_cursor]))

    connection.executemany(
        "INSERT INTO audit_items (event_name, event_id) VALUES (%(name)s, %(id)s)",
        ({"name": "login", "id": 1}, {"name": "logout", "id": 2}),
    )

    assert raw_cursor.executemany_call == (
        "INSERT INTO audit_items (event_name, event_id) VALUES (%(name)s, %(id)s)",
        [{"name": "login", "id": 1}, {"name": "logout", "id": 2}],
    )


def test_backend_transaction_commits_and_closes_after_success(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    with backend.transaction() as connection:
        assert isinstance(connection, DatabaseConnection)
    assert fake_driver.raw_connection.committed == 1
    assert fake_driver.raw_connection.rolled_back == 0
    assert fake_driver.pool_instances[-1].returns == 1
    assert fake_driver.raw_connection.closed is False


def test_backend_transaction_rolls_back_and_closes_after_failure(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    with pytest.raises(RuntimeError, match="abort transaction"):
        with backend.transaction():
            raise RuntimeError("abort transaction")
    assert fake_driver.raw_connection.committed == 0
    assert fake_driver.raw_connection.rolled_back == 1
    assert fake_driver.pool_instances[-1].returns == 1
    assert fake_driver.raw_connection.closed is False


def test_prepare_database_checks_managed_schema_search_path(tmp_path):
    backend = PostgreSQLBackend(_settings(tmp_path))
    raw_cursor = FakeCursor()
    connection = PostgreSQLConnection(FakeRawConnection([raw_cursor]))
    backend.prepare_database(connection)
    assert raw_cursor.executed[0][0] == "SELECT current_schema()"


def test_execute_schema_script_uses_driver_simple_query_path():
    raw_cursor = FakeCursor()
    connection = PostgreSQLConnection(FakeRawConnection([raw_cursor]))
    connection.execute_script("CREATE TABLE xaciona.sample (id bigint);")
    assert raw_cursor.script_call == (
        "CREATE TABLE xaciona.sample (id bigint);",
        {"prepare": False},
    )


def test_execute_schema_script_rejects_empty_or_wrong_connection():
    backend = PostgreSQLBackend(_settings(__import__("pathlib").Path(".")))
    with pytest.raises(ValueError, match="non-empty"):
        backend.execute_schema_script(object(), " ")
    with pytest.raises(TypeError, match="PostgreSQLConnection"):
        backend.execute_schema_script(object(), "SELECT 1")


def test_table_columns_queries_information_schema_with_bound_identifier(tmp_path):
    backend = PostgreSQLBackend(_settings(tmp_path))
    raw_cursor = FakeCursor()
    connection = PostgreSQLConnection(FakeRawConnection([raw_cursor]))
    assert backend.table_columns(connection, "users") == frozenset({"id", "display_name"})
    assert raw_cursor.executed[0][1] == ("users",)
    with pytest.raises(ValueError, match="Invalid database table identifier"):
        backend.table_columns(connection, "users; DROP TABLE users")


def test_runtime_schema_initialization_is_read_only_and_migration_status_is_migrator_only(tmp_path, monkeypatch):
    backend = PostgreSQLBackend(_settings(tmp_path))
    validated = []
    monkeypatch.setattr(backend, "validate_application_schema", lambda connection: validated.append(connection))

    runtime_connection = object()
    assert backend.initialize_schema(runtime_connection) is None
    assert validated == [runtime_connection]

    with pytest.raises(DatabaseInitializationError, match="xaciona_migrator"):
        backend.migration_status(object())


def test_health_check_returns_true_for_a_successful_select_one(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    assert backend.health_check() is True
    assert fake_driver.pool_instances[-1].returns == 1
    assert fake_driver.raw_connection.closed is False
    # SELECT 1 opens a transaction; health_check must end it before returning
    # the pooled connection, rather than relying on the pool reset warning.
    assert fake_driver.raw_connection.rolled_back == 1


def test_health_check_rolls_back_when_probe_query_fails(tmp_path, fake_driver):
    class FailingCursor(FakeCursor):
        def execute(self, sql, parameters=None, **kwargs):
            raise FakeOperationalError("health probe failed")

    fake_driver.raw_connection.cursors = [FailingCursor()]
    backend = PostgreSQLBackend(_settings(tmp_path))

    assert backend.health_check() is False
    assert fake_driver.raw_connection.rolled_back == 1
    assert fake_driver.pool_instances[-1].returns == 1


def test_health_check_fails_if_read_transaction_cannot_be_rolled_back(tmp_path, fake_driver):
    def fail_rollback():
        raise FakeOperationalError("rollback failed")

    fake_driver.raw_connection.rollback = fail_rollback
    backend = PostgreSQLBackend(_settings(tmp_path))

    assert backend.health_check() is False
    assert fake_driver.pool_instances[-1].returns == 1


def test_health_check_returns_false_for_connection_failure(tmp_path, monkeypatch):
    import app.database.backends.postgresql as pg_module

    driver = FakeDriver(connect_error=FakeOperationalError("connection refused"))
    monkeypatch.setitem(sys.modules, "psycopg", driver)
    monkeypatch.setitem(sys.modules, "psycopg_pool", _fake_pool_module(driver))
    monkeypatch.setattr(pg_module, "_DRIVER", None)
    monkeypatch.setattr(pg_module, "_DRIVER_ERRORS_REGISTERED", False)
    backend = PostgreSQLBackend(_settings(tmp_path))
    assert backend.health_check() is False


def test_psycopg_exceptions_register_with_backend_neutral_error_layer(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    backend.connect().close()  # Trigger lazy driver import and exception registration.

    assert isinstance(normalize_database_error(FakeIntegrityError("duplicate")), DatabaseIntegrityError)
    assert isinstance(normalize_database_error(FakeOperationalError("offline")), DatabaseOperationalError)
    assert isinstance(normalize_database_error(FakeConnectionException("connection lost")), DatabaseConnectionError)
    assert isinstance(normalize_database_error(FakeTransactionRollback("serialization")), DatabaseTransactionError)


def test_manager_selects_and_caches_postgresql_adapter_without_connecting(tmp_path):
    from app.database.manager import close_database_backend, get_database_backend

    settings = _settings(tmp_path)
    first = get_database_backend(settings)
    second = get_database_backend(settings)
    try:
        assert first is second
        assert isinstance(first, PostgreSQLBackend)
    finally:
        close_database_backend(settings)


@pytest.mark.parametrize("sql", ["BEGIN IMMEDIATE", " begin   immediate; "])
def test_begin_immediate_uses_transaction_scoped_postgresql_advisory_lock(sql):
    translated = _translate_sqlite_compatibility(sql)
    assert translated == "SELECT pg_advisory_xact_lock(1480667977, 1330538832)"


def test_insert_or_ignore_maps_to_postgresql_on_conflict_do_nothing():
    sql = "INSERT OR IGNORE INTO members (group_id,user_id,role) VALUES (?,?,?)"
    translated = _translate_sqlite_compatibility(sql)
    assert translated == (
        "INSERT INTO members (group_id,user_id,role) VALUES (?,?,?) ON CONFLICT DO NOTHING"
    )


def test_insert_or_ignore_select_keeps_statement_order_and_uses_conflict_clause():
    sql = "INSERT OR IGNORE INTO user_settings(user_id) SELECT id FROM users WHERE is_active=1"
    translated = _translate_sqlite_compatibility(sql)
    assert translated.endswith("ON CONFLICT DO NOTHING")
    assert "INSERT INTO user_settings" in translated


def test_insert_or_replace_is_rejected_instead_of_silently_changing_delete_semantics():
    from app.database.errors import DatabaseProgrammingError
    with pytest.raises(DatabaseProgrammingError, match="no safe automatic PostgreSQL equivalent"):
        _translate_sqlite_compatibility("INSERT OR REPLACE INTO members VALUES (?,?,?)")


def test_username_comparisons_are_explicit_at_application_call_sites_not_globally_rewritten():
    assert _translate_sqlite_compatibility("SELECT id FROM users WHERE username=?") == (
        "SELECT id FROM users WHERE username=?"
    )
    # Avoid corrupting UPDATE assignments or columns that merely end in _username.
    assert _translate_sqlite_compatibility(
        "UPDATE users SET username=?, display_name=? WHERE id=?"
    ) == "UPDATE users SET username=?, display_name=? WHERE id=?"
    assert _translate_sqlite_compatibility(
        "UPDATE messages SET message_deleted_by_username=? WHERE id=?"
    ) == "UPDATE messages SET message_deleted_by_username=? WHERE id=?"


def test_collate_nocase_ordering_uses_ascii_translate():
    translated = _translate_sqlite_compatibility("SELECT name FROM groups ORDER BY g.name COLLATE NOCASE")
    assert translated == (
        "SELECT name FROM groups ORDER BY translate(g.name, "
        "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE \"C\""
    )


def test_nocase_and_like_inside_literals_comments_and_dollar_bodies_are_not_rewritten():
    sql = "SELECT 'name COLLATE NOCASE LIKE ?' AS value, $$LIKE COLLATE NOCASE$$ -- username=?\n/* LIKE */"
    translated = _translate_sqlite_compatibility(sql)
    assert translated == sql


def test_like_is_not_globally_rewritten_by_the_postgresql_adapter():
    sql = "SELECT 1 WHERE event_type LIKE ? ESCAPE '\\\\'"
    assert _translate_sqlite_compatibility(sql) == sql


def test_insert_returning_id_is_detected_for_lastrowid_buffering():
    assert _is_insert_returning_id("INSERT INTO users(username) VALUES (?) RETURNING id")
    assert not _is_insert_returning_id("SELECT id FROM users")


def test_insert_returning_id_supports_lastrowid_and_fetchone_without_losing_row():
    raw_cursor = FakeCursor(results=[(41,)], description=(Column("id"),), rowcount=1)
    cursor = PostgreSQLCursor(raw_cursor, lastrowid_from_returning=True)
    assert cursor.lastrowid == 41
    row = cursor.fetchone()
    assert row["id"] == 41
    assert cursor.fetchone() is None


def test_insert_returning_id_fetchall_includes_prefetched_row():
    raw_cursor = FakeCursor(results=[(41,), (42,)], description=(Column("id"),), rowcount=2)
    cursor = PostgreSQLCursor(raw_cursor, lastrowid_from_returning=True)
    assert cursor.lastrowid == 41
    assert [row["id"] for row in cursor.fetchall()] == [41, 42]
