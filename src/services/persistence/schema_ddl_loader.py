"""Dialect Detection and Safe SQL DDL Statement Splitter for Relational Ledger Schemas.

Loads idempotent SQLite 3 and PostgreSQL 16+ schema scripts while preserving dollar-quoted
PL/pgSQL functions (`$$ ... $$`) and SQLite `CREATE TRIGGER ... BEGIN ... END;` blocks.

See: decisions/step0.4_database_schema_design.md
See: decisions/step4.5_database_persistence_and_analytical_deduplication.md
"""

from __future__ import annotations

import re
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Final

__all__ = [
    "DatabaseDialect",
    "detect_database_dialect",
    "load_schema_ddl_statements",
]

_DOLLAR_QUOTE_TAG_PATTERN: Final[re.Pattern[str]] = re.compile(r"\$[A-Za-z_0-9]*\$")
_SQL_IDENTIFIER_PATTERN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_SQLITE_URL_PREFIXES: Final[tuple[str, ...]] = ("sqlite:", "sqlite+")
_POSTGRESQL_URL_PREFIXES: Final[tuple[str, ...]] = (
    "postgresql:",
    "postgresql+",
    "postgres:",
    "postgres+",
)


class DatabaseDialect(StrEnum):
    """Supported relational ledger persistence backends."""

    SQLITE = "sqlite"
    POSTGRESQL = "postgresql"


_SCHEMA_FILENAME_BY_DIALECT: Final[dict[DatabaseDialect, str]] = {
    DatabaseDialect.SQLITE: "sqlite_schema.sql",
    DatabaseDialect.POSTGRESQL: "postgres_schema.sql",
}


def detect_database_dialect(database_url: str) -> DatabaseDialect:
    """Determines the relational database dialect from a SQLAlchemy connection URL.

    Args:
        database_url: SQLAlchemy database URL (e.g., 'sqlite:///...' or
            'postgresql+psycopg://...').

    Returns:
        Matching DatabaseDialect enum member.

    Raises:
        ValueError: If the URL scheme is empty or not a supported SQLite/PostgreSQL dialect.
    """
    normalized_url = database_url.strip().lower()
    if normalized_url.startswith(_SQLITE_URL_PREFIXES):
        return DatabaseDialect.SQLITE
    if normalized_url.startswith(_POSTGRESQL_URL_PREFIXES):
        return DatabaseDialect.POSTGRESQL
    raise ValueError(
        f"Unsupported relational database URL dialect: '{database_url}'. "
        "Expected a 'sqlite://' or 'postgresql://' connection URI."
    )


@lru_cache(maxsize=2)
def load_schema_ddl_statements(dialect: DatabaseDialect) -> tuple[str, ...]:
    """Loads and splits idempotent DDL statements for the requested database dialect.

    Preserves PostgreSQL dollar-quoted (`$$ ... $$`) PL/pgSQL trigger functions and SQLite
    `CREATE TRIGGER ... BEGIN ... END;` blocks without splitting internal semicolons.

    Args:
        dialect: Target relational database dialect (SQLite or PostgreSQL).

    Returns:
        Ordered tuple of executable SQL DDL statements terminating with ';'.
    """
    schema_filename = _SCHEMA_FILENAME_BY_DIALECT[dialect]
    schema_path = Path(__file__).with_name("schema") / schema_filename
    raw_schema_text = schema_path.read_text(encoding="utf-8")
    return _split_sql_statements(raw_schema_text)


# -----------------------------------------------------------------------------
# Private Module Helpers (Strictly at Bottom)
# -----------------------------------------------------------------------------


def _consume_non_code_span(sql_text: str, start_index: int) -> int | None:
    """Consumes a SQL comment, single-quoted string, or dollar-quoted block from start_index."""
    if sql_text.startswith("--", start_index):
        newline_index = sql_text.find("\n", start_index + 2)
        return len(sql_text) if newline_index == -1 else newline_index + 1

    if sql_text.startswith("/*", start_index):
        close_index = sql_text.find("*/", start_index + 2)
        return len(sql_text) if close_index == -1 else close_index + 2

    if sql_text[start_index] == "'":
        cursor = start_index + 1
        while cursor < len(sql_text):
            if sql_text[cursor] == "'":
                if cursor + 1 < len(sql_text) and sql_text[cursor + 1] == "'":
                    cursor += 2
                    continue
                return cursor + 1
            cursor += 1
        return len(sql_text)

    if sql_text[start_index] == "$":
        tag_match = _DOLLAR_QUOTE_TAG_PATTERN.match(sql_text, start_index)
        if tag_match is not None:
            dollar_tag = tag_match.group(0)
            close_index = sql_text.find(dollar_tag, tag_match.end())
            return len(sql_text) if close_index == -1 else close_index + len(dollar_tag)

    return None


def _strip_leading_sql_comments(raw_statement: str) -> str:
    """Removes leading whitespace and SQL comment blocks from a candidate statement."""
    cursor = 0
    statement_length = len(raw_statement)
    while cursor < statement_length:
        while cursor < statement_length and raw_statement[cursor].isspace():
            cursor += 1
        if raw_statement.startswith("--", cursor):
            newline_index = raw_statement.find("\n", cursor + 2)
            cursor = statement_length if newline_index == -1 else newline_index + 1
            continue
        if raw_statement.startswith("/*", cursor):
            close_index = raw_statement.find("*/", cursor + 2)
            cursor = statement_length if close_index == -1 else close_index + 2
            continue
        break
    return raw_statement[cursor:].strip()


def _is_create_trigger_header(chunks: list[str]) -> bool:
    """Returns True when buffered SQL begins with a SQLite CREATE [TEMP] TRIGGER statement."""
    cleaned_prefix = _strip_leading_sql_comments("".join(chunks)).upper()
    return cleaned_prefix.startswith(
        ("CREATE TRIGGER", "CREATE TEMP TRIGGER", "CREATE TEMPORARY TRIGGER")
    )


def _split_sql_statements(raw_sql: str) -> tuple[str, ...]:
    """Splits a SQL DDL file into executable statements preserving $$ and BEGIN..END blocks."""
    statements: list[str] = []
    current_chunks: list[str] = []
    trigger_begin_depth = 0
    index = 0
    sql_length = len(raw_sql)

    while index < sql_length:
        span_end = _consume_non_code_span(raw_sql, index)
        if span_end is not None:
            current_chunks.append(raw_sql[index:span_end])
            index = span_end
            continue

        character = raw_sql[index]
        if character.isalpha() or character == "_":
            keyword_match = _SQL_IDENTIFIER_PATTERN.match(raw_sql, index)
            if keyword_match is not None:
                word = keyword_match.group(0)
                upper_word = word.upper()
                if upper_word == "BEGIN" and _is_create_trigger_header(current_chunks):
                    trigger_begin_depth += 1
                elif upper_word == "END" and trigger_begin_depth > 0:
                    trigger_begin_depth -= 1
                current_chunks.append(word)
                index = keyword_match.end()
                continue

        current_chunks.append(character)
        if character == ";" and trigger_begin_depth == 0:
            cleaned_statement = _strip_leading_sql_comments("".join(current_chunks))
            if cleaned_statement:
                statements.append(cleaned_statement)
            current_chunks = []
        index += 1

    trailing_statement = _strip_leading_sql_comments("".join(current_chunks))
    if trailing_statement:
        statements.append(
            trailing_statement if trailing_statement.endswith(";") else f"{trailing_statement};"
        )
    return tuple(statements)
