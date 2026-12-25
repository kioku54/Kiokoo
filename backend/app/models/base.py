"""Declarative base, constraint naming convention and shared column types."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, MetaData, Text, TypeDecorator, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase

# Deterministic constraint names so migrations can reference (and drop) them.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Server-side default for every uuid primary key (built in since Postgres 13).
UUID_PK_DEFAULT = text("gen_random_uuid()")


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {
        str: Text(),
        uuid.UUID: UUID(as_uuid=True),
        datetime: DateTime(timezone=True),
    }


class StrEnumText[E: StrEnum](TypeDecorator[E]):
    """Stores a ``StrEnum`` as plain ``text``; loads it back as the enum member.

    The database type stays ``text`` (validated by a CHECK constraint built with
    :func:`enum_check`), so adding a value never needs an ``ALTER TYPE``.
    """

    impl = Text
    cache_ok = True

    def __init__(self, enum_cls: type[E]) -> None:
        super().__init__()
        self.enum_cls = enum_cls

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return self.enum_cls(value).value

    def process_result_value(self, value: Any, dialect: Dialect) -> E | None:
        if value is None:
            return None
        return self.enum_cls(value)


def enum_check(column: str, enum_cls: type[StrEnum], *, name: str | None = None) -> CheckConstraint:
    """``CHECK (<column> IN (...))`` listing every member of ``enum_cls``.

    The constraint is named ``ck_<table>_<name or column>`` via the naming convention.
    """
    values = ", ".join(f"'{member.value}'" for member in enum_cls)
    return CheckConstraint(f"{column} IN ({values})", name=name or column)
