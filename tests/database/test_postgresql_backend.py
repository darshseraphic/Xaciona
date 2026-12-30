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
            self.active_leases = 0
            self.open_args = None
            self.close_args = []
            self.check_calls = 0
            self.stats = {
                "pool_min": kwargs.get("min_size", 2),
                "pool_max": kwargs.get("max_size", 10),
                "pool_size": kwargs.get("min_size", 2),
                "pool_available": kwargs.get("min_size", 2),
                "requests_waiting": 0,
                "requests_errors": 0,
                "connections_errors": 0,
                "pool_name": "must-not-be-exposed",
                "password": "must-not-be-exposed",
            }
            self.reconnect_failed = kwargs.get("reconnect_failed")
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
            self.active_leases += 1
            return self.raw_connection

        def putconn(self, connection):
            assert connection is self.raw_connection
            self.returns += 1
            self.active_leases -= 1
            if self.closed:
                connection.close()

        def check(self):
            self.check_calls += 1

        def get_stats(self):
            return dict(self.stats)

        def close(self, *, timeout=5.0):
            self.close_args.append(timeout)
            self.closed = True
            if self.active_leases == 0:
                self.raw_connection.close()

    return SimpleNamespace(ConnectionPool=FakeConnectionPool)


@pytest.fixture
def fake_driver(monkeypatch):
    import app.database.backends.postgresql_connection as pg_connection_module

    driver = FakeDriver()
    monkeypatch.setitem(sys.modules, "psycopg", driver)
    monkeypatch.setitem(sys.modules, "psycopg_pool", _fake_pool_module(driver))
    monkeypatch.setattr(pg_connection_module, "_DRIVER", None)
    monkeypatch.setattr(pg_connection_module, "_DRIVER_ERRORS_REGISTERED", False)
    yield driver
    for pool in driver.pool_instances:
        if not pool.closed:
            pool.close()
    monkeypatch.setattr(pg_connection_module, "_DRIVER", None)
    monkeypatch.setattr(pg_connection_module, "_DRIVER_ERRORS_REGISTERED", False)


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
    settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite", "XACIONACHAT_DATA": str(tmp_path)})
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
        "gssencmode": "disable",
    }
    connection.close()
    pool = fake_driver.pool_instances[-1]
    assert pool.returns == 1
    assert fake_driver.raw_connection.closed is False
    assert pool.options["min_size"] == 2
    assert pool.options["max_size"] == 10
    assert pool.options["timeout"] == 10.0
    assert pool.options["max_waiting"] == 20
    assert pool.options["reconnect_timeout"] == 30.0
    assert pool.options["max_lifetime"] == 3600.0
    assert pool.options["max_idle"] == 600.0
    assert callable(pool.reconnect_failed)
    assert pool.open_args == (True, 10.0)


def test_empty_ssl_mode_is_omitted_so_libpq_uses_its_default(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path, XACIONA_DB_SSL_MODE=""))
    connection = backend.connect()
    assert "sslmode" not in fake_driver.connect_kwargs
    assert "gssencmode" not in fake_driver.connect_kwargs
    connection.close()


def test_configured_root_ca_is_forwarded_to_postgresql(tmp_path, fake_driver):
    certificate = str(tmp_path / "root-ca.pem")
    backend = PostgreSQLBackend(_settings(tmp_path, XACIONA_DB_SSL_ROOT_CERT=certificate))
    connection = backend.connect()
    assert fake_driver.connect_kwargs["sslmode"] == "verify-full"
    assert fake_driver.connect_kwargs["sslrootcert"] == certificate
    connection.close()



def test_backend_uses_configured_pool_lifecycle_values(tmp_path, fake_driver):
    backend = PostgreSQLBackend(
        _settings(
            tmp_path,
            XACIONA_DB_CONNECT_TIMEOUT="17",
            XACIONA_DB_POOL_MAX="7",
            XACIONA_DB_POOL_MAX_WAITING="9",
            XACIONA_DB_POOL_TIMEOUT="4.5",
            XACIONA_DB_POOL_RECONNECT_TIMEOUT="42.5",
            XACIONA_DB_POOL_CLOSE_TIMEOUT="8.5",
            XACIONA_DB_POOL_MAX_LIFETIME="7200",
            XACIONA_DB_POOL_MAX_IDLE="300",
        )
    )
    assert backend._connection_options()["connect_timeout"] == 17
    connection = backend.connect()
    connection.close()
    pool = fake_driver.pool_instances[-1]
    assert pool.options["max_size"] == 7
    assert pool.options["max_waiting"] == 9
    assert pool.options["timeout"] == 4.5
    assert pool.options["reconnect_timeout"] == 42.5
    assert pool.options["max_lifetime"] == 7200.0
    assert pool.options["max_idle"] == 300.0
    backend.close()
    assert pool.close_args == [8.5]

def test_pool_startup_failure_uses_configured_close_timeout(tmp_path, fake_driver, monkeypatch):
    import sys

    pool_class = sys.modules["psycopg_pool"].ConnectionPool

    def fail_open(self, *, wait=False, timeout=30.0):
        self.open_args = (wait, timeout)
        raise FakeOperationalError("pool did not become ready")

    monkeypatch.setattr(pool_class, "open", fail_open)
    backend = PostgreSQLBackend(
        _settings(
            tmp_path,
            XACIONA_DB_POOL_CLOSE_TIMEOUT="11.5",
        )
    )
    with pytest.raises(DatabaseConnectionError, match="could not initialize"):
        backend._get_pool()
    assert fake_driver.pool_instances[-1].close_args == [11.5]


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
    import app.database.backends.postgresql_connection as pg_connection_module

    driver = FakeDriver(connect_error=FakeOperationalError("connection refused"))
    monkeypatch.setitem(sys.modules, "psycopg", driver)
    monkeypatch.setitem(sys.modules, "psycopg_pool", _fake_pool_module(driver))
    monkeypatch.setattr(pg_connection_module, "_DRIVER", None)
    monkeypatch.setattr(pg_connection_module, "_DRIVER_ERRORS_REGISTERED", False)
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
    assert fake_driver.raw_connection.closed is True


def test_health_check_fails_if_read_transaction_cannot_be_rolled_back(tmp_path, fake_driver):
    def fail_rollback():
        raise FakeOperationalError("rollback failed")

    fake_driver.raw_connection.rollback = fail_rollback
    backend = PostgreSQLBackend(_settings(tmp_path))

    assert backend.health_check() is False
    assert fake_driver.pool_instances[-1].returns == 1
    assert fake_driver.raw_connection.closed is True


def test_health_check_returns_false_for_connection_failure(tmp_path, monkeypatch):
    import app.database.backends.postgresql_connection as pg_connection_module

    driver = FakeDriver(connect_error=FakeOperationalError("connection refused"))
    monkeypatch.setitem(sys.modules, "psycopg", driver)
    monkeypatch.setitem(sys.modules, "psycopg_pool", _fake_pool_module(driver))
    monkeypatch.setattr(pg_connection_module, "_DRIVER", None)
    monkeypatch.setattr(pg_connection_module, "_DRIVER_ERRORS_REGISTERED", False)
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


# PG-8.3 connection-lease and transaction-cleanup acceptance tests.

def test_connection_lease_rejects_operations_after_release():
    raw = FakeRawConnection()
    connection = PostgreSQLConnection(raw)
    connection.close()

    operations = (
        lambda: connection.execute("SELECT 1"),
        lambda: connection.executemany("SELECT ?", ((1,),)),
        lambda: connection.execute_script("SELECT 1"),
        connection.commit,
        connection.rollback,
    )
    for operation in operations:
        with pytest.raises(RuntimeError, match="lease has already been released"):
            operation()


def test_cursor_rejects_fetches_after_its_connection_lease_is_released():
    raw_cursor = FakeCursor()
    raw_connection = FakeRawConnection([raw_cursor])
    connection = PostgreSQLConnection(raw_connection)
    cursor = connection.execute("SELECT 1")
    connection.close()

    with pytest.raises(RuntimeError, match="lease has already been released"):
        cursor.fetchone()
    with pytest.raises(RuntimeError, match="lease has already been released"):
        _ = cursor.rowcount


def test_discarded_connection_is_closed_and_lease_is_returned_once(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    connection = backend.connect()
    pool = fake_driver.pool_instances[-1]

    connection.discard()
    connection.close()
    connection.close()

    assert fake_driver.raw_connection.closed is True
    assert pool.returns == 1
    assert pool.active_leases == 0


def test_transaction_discards_connection_when_rollback_fails(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))

    def fail_rollback():
        raise FakeOperationalError("rollback unavailable")

    fake_driver.raw_connection.rollback = fail_rollback
    with pytest.raises(RuntimeError, match="primary application failure") as captured:
        with backend.transaction():
            raise RuntimeError("primary application failure")

    pool = fake_driver.pool_instances[-1]
    assert fake_driver.raw_connection.closed is True
    assert pool.returns == 1
    assert pool.active_leases == 0
    assert any("Transaction rollback also failed" in note for note in getattr(captured.value, "__notes__", ()))


def test_transaction_commit_failure_rolls_back_and_returns_clean_connection(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))

    def fail_commit():
        raise FakeOperationalError("commit failed")

    fake_driver.raw_connection.commit = fail_commit
    with pytest.raises(FakeOperationalError, match="commit failed"):
        with backend.transaction():
            pass

    pool = fake_driver.pool_instances[-1]
    assert fake_driver.raw_connection.rolled_back == 1
    assert fake_driver.raw_connection.closed is False
    assert pool.returns == 1
    assert pool.active_leases == 0


def test_transaction_discards_connection_when_commit_and_rollback_fail(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))

    def fail_commit():
        raise FakeOperationalError("commit failed")

    def fail_rollback():
        raise FakeOperationalError("rollback failed")

    fake_driver.raw_connection.commit = fail_commit
    fake_driver.raw_connection.rollback = fail_rollback
    with pytest.raises(FakeOperationalError, match="commit failed") as captured:
        with backend.transaction():
            pass

    pool = fake_driver.pool_instances[-1]
    assert fake_driver.raw_connection.closed is True
    assert pool.returns == 1
    assert pool.active_leases == 0
    assert any("Rollback after commit failure also failed" in note for note in getattr(captured.value, "__notes__", ()))


def test_primary_application_exception_is_preserved_when_pool_release_fails(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    pool = backend._get_pool()

    def fail_putconn(connection):
        raise FakeOperationalError("pool release failed")

    pool.putconn = fail_putconn
    with pytest.raises(RuntimeError, match="primary application failure") as captured:
        with backend.transaction():
            raise RuntimeError("primary application failure")

    assert fake_driver.raw_connection.closed is True
    assert any("Connection release also failed" in note for note in getattr(captured.value, "__notes__", ()))


def test_successful_transaction_surfaces_pool_release_failure(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    pool = backend._get_pool()

    def fail_putconn(connection):
        raise FakeOperationalError("pool release failed")

    pool.putconn = fail_putconn
    with pytest.raises(DatabaseConnectionError, match="transaction completed") as captured:
        with backend.transaction():
            pass

    assert isinstance(captured.value.original, FakeOperationalError)
    assert fake_driver.raw_connection.committed == 1
    assert fake_driver.raw_connection.closed is True


def test_pool_shutdown_with_outstanding_lease_closes_it_when_returned(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    connection = backend.connect()
    pool = fake_driver.pool_instances[-1]

    backend.close()
    assert pool.closed is True
    assert fake_driver.raw_connection.closed is False

    connection.close()
    assert pool.returns == 1
    assert pool.active_leases == 0
    assert fake_driver.raw_connection.closed is True


def test_pool_check_validates_idle_connections_and_runs_health_probe(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    assert backend.check_pool_connections() is True
    pool = fake_driver.pool_instances[-1]
    assert pool.check_calls == 1
    assert pool.checkouts >= 1


def test_reconnect_failure_callback_is_counted_without_exposing_exception_data(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    backend.connect().close()
    pool = fake_driver.pool_instances[-1]
    assert callable(pool.reconnect_failed)
    pool.reconnect_failed(pool)
    diagnostics = backend.pool_diagnostics()
    assert diagnostics["recovery"]["reconnect_failure_events"] == 1
    assert diagnostics["recovery"]["last_reconnect_failure_utc"]
    assert "password" not in str(diagnostics).lower()


def test_pool_diagnostics_are_sanitized_and_include_aggregate_application_metrics(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    with backend.transaction() as connection:
        connection.execute("SELECT 1").fetchone()
    diagnostics = backend.pool_diagnostics()

    assert diagnostics["backend"] == "postgresql"
    assert diagnostics["pool_initialized"] is True
    assert diagnostics["pool_open"] is True
    assert diagnostics["pool_stats_available"] is True
    assert diagnostics["pool_stats"] == {
        "pool_min": 2,
        "pool_max": 10,
        "pool_size": 2,
        "pool_available": 2,
        "requests_waiting": 0,
        "requests_errors": 0,
        "connections_errors": 0,
    }
    assert "pool_name" not in str(diagnostics)
    assert "password" not in str(diagnostics).lower()
    assert diagnostics["application_metrics"]["checkouts"]["count"] == 1
    assert diagnostics["application_metrics"]["queries"]["count"] == 1
    assert diagnostics["application_metrics"]["transactions"]["committed"] == 1


def test_pool_diagnostics_do_not_initialize_a_pool(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    diagnostics = backend.pool_diagnostics()
    assert diagnostics["pool_initialized"] is False
    assert diagnostics["pool_stats_available"] is False
    assert fake_driver.pool_instances == []


def test_pool_diagnostics_gracefully_handles_stats_failure(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    pool = backend._get_pool()
    def fail_stats():
        raise RuntimeError("stats failed with private connection detail")
    pool.get_stats = fail_stats

    diagnostics = backend.pool_diagnostics()
    assert diagnostics["pool_stats_available"] is False
    assert diagnostics["pool_stats_error_type"] == "RuntimeError"
    assert "private connection detail" not in str(diagnostics)


def test_diagnostic_metric_observer_never_changes_query_result(tmp_path, fake_driver):
    backend = PostgreSQLBackend(_settings(tmp_path))
    lease = backend.connect()
    lease._query_observer = lambda duration, succeeded: (_ for _ in ()).throw(RuntimeError("metrics failure"))
    assert lease.execute("SELECT 1").fetchone()[0] == 1
    lease.close()
