"""Offline PG-3.2 integration tests for XACIONA's database contract wiring.

These tests use a deliberately small Psycopg-compatible fake so they verify
manager/configuration/adapter integration without requiring a live PostgreSQL
server or real credentials. They are not a substitute for PG-3.9 runtime tests.
"""
from __future__ import annotations

import sys
import types
import unittest
from collections import namedtuple
from unittest.mock import patch


Column = namedtuple("Column", "name")


class FakePsycopgError(Exception):
    pass


class FakeIntegrityError(FakePsycopgError):
    pass


class FakeOperationalError(FakePsycopgError):
    pass


class FakeProgrammingError(FakePsycopgError):
    pass


class FakeConnectionException(FakeOperationalError):
    pass


class FakeTransactionRollback(FakeOperationalError):
    pass


class FakeCursor:
    def __init__(self, connection: "FakeConnection") -> None:
        self.connection = connection
        self.description = None
        self.rowcount = -1
        self._rows: list[tuple[object, ...]] = []
        self._position = 0
        self.query: str | None = None
        self.parameters: object = None
        self.closed = False

    def execute(self, query: str, parameters=None, **kwargs):
        self.query = query
        self.parameters = parameters
        self.connection.statements.append((query, parameters))
        normalized = query.strip().lower()
        if normalized == "select current_schema()":
            self.description = [Column("current_schema")]
            self._rows = [("xaciona",)]
            self.rowcount = 1
        elif normalized == "select 1":
            self.description = [Column("value")]
            self._rows = [(1,)]
            self.rowcount = 1
        elif normalized.startswith("select %s as id"):
            self.description = [Column("id"), Column("name")]
            self._rows = [(parameters[0], parameters[1])]
            self.rowcount = 1
        elif "information_schema.columns" in normalized:
            self.description = [Column("column_name")]
            self._rows = [("id",), ("username",)]
            self.rowcount = 2
        elif normalized == "raise integrity":
            raise FakeIntegrityError("duplicate key")
        else:
            self.description = None
            self._rows = []
            self.rowcount = 1
        self._position = 0
        return self

    def executemany(self, query: str, parameter_sets):
        materialized = list(parameter_sets)
        self.query = query
        self.parameters = materialized
        self.connection.statements.append((query, materialized))
        self.description = None
        self._rows = []
        self.rowcount = len(materialized)
        return self

    def fetchone(self):
        if self._position >= len(self._rows):
            return None
        row = self._rows[self._position]
        self._position += 1
        return row

    def fetchall(self):
        rows = self._rows[self._position :]
        self._position = len(self._rows)
        return rows

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.statements: list[tuple[str, object]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.returned_to_pool = 0

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


class PostgreSQLManagerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.created_connections: list[FakeConnection] = []
        cls.created_pools: list[FakeConnectionPool] = []

        def fake_connect(**kwargs):
            connection = FakeConnection(**kwargs)
            cls.created_connections.append(connection)
            return connection

        class FakeConnectionPool:
            def __init__(self, conninfo="", **kwargs):
                self.conninfo = conninfo
                self.options = kwargs
                self.connection = fake_connect(**kwargs["kwargs"])
                self.opened = False
                self.closed = False
                self.checkout_count = 0
                self.return_count = 0
                cls.created_pools.append(self)

            @staticmethod
            def check_connection(connection):
                return None

            def open(self, *, wait=False, timeout=30.0):
                self.opened = True
                self.open_args = (wait, timeout)

            def getconn(self, *, timeout=None):
                if not self.opened or self.closed:
                    raise FakeOperationalError("pool unavailable")
                self.checkout_count += 1
                return self.connection

            def putconn(self, connection):
                if connection is not self.connection:
                    raise AssertionError("unexpected pooled connection")
                self.return_count += 1
                connection.returned_to_pool += 1

            def close(self, *, timeout=5.0):
                self.closed = True
                self.connection.close()

        fake_driver = types.ModuleType("psycopg")
        fake_driver.Error = FakePsycopgError
        fake_driver.IntegrityError = FakeIntegrityError
        fake_driver.OperationalError = FakeOperationalError
        fake_driver.ProgrammingError = FakeProgrammingError
        fake_driver.errors = types.SimpleNamespace(
            ConnectionException=FakeConnectionException,
            TransactionRollback=FakeTransactionRollback,
        )
        fake_driver.connect = fake_connect
        fake_pool = types.ModuleType("psycopg_pool")
        fake_pool.ConnectionPool = FakeConnectionPool
        fake_pool.PoolTimeout = FakeOperationalError
        fake_pool.PoolClosed = FakeOperationalError
        fake_pool.TooManyRequests = FakeOperationalError
        cls.driver_patch = patch.dict(
            sys.modules, {"psycopg": fake_driver, "psycopg_pool": fake_pool}
        )
        cls.driver_patch.start()

        from app.database.backends import postgresql
        from app.database import manager

        # The manager imports the backend class once. Reset only its lazy
        # driver cache so both imports keep the same class identity.
        postgresql._DRIVER = None
        postgresql._DRIVER_ERRORS_REGISTERED = False
        cls.postgresql_module = postgresql
        cls.manager_module = manager
        cls.manager_module._BACKEND_CACHE.clear()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.manager_module.close_database_backend()
        cls.driver_patch.stop()

    def setUp(self) -> None:
        self.manager_module.close_database_backend()
        self.settings = self._postgres_settings()
        self.manager_module._BACKEND_CACHE.clear()

    @staticmethod
    def _postgres_settings():
        from app.database.config import load_database_settings

        return load_database_settings(
            {
                "XACIONA_DB_BACKEND": "postgresql",
                "XACIONA_DB_HOST": "127.0.0.1",
                "XACIONA_DB_PORT": "5432",
                "XACIONA_DB_NAME": "xaciona_test",
                "XACIONA_DB_USER": "xaciona_app_test",
                "XACIONA_DB_PASSWORD": "offline-test-secret",
            }
        )

    def test_manager_selects_and_caches_postgresql_backend(self) -> None:
        from app.database.contracts import DatabaseBackend

        backend = self.manager_module.get_database_backend(self.settings)
        self.assertIsInstance(backend, self.postgresql_module.PostgreSQLBackend)
        self.assertIsInstance(backend, DatabaseBackend)
        self.assertIs(backend, self.manager_module.get_database_backend(self.settings))
        self.assertEqual(backend.name, "postgresql")

    def test_connection_row_and_parameter_contract(self) -> None:
        backend = self.manager_module.get_database_backend(self.settings)
        with backend.transaction() as connection:
            backend.prepare_database(connection)
            cursor = connection.execute(
                "SELECT ? AS id, ? AS name", (42, "Darshan")
            )
            row = cursor.fetchone()
            self.assertEqual(row[0], 42)
            self.assertEqual(row["name"], "Darshan")
            self.assertEqual(list(row), [42, "Darshan"])
            self.assertEqual(len(row), 2)
            self.assertEqual(row.keys(), ("id", "name"))
            self.assertIsNone(cursor.lastrowid)
        self.assertEqual(self.created_connections[-1].commits, 1)
        self.assertEqual(self.created_connections[-1].returned_to_pool, 1)
        self.assertFalse(self.created_connections[-1].closed)

    def test_executemany_and_table_introspection(self) -> None:
        backend = self.manager_module.get_database_backend(self.settings)
        with backend.transaction() as connection:
            cursor = connection.executemany(
                "INSERT INTO sample (id, username) VALUES (?, ?)",
                ((1, "one"), (2, "two")),
            )
            self.assertEqual(cursor.rowcount, 2)
            self.assertEqual(
                backend.table_columns(connection, "users"),
                frozenset({"id", "username"}),
            )
            with self.assertRaises(ValueError):
                backend.table_columns(connection, "users; DROP TABLE users")

    def test_transaction_rolls_back_and_closes_on_error(self) -> None:
        backend = self.manager_module.get_database_backend(self.settings)
        with self.assertRaisesRegex(RuntimeError, "rollback check"):
            with backend.transaction():
                raise RuntimeError("rollback check")
        connection = self.created_connections[-1]
        self.assertEqual(connection.rollbacks, 1)
        self.assertEqual(connection.returned_to_pool, 1)
        self.assertFalse(connection.closed)

    def test_driver_integrity_errors_are_backend_neutral(self) -> None:
        from app.database.errors import DatabaseIntegrityError, normalize_database_error

        backend = self.manager_module.get_database_backend(self.settings)
        with backend.transaction() as connection:
            with self.assertRaises(FakeIntegrityError) as caught:
                connection.execute("RAISE INTEGRITY")
        normalized = normalize_database_error(caught.exception)
        self.assertIsInstance(normalized, DatabaseIntegrityError)

    def test_health_check_uses_and_closes_a_connection(self) -> None:
        backend = self.manager_module.get_database_backend(self.settings)
        self.assertTrue(backend.health_check())
        self.assertEqual(self.created_connections[-1].returned_to_pool, 1)
        self.assertFalse(self.created_connections[-1].closed)


    def test_sql_translation_ignores_literals_comments_and_dollar_quotes(self) -> None:
        from app.database.backends.postgresql import _translate_query

        query = "SELECT '?', \"?\", ? -- ?\n, $$?$$, /* ? */ ?"
        translated, parameters = _translate_query(query, (10, 20))
        self.assertEqual(
            translated,
            "SELECT '?', \"?\", %s -- ?\n, $$?$$, /* ? */ %s",
        )
        self.assertEqual(parameters, (10, 20))

    def test_sql_translation_supports_json_question_operator_and_percents(self) -> None:
        from app.database.backends.postgresql import _translate_query

        translated, parameters = _translate_query(
            "SELECT payload ?? 'key', '100%' AS pct FROM sample WHERE id = ?",
            (5,),
        )
        self.assertEqual(
            translated,
            "SELECT payload ? 'key', '100%%' AS pct FROM sample WHERE id = %s",
        )
        self.assertEqual(parameters, (5,))

    def test_named_parameter_mapping_is_preserved(self) -> None:
        from app.database.backends.postgresql import _translate_query

        values = {"username": "alice"}
        translated, parameters = _translate_query(
            "SELECT id FROM users WHERE username = %(username)s", values
        )
        self.assertEqual(translated, "SELECT id FROM users WHERE username = %(username)s")
        self.assertIs(parameters, values)

    def test_runtime_schema_initialization_uses_read_only_validation(self) -> None:
        from dataclasses import replace

        backend = self.postgresql_module.PostgreSQLBackend(
            replace(self.settings, postgres_user="xaciona_app")
        )
        validation_calls = []
        backend.validate_application_schema = lambda connection: validation_calls.append(connection)
        with backend.transaction() as connection:
            self.assertIsNone(backend.initialize_schema(connection))
        self.assertEqual(len(validation_calls), 1)

    def test_backend_close_shuts_down_pool(self) -> None:
        backend = self.manager_module.get_database_backend(self.settings)
        with backend.transaction():
            pass
        pool = self.created_pools[-1]
        self.assertFalse(pool.closed)
        self.manager_module.close_database_backend(self.settings)
        self.assertTrue(pool.closed)

    def test_explicit_legacy_configuration_selects_sqlite(self) -> None:
        from app.database.config import load_database_settings
        from app.database.backends.sqlite import SQLiteBackend

        sqlite_settings = load_database_settings({"XACIONA_DB_BACKEND": "sqlite"})
        self.assertEqual(sqlite_settings.backend, "sqlite")
        self.assertIsInstance(
            self.manager_module.get_database_backend(sqlite_settings), SQLiteBackend
        )


if __name__ == "__main__":
    unittest.main()
