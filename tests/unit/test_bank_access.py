# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Per-key bank access: the policy, and the Hindsight extensions that enforce it.

The extensions import Hindsight's extension classes, which the charm's test
environment does not install. A stand-in for the few names they use lets them
be imported here; the integration and spread suites run them in Hindsight.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from dataclasses import dataclass, field

import pytest

from bank_access.policy import ADMIN, PolicyError, load_policy

ADMIN_KEY = "k-admin"
KEYS = {"alice": "k-alice", "auditor": "k-auditor"}
ACCESS = {
    "alice": {"banks": ["alice-*"], "read-banks": ["shared"]},
    "auditor": {"read-banks": ["*"]},
}


def _stand_in_hindsight(monkeypatch):
    """Install the parts of ``hindsight_api`` the extensions import."""

    class AuthenticationError(Exception):
        pass

    @dataclass
    class TenantContext:
        schema_name: str

    @dataclass
    class Tenant:
        schema: str
        tenant_id: str | None = None

    class Extension:
        def __init__(self, config):
            self.config = config

    @dataclass
    class ValidationResult:
        allowed: bool
        reason: str | None = None
        status_code: int = 403

        @classmethod
        def accept(cls):
            return cls(True)

        @classmethod
        def reject(cls, reason, status_code=403):
            return cls(False, reason, status_code)

    @dataclass
    class BankListScope:
        bank_ids: list | None = None

    @dataclass
    class BankListResult:
        banks: list = field(default_factory=list)

    modules = {
        "hindsight_api": types.ModuleType("hindsight_api"),
        "hindsight_api.config": types.SimpleNamespace(
            get_config=lambda: types.SimpleNamespace(database_schema="public")
        ),
        "hindsight_api.extensions": types.ModuleType("hindsight_api.extensions"),
        "hindsight_api.extensions.tenant": types.SimpleNamespace(
            AuthenticationError=AuthenticationError,
            Tenant=Tenant,
            TenantContext=TenantContext,
            TenantExtension=Extension,
        ),
        "hindsight_api.extensions.operation_validator": types.SimpleNamespace(
            BankListResult=BankListResult,
            BankListScope=BankListScope,
            OperationValidatorExtension=Extension,
            ValidationResult=ValidationResult,
        ),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.delitem(sys.modules, "bank_access.extension", raising=False)
    import bank_access.extension as extension

    return extension, AuthenticationError


@pytest.fixture
def ext(monkeypatch):
    return _stand_in_hindsight(monkeypatch)


CONFIG = {"api_key": ADMIN_KEY, "client_keys": json.dumps(KEYS), "bank_access": json.dumps(ACCESS)}


def _context(tenant=None, internal=False, api_key=None):
    return types.SimpleNamespace(tenant_id=tenant, internal=internal, api_key=api_key)


def _run(coroutine):
    return asyncio.run(coroutine)


# --- The policy ---------------------------------------------------------------


def test_patterns_match_the_whole_name_case_sensitively():
    alice = load_policy(ADMIN_KEY, KEYS, json.dumps(ACCESS)).client("alice")
    assert alice.can_write("alice-notes") and alice.can_read("shared")
    assert not alice.can_write("shared")
    assert not alice.can_read("ALICE-notes") and not alice.can_read("xalice-notes")


def test_each_key_is_identified():
    policy = load_policy(ADMIN_KEY, KEYS, json.dumps(ACCESS))
    assert policy.identify(ADMIN_KEY) == ADMIN
    assert policy.identify("k-alice").name == "alice"
    assert policy.identify("k-wrong") is None and policy.identify(None) is None


@pytest.mark.parametrize(
    "keys, access, message",
    [
        (KEYS, "[]", "must map client names"),
        (KEYS, "{not json", "not valid"),
        (KEYS, json.dumps({"Alice": {}}), "invalid client name"),
        (KEYS, json.dumps({"admin": {}}), "invalid client name"),
        (KEYS, json.dumps({"alice": {"write": ["x"]}}), "only 'banks' and 'read-banks'"),
        (KEYS, json.dumps({"alice": {"banks": "x"}}), "list of names or patterns"),
        (KEYS, json.dumps({"alice": {"banks": ""}}), "list of names or patterns"),
        (KEYS, json.dumps({"alice": {"banks": False}}), "list of names or patterns"),
        (KEYS, json.dumps({"alice": {"read-banks": {}}}), "list of names or patterns"),
        (KEYS, json.dumps({"alice": None}), "only 'banks' and 'read-banks'"),
        (KEYS, "[]", "must map client names"),
        (KEYS, "false", "must map client names"),
        (KEYS, "0", "must map client names"),
        ({}, json.dumps({"alice": {}}), "no key for this client"),
        (
            {"alice": ADMIN_KEY},
            json.dumps({"alice": {}}),
            "the admin key, the grants key or another client's",
        ),
        (
            {"a": "k", "b": "k"},
            json.dumps({"a": {}, "b": {}}),
            "the admin key, the grants key or another client's",
        ),
    ],
)
def test_an_invalid_policy_names_the_problem(keys, access, message):
    """FR-013."""
    with pytest.raises(PolicyError, match=message):
        load_policy(ADMIN_KEY, keys, access)


def test_the_admin_key_is_required():
    with pytest.raises(PolicyError, match="admin key"):
        load_policy("", KEYS, json.dumps(ACCESS))


# --- The tenant extension -----------------------------------------------------


def test_each_key_is_marked_with_its_client_on_the_one_schema(ext):
    """FR-001, FR-015."""
    extension, _ = ext
    tenant = extension.BankAccessTenant(CONFIG)
    for key, mark in ((ADMIN_KEY, ADMIN), ("k-alice", "alice")):
        context = _context(api_key=key)
        assert _run(tenant.authenticate(context)).schema_name == "public"
        assert context.tenant_id == mark


def test_an_unknown_key_is_refused(ext):
    """FR-001."""
    extension, authentication_error = ext
    with pytest.raises(authentication_error):
        _run(extension.BankAccessTenant(CONFIG).authenticate(_context(api_key="k-wrong")))


# --- The validator --------------------------------------------------------------


def _bank(tenant, bank_id, internal=False):
    return types.SimpleNamespace(request_context=_context(tenant, internal), bank_id=bank_id)


READS = (
    "validate_bank_read",
    "validate_recall",
    "validate_reflect",
    "validate_mental_model_get",
    "validate_knowledge_bank_read",
)
WRITES = (
    "validate_bank_write",
    "validate_retain",
    "validate_consolidate",
    "validate_mental_model_refresh",
    "validate_memory_update",
    "validate_create_bank",
    "validate_import",
    "validate_knowledge_bank_write",
    "validate_create_knowledge_bank",
)


@pytest.mark.parametrize("hook", READS + WRITES)
def test_every_hook_follows_the_key(ext, hook):
    """FR-002, FR-004, FR-005."""
    extension, _ = ext
    validator = extension.BankAccessValidator(CONFIG)
    write = hook in WRITES

    def allowed(tenant, bank, internal=False):
        return _run(getattr(validator, hook)(_bank(tenant, bank, internal))).allowed

    assert allowed("alice", "alice-notes")
    assert allowed("alice", "shared") is not write
    assert not allowed("alice", "bob-notes")
    assert allowed("auditor", "bob-notes") is not write
    assert allowed(ADMIN, "bob-notes")
    # Hindsight's own background work was authorized when it was asked for.
    assert allowed(None, "bob-notes", internal=True)
    # A request that was never identified, or names a client no longer configured.
    assert not allowed(None, "alice-notes")
    assert not allowed("mallory", "alice-notes")


def test_a_read_only_refusal_says_so(ext):
    """FR-006."""
    extension, _ = ext
    validator = extension.BankAccessValidator(CONFIG)
    result = _run(validator.validate_retain(_bank("alice", "shared")))
    assert (result.allowed, result.status_code) == (False, 403)
    assert "read-only" in result.reason
    result = _run(validator.validate_recall(_bank("alice", "bob-notes")))
    assert "no access" in result.reason


def test_a_client_lists_only_the_banks_it_may_read(ext):
    """FR-003: Hindsight filters the whole list, then pages it."""
    extension, _ = ext
    validator = extension.BankAccessValidator(CONFIG)
    banks = [{"bank_id": b} for b in ("alice-notes", "shared", "bob-notes")]
    for list_scope, list_filter in (
        ("bank_list_scope", "filter_bank_list"),
        ("knowledge_bank_list_scope", "filter_knowledge_bank_list"),
    ):
        assert _run(getattr(validator, list_scope)(_context("alice"))) is None
        assert _run(getattr(validator, list_scope)(_context(ADMIN))).bank_ids is None
        listed = _run(
            getattr(validator, list_filter)(
                types.SimpleNamespace(banks=banks, request_context=_context("alice"))
            )
        )
        assert [b["bank_id"] for b in listed.banks] == ["alice-notes", "shared"]
        unknown = _run(
            getattr(validator, list_filter)(
                types.SimpleNamespace(banks=banks, request_context=_context(None))
            )
        )
        assert unknown.banks == []


def test_mcp_offers_each_key_only_the_tools_it_may_use(ext):
    """FR-010."""
    extension, _ = ext
    validator = extension.BankAccessValidator(CONFIG)
    tools = frozenset({"recall", "reflect", "retain", "delete_bank", "list_banks"})

    def offered(tenant, bank):
        return _run(validator.filter_mcp_tools(bank, _context(tenant), tools))

    assert offered("alice", "alice-notes") == tools
    assert offered("alice", "shared") == {"recall", "reflect", "list_banks"}
    assert offered("alice", "bob-notes") == frozenset()
    assert offered(ADMIN, "bob-notes") == tools
    assert offered(None, "alice-notes") == frozenset()


def test_a_refusal_logs_the_client_and_the_reason_and_no_key(ext, caplog):
    """FR-017."""
    extension, _ = ext
    validator = extension.BankAccessValidator(CONFIG)
    with caplog.at_level("INFO", logger="hindsight.bank_access"):
        _run(validator.validate_retain(_bank("alice", "shared")))
        _run(validator.validate_recall(_bank("alice", "bob-notes")))
    text = caplog.text
    assert "denied alice: bank 'shared' is read-only" in text
    assert "denied alice: this API key has no access to bank 'bob-notes'" in text
    for key in (ADMIN_KEY, *KEYS.values()):
        assert key not in text
