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

Hindsight's own background work (``internal``) was authorized when it was
asked for, and passes. A request that reaches a hook without having been
identified is refused.

Runs in the Hindsight image (Python 3.11).
"""

from __future__ import annotations

import json
import logging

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

from bank_access.policy import ADMIN, load_policy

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
    )


class BankAccessTenant(TenantExtension):
    """Accept the admin key and each client's key, all on Hindsight's one schema.

    Settings: ``HINDSIGHT_API_TENANT_API_KEY`` (the admin key),
    ``HINDSIGHT_API_TENANT_CLIENT_KEYS`` and ``HINDSIGHT_API_TENANT_BANK_ACCESS``.
    """

    def __init__(self, config: dict[str, str]):
        super().__init__(config)
        self.policy = _policy(config)

    async def authenticate(self, context):
        caller = self.policy.identify(context.api_key)
        if caller is None:
            raise AuthenticationError("Invalid API key")
        context.tenant_id = ADMIN if caller == ADMIN else caller.name
        return TenantContext(schema_name=get_config().database_schema)

    async def list_tenants(self):
        return [Tenant(schema=get_config().database_schema)]


class BankAccessValidator(OperationValidatorExtension):
    """Allow each client the banks its patterns give it, and the admin every bank.

    Settings: the same three as :class:`BankAccessTenant`, under
    ``HINDSIGHT_API_OPERATION_VALIDATOR_``.
    """

    def __init__(self, config: dict[str, str]):
        super().__init__(config)
        self.policy = _policy(config)

    def _caller(self, request_context):
        """``ADMIN`` for the admin and Hindsight's own work, the client, or None if unknown."""
        if request_context is not None and request_context.internal:
            return ADMIN
        tenant = getattr(request_context, "tenant_id", None)
        if tenant == ADMIN:
            return ADMIN
        return self.policy.client(tenant)

    def _decide(self, request_context, bank_id: str, write: bool):
        caller = self._caller(request_context)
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

    def _read(self, ctx):
        return self._decide(ctx.request_context, ctx.bank_id, write=False)

    def _write(self, ctx):
        return self._decide(ctx.request_context, ctx.bank_id, write=True)

    # Reads of one bank.
    async def validate_bank_read(self, ctx):
        return self._read(ctx)

    async def validate_recall(self, ctx):
        return self._read(ctx)

    async def validate_reflect(self, ctx):
        return self._read(ctx)

    async def validate_mental_model_get(self, ctx):
        return self._read(ctx)

    async def validate_knowledge_bank_read(self, ctx):
        return self._read(ctx)

    # Writes to one bank, and the banks a write creates.
    async def validate_bank_write(self, ctx):
        return self._write(ctx)

    async def validate_retain(self, ctx):
        return self._write(ctx)

    async def validate_consolidate(self, ctx):
        return self._write(ctx)

    async def validate_mental_model_refresh(self, ctx):
        return self._write(ctx)

    async def validate_memory_update(self, ctx):
        return self._write(ctx)

    async def validate_create_bank(self, ctx):
        return self._write(ctx)

    async def validate_import(self, ctx):
        return self._write(ctx)

    async def validate_knowledge_bank_write(self, ctx):
        return self._write(ctx)

    async def validate_create_knowledge_bank(self, ctx):
        return self._write(ctx)

    # Bank lists: the admin reads one page of every bank, a client only its own.
    async def bank_list_scope(self, request_context):
        return BankListScope(bank_ids=None) if self._caller(request_context) == ADMIN else None

    async def filter_bank_list(self, ctx):
        return BankListResult(banks=self._visible(ctx.request_context, ctx.banks))

    async def knowledge_bank_list_scope(self, request_context):
        return await self.bank_list_scope(request_context)

    async def filter_knowledge_bank_list(self, ctx):
        return BankListResult(banks=self._visible(ctx.request_context, ctx.banks))

    def _visible(self, request_context, banks):
        caller = self._caller(request_context)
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
        caller = self._caller(request_context)
        if caller == ADMIN:
            return tools
        if caller is None or not bank_id or not caller.can_read(bank_id):
            return frozenset()
        return tools if caller.can_write(bank_id) else tools & READ_TOOLS
