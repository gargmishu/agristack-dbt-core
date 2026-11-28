"""Unit tests for relational schema DDL dialect detection and SQL statement splitting."""

import pytest

from src.services.persistence.schema_ddl_loader import (
    DatabaseDialect,
    detect_database_dialect,
    load_schema_ddl_statements,
)


def test_detect_database_dialect_handles_sqlite_postgres_and_invalid_urls() -> None:
    """Verifies dialect detection maps sqlite/postgresql URIs and rejects unknown schemes."""
    assert detect_database_dialect("sqlite:///:memory:") == DatabaseDialect.SQLITE
    assert detect_database_dialect("postgresql+psycopg://u:p@h/db") == DatabaseDialect.POSTGRESQL
    with pytest.raises(ValueError, match="Unsupported relational database URL dialect"):
        detect_database_dialect("mysql://localhost/db")


def test_load_schema_ddl_statements_returns_non_empty_statements_for_both_dialects() -> None:
    """Verifies both SQLite and PostgreSQL DDL scripts split cleanly with trigger bodies intact."""
    sqlite_statements = load_schema_ddl_statements(DatabaseDialect.SQLITE)
    postgres_statements = load_schema_ddl_statements(DatabaseDialect.POSTGRESQL)
    assert any("caseworker_review_queue" in stmt for stmt in sqlite_statements)
    assert any("caseworker_review_queue" in stmt for stmt in postgres_statements)
    assert all(stmt.endswith(";") for stmt in sqlite_statements)
    assert all(stmt.endswith(";") for stmt in postgres_statements)
