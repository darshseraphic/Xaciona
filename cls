[1mdiff --git a/app/database/backends/postgresql.py b/app/database/backends/postgresql.py[m
[1mindex e4cc8a1..d98262e 100644[m
[1m--- a/app/database/backends/postgresql.py[m
[1m+++ b/app/database/backends/postgresql.py[m
[36m@@ -2,9 +2,10 @@[m
 [m
 PG-3.3 provides the PostgreSQL schema DDL and read-only schema verification.[m
 PG-3.4 provides the migrator-only versioned migration runner, and PG-3.5[m
[31m-provides the reviewed application SQL compatibility layer. Automatic[m
[31m-application startup/cutover remains gated until PG-3.7 permissions, PG-3.8[m
[31m-service integration, PG-3.9 live runtime verification, and regression acceptance.[m
[32m+[m[32mprovides the reviewed application SQL compatibility layer. The migrator may[m
[32m+[m[32mapply migrations; the normal xaciona_app identity may only validate the[m
[32m+[m[32malready-provisioned schema during application startup. Production cutover[m
[32m+[m[32mremains gated by PG-3.9 live runtime verification and later regression acceptance.[m
 """[m
 from __future__ import annotations[m
 [m
[36m@@ -95,6 +96,14 @@[m [mclass PostgreSQLCursor:[m
             if values is not None:[m
                 self._prefetched_values = tuple(values)[m
 [m
[32m+[m[32m    def __iter__(self) -> Iterator[DatabaseRow]:[m
[32m+[m[32m        """Iterate result rows, matching sqlite3.Cursor iteration semantics."""[m
[32m+[m[32m        while True:[m
[32m+[m[32m            row = self.fetchone()[m
[32m+[m[32m            if row is None:[m
[32m+[m[32m                return[m
[32m+[m[32m            yield row[m
[32m+[m
     @property[m
     def rowcount(self) -> int:[m
         return int(self._cursor.rowcount)[m
[36m@@ -421,17 +430,26 @@[m [mclass PostgreSQLBackend:[m
         self.prepare_database(connection)[m
         return assert_postgresql_schema(connection)[m
 [m
[31m-    def initialize_schema(self, connection: DatabaseConnection) -> DatabaseMigrationStatus:[m
[31m-        if self.settings.postgres_user != "xaciona_migrator":[m
[31m-            raise DatabaseInitializationError([m
[31m-                "PostgreSQL migration and application startup activation remain gated until "[m
[31m-                "PG-3.3/PG-3.4/PG-3.5 integration and PG-3.7/PG-3.8 permissions are accepted. "[m
[31m-                "Run scripts/database/windows/apply-postgresql-migrations.ps1 as the "[m
[31m-                "Windows DPAPI owner; the xaciona_app role must not run DDL."[m
[31m-            )[m
[31m-        from .postgresql_migrations import initialize_postgresql_schema_and_migrations[m
[32m+[m[32m    def initialize_schema(self, connection: DatabaseConnection) -> DatabaseMigrationStatus | None:[m
[32m+[m[32m        """Initialize through the migrator, or validate only for app startup.[m
 [m
[31m-        return initialize_postgresql_schema_and_migrations(connection, self)[m
[32m+[m[32m        The application role must never inspect migration rows, create schema[m
[32m+[m[32m        objects, or apply migrations. It can safely inspect pg_catalog metadata[m
[32m+[m[32m        and verify the required managed schema before serving requests.[m
[32m+[m[32m        """[m
[32m+[m[32m        if self.settings.postgres_user == "xaciona_migrator":[m
[32m+[m[32m            from .postgresql_migrations import initialize_postgresql_schema_and_migrations[m
[32m+[m
[32m+[m[32m            return initialize_postgresql_schema_and_migrations(connection, self)[m
[32m+[m
[32m+[m[32m        if self.settings.postgres_user == "xaciona_app":[m
[32m+[m[32m            self.validate_application_schema(connection)[m
[32m+[m[32m            return None[m
[32m+[m
[32m+[m[32m        raise DatabaseInitializationError([m
[32m+[m[32m            "PostgreSQL initialization requires xaciona_app for read-only runtime "[m
[32m+[m[32m            "schema validation or xaciona_migrator for controlled migrations."[m
[32m+[m[32m        )[m
 [m
     def migration_status(self, connection: DatabaseConnection) -> DatabaseMigrationStatus:[m
         if self.settings.postgres_user != "xaciona_migrator":[m
[36m@@ -455,20 +473,33 @@[m [mclass PostgreSQLBackend:[m
 [m
     def health_check(self) -> bool:[m
         connection: PostgreSQLConnection | None = None[m
[32m+[m[32m        healthy = False[m
         try:[m
             connection = self.connect()[m
             row = connection.execute("SELECT 1").fetchone()[m
[31m-            return bool(row and row[0] == 1)[m
[32m+[m[32m            healthy = bool(row and row[0] == 1)[m
         except (DatabaseConfigurationError, DatabaseConnectionError):[m
[31m-            return False[m
[32m+[m[32m            healthy = False[m
         except Exception as exc:[m
             driver = _DRIVER[m
             if driver is not None and isinstance(exc, driver.Error):[m
[31m-                return False[m
[31m-            raise[m
[32m+[m[32m                healthy = False[m
[32m+[m[32m            else:[m
[32m+[m[32m                raise[m
         finally:[m
             if connection is not None:[m
[31m-                connection.close()[m
[32m+[m[32m                # SELECT starts a transaction under Psycopg's default[m
[32m+[m[32m                # transaction mode. End it explicitly before returning the[m
[32m+[m[32m                # lease so the pool doesn't have to log/reset an INTRANS[m
[32m+[m[32m                # connection on every application health check. A failed[m
[32m+[m[32m                # rollback also makes this health check unsuccessful.[m
[32m+[m[32m                try:[m
[32m+[m[32m                    connection.rollback()[m
[32m+[m[32m                except Exception:[m
[32m+[m[32m                    healthy = False[m
[32m+[m[32m                finally:[m
[32m+[m[32m                    connection.close()[m
[32m+[m[32m        return healthy[m
 [m
     def close(self) -> None:[m
         """Close the pool and its worker threads during application shutdown."""[m
[1mdiff --git a/tests/database/test_postgresql_backend.py b/tests/database/test_postgresql_backend.py[m
[1mindex 1cb5a74..638d478 100644[m
[1m--- a/tests/database/test_postgresql_backend.py[m
[1m+++ b/tests/database/test_postgresql_backend.py[m
[36m@@ -393,6 +393,27 @@[m [mdef test_fetchall_returns_contract_rows():[m
     assert all(isinstance(row, DatabaseRow) for row in rows)[m
 [m
 [m
[32m+[m[32mdef test_cursor_iteration_matches_sqlite_cursor_semantics():[m
[32m+[m[32m    raw_cursor = FakeCursor([m
[32m+[m[32m        results=[(1,), (2,)], description=(Column("id"),), rowcount=2[m
[32m+[m[32m    )[m
[32m+[m[32m    cursor = PostgreSQLCursor(raw_cursor)[m
[32m+[m
[32m+[m[32m    assert [row["id"] for row in cursor] == [1, 2][m
[32m+[m[32m    assert cursor.fetchone() is None[m
[32m+[m
[32m+[m
[32m+[m[32mdef test_cursor_iteration_includes_prefetched_returning_row_once():[m
[32m+[m[32m    raw_cursor = FakeCursor([m
[32m+[m[32m        results=[(41,), (42,)], description=(Column("id"),), rowcount=2[m
[32m+[m[32m    )[m
[32m+[m[32m    cursor = PostgreSQLCursor(raw_cursor, lastrowid_from_returning=True)[m
[32m+[m
[32m+[m[32m    assert cursor.lastrowid == 41[m
[32m+[m[32m    assert [row["id"] for row in cursor] == [41, 42][m
[32m+[m[32m    assert cursor.fetchone() is None[m
[32m+[m
[32m+[m
 def test_executemany_translates_positional_placeholders_once_for_all_parameter_sets():[m
     raw_cursor = FakeCursor()[m
     connection = PostgreSQLConnection(FakeRawConnection([raw_cursor]))[m
[36m@@ -481,11 +502,16 @@[m [mdef test_table_columns_queries_information_schema_with_bound_identifier(tmp_path[m
         backend.table_columns(connection, "users; DROP TABLE users")[m
 [m
 [m
[31m-def test_schema_and_migration_methods_fail_closed_until_later_pg3_phases(tmp_path):[m
[32m+[m[32mdef test_runtime_schema_initialization_is_read_only_and_migration_status_is_migrator_only(tmp_path, monkeypatch):[m
     backend = PostgreSQLBackend(_settings(tmp_path))[m
[31m-    with pytest.raises(DatabaseInitializationError, match="PG-3.3/PG-3.4"):[m
[31m-        backend.initialize_schema(object())[m
[31m-    with pytest.raises(DatabaseInitializationError, match="PG-3.3/PG-3.4"):[m
[32m+[m[32m    validated = [][m
[32m+[m[32m    monkeypatch.setattr(backend, "validate_application_schema", lambda connection: validated.append(connection))[m
[32m+[m
[32m+[m[32m    runtime_connection = object()[m
[32m+[m[32m    assert backend.initialize_schema(runtime_connection) is None[m
[32m+[m[32m    assert validated == [runtime_connection][m
[32m+[m
[32m+[m[32m    with pytest.raises(DatabaseInitializationError, match="xaciona_migrator"):[m
         backend.migration_status(object())[m
 [m
 [m
[36m@@ -494,6 +520,33 @@[m [mdef test_health_check_returns_true_for_a_successful_select_one(tmp_path, fake_dr[m
     assert backend.health_check() is True[m
     assert fake_driver.pool_instances[-1].returns == 1[m
     assert fake_driver.raw_connection.closed is False[m
[32m+[m[32m    # SELECT 1 opens a transaction; health_check must end it before returning[m
[32m+[m[32m    # the pooled connection, rather than relying on the pool reset warning.[m
[32m+[m[32m    assert fake_driver.raw_connection.rolled_back == 1[m
[32m+[m
[32m+[m
[32m+[m[32mdef test_health_check_rolls_back_when_probe_query_fails(tmp_path, fake_driver):[m
[32m+[m[32m    class FailingCursor(FakeCursor):[m
[32m+[m[32m        def execute(self, sql, parameters=None, **kwargs):[m
[32m+[m[32m            raise FakeOperationalError("health probe failed")[m
[32m+[m
[32m+[m[32m    fake_driver.raw_connection.cursors = [FailingCursor()][m
[32m+[m[32m    backend = PostgreSQLBackend(_settings(tmp_path))[m
[32m+[m
[32m+[m[32m    assert backend.health_check() is False[m
[32m+[m[32m    assert fake_driver.raw_connection.rolled_back == 1[m
[32m+[m[32m    assert fake_driver.pool_instances[-1].returns == 1[m
[32m+[m
[32m+[m
[32m+[m[32mdef test_health_check_fails_if_read_transaction_cannot_be_rolled_back(tmp_path, fake_driver):[m
[32m+[m[32m    def fail_rollback():[m
[32m+[m[32m        raise FakeOperationalError("rollback failed")[m
[32m+[m
[32m+[m[32m    fake_driver.raw_connection.rollback = fail_rollback[m
[32m+[m[32m    backend = PostgreSQLBackend(_settings(tmp_path))[m
[32m+[m
[32m+[m[32m    assert backend.health_check() is False[m
[32m+[m[32m    assert fake_driver.pool_instances[-1].returns == 1[m
 [m
 [m
 def test_health_check_returns_false_for_connection_failure(tmp_path, monkeypatch):[m
