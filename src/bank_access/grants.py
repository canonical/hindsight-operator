# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Grants of banks to members and applications (requirements/002, FR-010, FR-011).

One table in a schema of its own in Hindsight's database, on the connection
pool of Hindsight's engine. Every read goes to the database, so a grant or a
withdrawal applies to the next request on every unit.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

SCHEMA = "bank_access"
_DDL = (
    f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}",
    f"""CREATE TABLE IF NOT EXISTS {SCHEMA}.grants (
        bank_id text NOT NULL,
        grantee text NOT NULL,
        granted_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (bank_id, grantee)
    )""",
    f"CREATE INDEX IF NOT EXISTS grants_by_grantee ON {SCHEMA}.grants (grantee)",
)

_EMAIL = re.compile(r"^[^@\s,;<>()\[\]\"]+@[^@\s,;<>()\[\]\"]+$")
_CLIENT_ID = re.compile(r"^[A-Za-z0-9._~:-]{1,255}$")


class InvalidGranteeError(ValueError):
    """A grantee is neither one email address nor a client ID."""


def grantee(value: str) -> str:
    """The grantee as stored: an email in lowercase, or a client ID as given."""
    if "@" in value:
        if not _EMAIL.match(value):
            raise InvalidGranteeError("a grantee with @ must be one email address")
        return value.lower()
    if not _CLIENT_ID.match(value):
        raise InvalidGranteeError("a grantee must be an email address or a client ID")
    return value


class Grants:
    """The grants table, created the first time it is used."""

    def __init__(self, get_pool: Callable[[], Awaitable[Any]]):
        self._get_pool = get_pool
        self._ready = False
        self._lock = asyncio.Lock()

    async def _pool(self):
        pool = await self._get_pool()
        if self._ready:
            return pool
        async with self._lock:
            if not self._ready:
                async with pool.acquire() as conn, conn.transaction():
                    # Units starting together would race on CREATE SCHEMA.
                    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('bank_access'))")
                    for statement in _DDL:
                        await conn.execute(statement)
                self._ready = True
        return pool

    async def banks_of(self, name: str) -> frozenset[str]:
        pool = await self._pool()
        rows = await pool.fetch(f"SELECT bank_id FROM {SCHEMA}.grants WHERE grantee = $1", name)
        return frozenset(row["bank_id"] for row in rows)

    async def holders(self, bank_id: str) -> list[str]:
        pool = await self._pool()
        rows = await pool.fetch(
            f"SELECT grantee FROM {SCHEMA}.grants WHERE bank_id = $1 ORDER BY grantee", bank_id
        )
        return [row["grantee"] for row in rows]

    async def grant(self, bank_id: str, name: str) -> None:
        pool = await self._pool()
        await pool.execute(
            f"INSERT INTO {SCHEMA}.grants (bank_id, grantee) VALUES ($1, $2) "
            "ON CONFLICT DO NOTHING",
            bank_id,
            name,
        )

    async def withdraw(self, bank_id: str, name: str) -> bool:
        """Withdraw a grant; False if there was none."""
        pool = await self._pool()
        status = await pool.execute(
            f"DELETE FROM {SCHEMA}.grants WHERE bank_id = $1 AND grantee = $2", bank_id, name
        )
        return status != "DELETE 0"
