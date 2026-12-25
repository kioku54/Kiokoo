"""Capture the SQL the application really runs, and EXPLAIN ANALYZE it."""

import contextlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession


@dataclass
class CapturedQuery:
    statement: str
    parameters: Any


@contextlib.contextmanager
def capture_sql(engine: AsyncEngine) -> Iterator[list[CapturedQuery]]:
    """Record every statement executed on ``engine`` inside the block."""
    captured: list[CapturedQuery] = []

    def before(conn: Any, cursor: Any, statement: str, parameters: Any, *args: Any) -> None:
        captured.append(CapturedQuery(statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", before)
    try:
        yield captured
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before)


def find(captured: list[CapturedQuery], pattern: str) -> CapturedQuery:
    """The first captured statement matching ``pattern`` (regex, DOTALL)."""
    for q in captured:
        if re.search(pattern, q.statement, re.DOTALL):
            return q
    raise AssertionError(f"no captured statement matches {pattern!r}")


@dataclass
class Plan:
    text: str
    execution_ms: float
    planning_ms: float

    def uses(self, name: str) -> bool:
        return name in self.text

    @property
    def seq_scans(self) -> list[str]:
        return re.findall(r"Seq Scan on (\w+)", self.text)


async def explain(session: AsyncSession, query: CapturedQuery) -> Plan:
    """EXPLAIN (ANALYZE, BUFFERS) inside a rolled-back savepoint (safe for UPDATE/FOR UPDATE)."""
    conn = await session.connection()
    async with conn.begin_nested() as sp:
        rows = await conn.exec_driver_sql(
            "EXPLAIN (ANALYZE, BUFFERS) " + query.statement, query.parameters
        )
        lines = [r[0] for r in rows]
        await sp.rollback()
    text = "\n".join(lines)
    execution = re.search(r"Execution Time: ([\d.]+) ms", text)
    planning = re.search(r"Planning Time: ([\d.]+) ms", text)
    return Plan(
        text=text,
        execution_ms=float(execution.group(1)) if execution else float("nan"),
        planning_ms=float(planning.group(1)) if planning else float("nan"),
    )
