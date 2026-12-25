# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""The grants API (requirements/002, FR-007 to FR-009), served by Hindsight under ``/ext/``.

A provisioning system creates banks and grants them to members, by email, and
to applications, by client ID. It sends the grants key, which reaches these
routes and nothing else. The admin key is accepted too.

Settings: ``HINDSIGHT_API_HTTP_API_KEY`` (the admin key) and
``HINDSIGHT_API_HTTP_GRANTS_KEY``. With no grants key, member access is off and
every route answers 404.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Header, HTTPException
from hindsight_api.extensions.http import HttpExtension
from hindsight_api.models import RequestContext

from bank_access.grants import Grants, InvalidGranteeError, grantee


def _matches(value: str, key: str) -> bool:
    return bool(key) and hmac.compare_digest(value.encode(), key.encode())


class GrantsApi(HttpExtension):
    def __init__(self, config: dict[str, str]):
        super().__init__(config)
        self.admin_key = config.get("api_key", "")
        self.grants_key = config.get("grants_key", "")

    def get_router(self, memory, grants: Grants | None = None) -> APIRouter:
        router = APIRouter()
        grants = grants or Grants(memory._get_pool)

        def admin():
            # Hindsight's own engine creates and reads banks, as the admin.
            return RequestContext(api_key=self.admin_key)

        def authorize(authorization: str | None) -> None:
            if not self.grants_key:
                raise HTTPException(404, "member access is off")
            scheme, _, value = (authorization or "").partition(" ")
            value = value.strip()
            if scheme.lower() != "bearer" or not (
                _matches(value, self.grants_key) or _matches(value, self.admin_key)
            ):
                raise HTTPException(401, "the grants API needs the grants key")

        async def exists(bank: str) -> bool:
            return await memory.get_bank_profile(bank, request_context=admin()) is not None

        def checked(value: str) -> str:
            try:
                return grantee(value)
            except InvalidGranteeError as exc:
                raise HTTPException(400, str(exc)) from exc

        @router.put("/admin/banks/{bank}")
        async def create_bank(bank: str, authorization: str | None = Header(default=None)):
            authorize(authorization)
            created = not await exists(bank)
            if created:
                try:
                    await memory.ensure_bank_profile(bank, request_context=admin())
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
            return {"bank_id": bank, "created": created}

        @router.get("/admin/banks/{bank}/grants")
        async def list_grants(bank: str, authorization: str | None = Header(default=None)):
            authorize(authorization)
            if not await exists(bank):
                raise HTTPException(404, f"no bank {bank!r}")
            return {"grants": await grants.holders(bank)}

        @router.put("/admin/banks/{bank}/grants/{who}")
        async def give(bank: str, who: str, authorization: str | None = Header(default=None)):
            authorize(authorization)
            name = checked(who)
            if not await exists(bank):
                raise HTTPException(404, f"no bank {bank!r}")
            await grants.grant(bank, name)
            return {"bank_id": bank, "grantee": name}

        @router.delete("/admin/banks/{bank}/grants/{who}")
        async def withdraw(bank: str, who: str, authorization: str | None = Header(default=None)):
            authorize(authorization)
            name = checked(who)
            if not await grants.withdraw(bank, name):
                raise HTTPException(404, f"{name} holds no grant of {bank!r}")
            return {"bank_id": bank, "grantee": name}

        return router
