# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Per-key bank access, enforced inside Hindsight through its extension hooks.

The charm pushes this package into the workload and names the two classes in
Hindsight's extension settings (requirements/001-per-key-bank-access):

- :class:`BankAccessTenant` identifies the caller by its API key and marks the
  request with the client's name, or :data:`policy.ADMIN`, as its tenant id.
  Every client shares Hindsight's one schema.
- :class:`BankAccessValidator` decides every bank operation from that mark.
  Hindsight names each operation as a read or a write, so the validator needs
  no list of routes: an operation a later release adds is still a read or a
  write of one bank.

With member access on (requirements/002-member-bank-access), the tenant
extension also accepts tokens from the configured issuer, and marks a member
``member:<email>`` and an application ``app:<client id>``. The validator gives
them exactly the banks granted to them, read from :mod:`bank_access.grants`.

Hindsight's own background work (``internal``) was authorized when it was
asked for, and passes. A request that reaches a hook without having been
identified is refused.

Runs in the Hindsight image (Python 3.11).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from hindsight_api.config import get_config
from hindsight_api.extensions.operation_validator import (
    BankListResult,
    BankListScope,
    OperationValidatorExtension,
    ValidationResult,
)
from hindsight_api.extensions.tenant import (
    AuthenticationError,
    Tenant,
    TenantContext,
    TenantExtension,
)

from bank_access import members
from bank_access.grants import Grants
from bank_access.policy import ADMIN, GRANTS, Client, load_policy

logger = logging.getLogger("hindsight.bank_access")

# MCP tools that only read, shown on banks a key may read but not write. Any
# other tool is shown only where the key may write. A tool's call is checked
# by the hooks below whichever list it is on; these lists only decide what a
# client is offered.
READ_TOOLS = frozenset(
    {
        "recall",
        "reflect",
        "get_bank",
        "get_bank_stats",
        "get_document",
        "get_memory",
        "get_mental_model",
        "get_operation",
        "get_page",
        "get_page_tree",
        "get_session",
        "get_knowledge_bank",
        "get_knowledge_document",
        "list_banks",
        "list_directives",
        "list_documents",
        "list_memories",
        "list_mental_models",
        "list_operations",
        "list_sessions",
        "list_tags",
        "list_knowledge_banks",
        "list_knowledge_documents",
        "list_knowledge_tags",
        "search_mental_models",
        "search_pages",
        "search_sessions",
        "search_knowledge_bank",
    }
)


def _policy(config: dict[str, str]):
    return load_policy(
        config.get("api_key", ""),
        json.loads(config.get("client_keys") or "{}"),
        config.get("bank_access") or "{}",
        config.get("grants_key", ""),
    )


# The grants key is identified, so that a refusal can say what it is for, and
# reaches no bank (002 FR-009).
_GRANTS_KEY = Client(name="the grants key", key="")


@dataclass(frozen=True)
class Grantee:
    """A member or an application, and the banks granted to it (002 FR-003)."""

    name: str
    banks: frozenset[str]

    def can_write(self, bank: str) -> bool:
        return bank in self.banks

    def can_read(self, bank: str) -> bool:
        return bank in self.banks


class BankAccessTenant(TenantExtension):
    """Accept the admin key and each client's key, all on Hindsight's one schema.

    Settings: ``HINDSIGHT_API_TENANT_API_KEY`` (the admin key),
    ``HINDSIGHT_API_TENANT_CLIENT_KEYS`` and ``HINDSIGHT_API_TENANT_BANK_ACCESS``,
    and for member access ``_GRANTS_KEY``, ``_MEMBER_ISSUER`` and
    ``_MEMBER_AUDIENCE``.
    """

    def __init__(self, config: dict[str, str]):
        super().__init__(config)
        self.policy = _policy(config)
        issuer = config.get("member_issuer", "")
        self.issuer = members.Issuer(issuer, config.get("member_audience", "")) if issuer else None

    async def authenticate(self, context):
        token = context.api_key
        caller = self.policy.identify(token)
        if caller in (ADMIN, GRANTS):
            context.tenant_id = caller
        elif caller is not None:
            context.tenant_id = caller.name
        elif self.issuer is not None and members.looks_like_token(token):
            context.tenant_id = (await self._verify(token)).mark
        else:
            raise AuthenticationError("Invalid API key")
        return TenantContext(schema_name=get_config().database_schema)

    async def _verify(self, token: str) -> members.Identity:
        try:
            return await self.issuer.verify(token)
        except members.InvalidTokenError as exc:
            raise AuthenticationError(f"Invalid token: {exc}") from exc
        except members.IssuerUnavailableError as exc:
            logger.warning("%s", exc)
            # 002 FR-015: the caller may retry, unlike for a bad token.
            from fastapi import HTTPException

            raise HTTPException(503, "the identity provider's keys are unavailable") from exc

    async def list_tenants(self):
        return [Tenant(schema=get_config().database_schema)]


class BankAccessValidator(OperationValidatorExtension):
    """Allow each client the banks its patterns give it, and the admin every bank.

    Settings: the same three as :class:`BankAccessTenant`, under
    ``HINDSIGHT_API_OPERATION_VALIDATOR_``.
    """

    def __init__(self, config: dict[str, str], grants: Grants | None = None):
        super().__init__(config)
        self.policy = _policy(config)
        self.members_on = bool(config.get("member_issuer"))
        self._grants = grants

    @property
    def grants(self) -> Grants:
        if self._grants is None:
            engine = self.context.get_memory_engine()
            self._grants = Grants(engine._get_pool)
        return self._grants

    async def _caller(self, request_context):
        """``ADMIN`` for the admin and Hindsight's own work, the caller, or None if unknown."""
        if request_context is not None and request_context.internal:
            return ADMIN
        tenant = getattr(request_context, "tenant_id", None)
        if tenant == ADMIN:
            return ADMIN
        if tenant == GRANTS:
            return _GRANTS_KEY
        identity = members.from_mark(tenant)
        if identity is not None:
            if not self.members_on:
                return None
            return Grantee(identity.name, await self.grants.banks_of(identity.name))
        return self.policy.client(tenant)

    async def _decide(self, request_context, bank_id: str, write: bool, delete: bool = False):
        caller = await self._caller(request_context)
        if delete and isinstance(caller, Grantee):
            reason = "a member or an application cannot delete a bank"
            logger.info("denied %s: %s", caller.name, reason)
            return ValidationResult.reject(reason, 403)
        if caller == ADMIN:
            return ValidationResult.accept()
        if caller is None:
            return ValidationResult.reject("this request was not identified", 401)
        if caller.can_write(bank_id) or (not write and caller.can_read(bank_id)):
            return ValidationResult.accept()
        if write and caller.can_read(bank_id):
            reason = f"bank {bank_id!r} is read-only for this API key"
        else:
            reason = f"this API key has no access to bank {bank_id!r}"
        logger.info("denied %s: %s", caller.name, reason)
        return ValidationResult.reject(reason, 403)

    async def _read(self, ctx):
        return await self._decide(ctx.request_context, ctx.bank_id, write=False)

    async def _write(self, ctx):
        delete = getattr(getattr(ctx, "operation", None), "value", None) == "delete_bank"
        return await self._decide(ctx.request_context, ctx.bank_id, write=True, delete=delete)

    # Reads of one bank.
    async def validate_bank_read(self, ctx):
        return await self._read(ctx)

    async def validate_recall(self, ctx):
        return await self._read(ctx)

    async def validate_reflect(self, ctx):
        return await self._read(ctx)

    async def validate_mental_model_get(self, ctx):
        return await self._read(ctx)

    async def validate_knowledge_bank_read(self, ctx):
        return await self._read(ctx)

    # Writes to one bank, and the banks a write creates.
    async def validate_bank_write(self, ctx):
        return await self._write(ctx)

    async def validate_retain(self, ctx):
        return await self._write(ctx)

    async def validate_consolidate(self, ctx):
        return await self._write(ctx)

    async def validate_mental_model_refresh(self, ctx):
        return await self._write(ctx)

    async def validate_memory_update(self, ctx):
        return await self._write(ctx)

    async def validate_create_bank(self, ctx):
        return await self._write(ctx)

    async def validate_import(self, ctx):
        return await self._write(ctx)

    async def validate_knowledge_bank_write(self, ctx):
        return await self._write(ctx)

    async def validate_create_knowledge_bank(self, ctx):
        return await self._write(ctx)

    # Bank lists: the admin reads one page of every bank, a client only its own.
    async def bank_list_scope(self, request_context):
        return (
            BankListScope(bank_ids=None) if await self._caller(request_context) == ADMIN else None
        )

    async def filter_bank_list(self, ctx):
        return BankListResult(banks=await self._visible(ctx.request_context, ctx.banks))

    async def knowledge_bank_list_scope(self, request_context):
        return await self.bank_list_scope(request_context)

    async def filter_knowledge_bank_list(self, ctx):
        return BankListResult(banks=await self._visible(ctx.request_context, ctx.banks))

    async def _visible(self, request_context, banks):
        caller = await self._caller(request_context)
        if caller == ADMIN:
            return banks
        if caller is None:
            return []
        return [b for b in banks if caller.can_read(str(b.get("bank_id") or b.get("id") or ""))]

    async def filter_mcp_tools(self, bank_id, request_context, tools):
        """The tools a key is offered on its MCP session's bank.

        On ``/mcp/<bank>/`` that is the bank in the URL. The multi-bank ``/mcp/``
        uses Hindsight's default bank (``HINDSIGHT_MCP_BANK_ID``), so a client
        that cannot read it is offered nothing there.
        """
        caller = await self._caller(request_context)
        if caller == ADMIN:
            return tools
        if caller is None or not bank_id or not caller.can_read(bank_id):
            return frozenset()
        return tools if caller.can_write(bank_id) else tools & READ_TOOLS
