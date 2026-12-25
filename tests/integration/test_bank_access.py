# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Per-key bank access (``bank-access``): the charm and the extensions it loads into Hindsight.

Hindsight checks each operation on a bank with the charm's tenant and operation
validator extensions. These tests check that the extensions are loaded, that
each key only sees and uses its own banks, that every bank route of the pinned
image is covered, and that turning the feature off leaves only the admin key.
"""

from __future__ import annotations

import re

import jubilant
import pytest

from conftest import APP
from helpers import api_environment, http, wait_active

UNIT = f"{APP}/0"
ADMIN = "it-admin-key"
KEYS = {"alice": "it-key-alice", "bob": "it-key-bob", "auditor": "it-key-auditor"}
BANK_ACCESS = """
alice:
  banks: [alice-*]
  read-banks: [shared]
bob:
  banks: [bob-*]
auditor:
  read-banks: [alice-*, bob-*, shared]
"""
BANKS = ["alice-notes", "bob-notes", "shared", "private"]


@pytest.fixture(scope="module", autouse=True)
def deployed(juju: jubilant.Juju, charm, resources):
    env = juju.add_secret("hindsight-env", {"tenant-api-key": ADMIN})
    keys = juju.add_secret("hindsight-access-keys", KEYS)
    juju.deploy(charm, APP, resources=resources, storage={"data": "1G"})
    for secret in (env, keys):
        juju.grant_secret(secret, APP)
    juju.config(APP, {"env-secret": env, "access-keys": keys, "bank-access": BANK_ACCESS})
    wait_active(juju)
    for bank in BANKS:
        assert http(juju, UNIT, "PUT", f"/v1/default/banks/{bank}", {}, token=ADMIN).status == 200


def _banks(juju, key):
    response = http(juju, UNIT, "GET", "/v1/default/banks", token=key)
    assert response.status == 200, response.body
    return sorted(b["bank_id"] for b in response.json()["banks"])


def test_hindsight_loads_the_extensions(juju: jubilant.Juju):
    """FR-016."""
    env = api_environment(juju, UNIT)
    assert env["HINDSIGHT_API_TENANT_EXTENSION"] == "bank_access.extension:BankAccessTenant"
    assert (
        env["HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION"]
        == "bank_access.extension:BankAccessValidator"
    )
    assert (env["HINDSIGHT_API_HOST"], env["HINDSIGHT_API_PORT"]) == ("0.0.0.0", "8888")
    assert http(juju, UNIT, "GET", "/health").status == 200


def test_unknown_or_missing_key_is_refused(juju: jubilant.Juju):
    assert http(juju, UNIT, "GET", "/v1/default/banks").status == 401
    assert http(juju, UNIT, "GET", "/v1/default/banks", token="guess").status == 401


def test_admin_sees_every_bank(juju: jubilant.Juju):
    assert _banks(juju, ADMIN) == sorted(BANKS)


def test_each_key_sees_only_its_banks(juju: jubilant.Juju):
    assert _banks(juju, KEYS["alice"]) == ["alice-notes", "shared"]
    assert _banks(juju, KEYS["bob"]) == ["bob-notes"]
    assert _banks(juju, KEYS["auditor"]) == ["alice-notes", "bob-notes", "shared"]


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("POST", "/v1/default/banks/bob-notes/memories/recall", {"query": "x"}),
        ("POST", "/v1/default/banks/bob-notes/memories", {"items": [{"content": "x"}]}),
        ("GET", "/v1/default/banks/bob-notes/documents", None),
        ("POST", "/v1/default/banks/bob-notes/transfer/export", {}),
        ("DELETE", "/v1/default/banks/bob-notes", None),
        ("GET", "/v1/default/banks/private/memories/list", None),
    ],
)
def test_other_tenants_banks_are_refused(juju: jubilant.Juju, method, path, body):
    """FR-004, FR-005. Each body is valid, since Hindsight checks the body before access."""
    response = http(juju, UNIT, method, path, body, token=KEYS["alice"])
    assert response.status == 403, response.body


def test_read_only_access(juju: jubilant.Juju):
    recall = "/v1/default/banks/shared/memories/recall"
    assert http(juju, UNIT, "POST", recall, {"query": "x"}, token=KEYS["alice"]).status == 200
    write = http(
        juju,
        UNIT,
        "POST",
        "/v1/default/banks/shared/memories",
        {"items": [{"content": "x"}], "async": False},
        token=KEYS["alice"],
    )
    assert write.status == 403 and "read-only" in write.body
    create = http(juju, UNIT, "PUT", "/v1/default/banks/auditor-own", {}, token=KEYS["auditor"])
    assert create.status == 403


def test_keys_create_banks_only_within_their_patterns(juju: jubilant.Juju):
    assert (
        http(juju, UNIT, "PUT", "/v1/default/banks/alice-new", {}, token=KEYS["alice"]).status
        == 200
    )
    assert (
        http(juju, UNIT, "PUT", "/v1/default/banks/carol-new", {}, token=KEYS["alice"]).status
        == 403
    )
    assert "alice-new" in _banks(juju, KEYS["alice"])
    assert "alice-new" not in _banks(juju, KEYS["bob"])


def test_a_clone_or_alias_is_held_to_the_real_banks(juju: jubilant.Juju):
    """FR-007, FR-018."""
    clone = "/v1/default/banks/alice-notes/clone?target_bank_id=private-copy"
    assert http(juju, UNIT, "POST", clone, {}, token=KEYS["alice"]).status == 403
    alias = http(
        juju,
        UNIT,
        "POST",
        "/v1/default/banks/alice-notes/aliases",
        {"alias": "bob-x"},
        token=KEYS["alice"],
    )
    assert alias.status == 201, alias.body
    # Bob's requests to the name reach Alice's bank, and are refused.
    recall = "/v1/default/banks/bob-x/memories/recall"
    assert http(juju, UNIT, "POST", recall, {"query": "x"}, token=KEYS["bob"]).status == 403


def test_knowledge_banks_follow_the_same_patterns(juju: jubilant.Juju):
    """FR-003, FR-019."""
    create = "/v1/default/knowledge-banks"
    assert (
        http(juju, UNIT, "POST", create, {"bank_id": "alice-kb"}, token=KEYS["alice"]).status
        == 200
    )
    assert (
        http(juju, UNIT, "POST", create, {"bank_id": "bob-kb"}, token=KEYS["alice"]).status == 403
    )
    listed = http(juju, UNIT, "GET", create, token=KEYS["bob"])
    assert listed.status == 200 and "alice-kb" not in listed.body
    search = "/v1/default/knowledge-banks/alice-kb/search"
    assert http(juju, UNIT, "POST", search, {"query": "x"}, token=KEYS["bob"]).status == 403


_ID = "00000000-0000-4000-8000-000000000000"


def _deref(spec, schema):
    for _ in range(20):
        if not isinstance(schema, dict) or "$ref" not in schema:
            break
        node = spec
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        schema = node
    return schema or {}


def _example(spec, schema, depth=0):
    """A value of the schema with only its required fields, and one item in each list."""
    schema = _deref(spec, schema)
    if depth > 6:
        return None
    for key in ("anyOf", "oneOf"):
        if key in schema:
            options = [o for o in schema[key] if _deref(spec, o).get("type") != "null"]
            return _example(spec, options[0] if options else {}, depth + 1)
    if "allOf" in schema:
        return _example(spec, schema["allOf"][0], depth + 1)
    if "enum" in schema:
        return schema["enum"][0]
    if schema.get("default") is not None:
        return schema["default"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        props = schema.get("properties", {})
        return {k: _example(spec, props.get(k, {}), depth + 1) for k in schema.get("required", [])}
    if kind == "array":
        return [_example(spec, schema.get("items", {}), depth + 1)]
    if kind in ("integer", "number"):
        return max(1, schema.get("minimum", 1))
    if kind == "boolean":
        return False
    if kind == "string":
        return {"uuid": _ID, "date-time": "2026-01-01T00:00:00Z"}.get(schema.get("format"), "x")
    return {}


def _bank_requests(juju, bank):
    """A request to every route under a bank in the pinned image's OpenAPI document.

    Each path parameter is filled in, and each JSON body has its schema's
    required fields, so that most requests pass Hindsight's input checks and
    reach the validator. Knowledge banks created with the bank in the body are
    checked by test_knowledge_banks_follow_the_same_patterns.
    """
    spec = http(juju, UNIT, "GET", "/openapi.json").json()
    for path, operations in spec["paths"].items():
        if "{bank_id}" not in path:
            continue
        concrete = re.sub(r"\{[^}]+\}", _ID, path.replace("{bank_id}", bank))
        for method, operation in operations.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            body = _deref(spec, operation.get("requestBody")).get("content", {})
            schema = body.get("application/json", {}).get("schema")
            yield method.upper(), path, concrete, _example(spec, schema) if schema else None


def test_every_bank_route_is_refused_to_a_key_without_access(juju: jubilant.Juju):
    """FR-008, SC-001: Hindsight asks the validator on every bank route of this image.

    A route that does not answer 403 must answer the admin key the same way:
    then the request was refused for its input before any key was considered,
    and showed nothing of the bank.
    """
    refused, unexplained = 0, []
    for method, path, concrete, body in _bank_requests(juju, "sweep-nobody"):
        status = http(juju, UNIT, method, concrete, body, token=KEYS["bob"]).status
        if status == 403:
            refused += 1
            continue
        admin = http(juju, UNIT, method, concrete, body, token=ADMIN).status
        if not 400 <= status < 500 or status != admin:
            unexplained.append((method, path, status, admin))
    assert not unexplained, f"routes not refused to a key without access: {unexplained}"
    # Most requests are valid, so the sweep shows the validator, not input checks.
    assert refused >= 100, refused


def _initialize():
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "it", "version": "0"},
        },
    }


def test_mcp_opens_for_every_key(juju: jubilant.Juju):
    """FR-010. Spread's mcp-per-bank checks the tools each key is offered."""

    def mcp(path, key):
        return http(juju, UNIT, "POST", path, _initialize(), token=key, accept_sse=True)

    assert mcp("/mcp/alice-notes/", KEYS["alice"]).status == 200
    assert mcp("/mcp/", KEYS["alice"]).status == 200
    assert mcp("/mcp/alice-notes/", "guess").status == 401


def test_control_plane_still_uses_the_admin_view(juju: jubilant.Juju):
    response = http(juju, UNIT, "GET", "/", port=9999)
    assert response.status < 500, response.body


def test_turning_bank_access_off_leaves_only_the_admin_key(juju: jubilant.Juju):
    """FR-014."""
    juju.config(APP, reset=["bank-access"])
    wait_active(juju)
    env = api_environment(juju, UNIT)
    assert "HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION" not in env
    assert http(juju, UNIT, "GET", "/v1/default/banks", token=KEYS["alice"]).status == 401
    assert http(juju, UNIT, "GET", "/v1/default/banks", token=ADMIN).status == 200
