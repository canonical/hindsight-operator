# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Member bank access (requirements/002): tokens, grants and the grants API.

Tokens are signed here with a fake issuer's key. The extensions run against
the same stand-in for Hindsight's extension classes as test_bank_access.py.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import types

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from test_bank_access import ADMIN_KEY, KEYS, _context, _stand_in_hindsight

from bank_access import members
from bank_access.grants import InvalidGranteeError, grantee
from bank_access.policy import GRANTS, PolicyError, check_member_access, load_policy

ISSUER = "https://login.example.com"
AUDIENCE = "hindsight"
GRANTS_KEY = "k-grants"


def _run(coroutine):
    return asyncio.run(coroutine)


class FakeIssuer:
    """An OpenID Connect issuer whose keys can be rotated and taken down."""

    def __init__(self):
        self.keys = {}
        self.fetches = 0
        self.down = False
        self.people = {}  # sub: userinfo
        self.userinfo_calls = 0
        self.rotate("key-1")

    def rotate(self, kid):
        self.keys[kid] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = kid

    async def fetch_json(self, url, token=None):
        if self.down:
            raise OSError("connection refused")
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return {"jwks_uri": f"{ISSUER}/keys", "userinfo_endpoint": f"{ISSUER}/userinfo"}
        if url == f"{ISSUER}/userinfo":
            self.userinfo_calls += 1
            sub = jwt.decode(token, options={"verify_signature": False})["sub"]
            return {"sub": sub, **self.people.get(sub, {})}
        self.fetches += 1
        keys = []
        for kid, key in self.keys.items():
            data = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
            keys.append({**data, "kid": kid, "alg": "RS256", "use": "sig"})
        return {"keys": keys}

    def token(self, kid=None, **claims):
        body = {"iss": ISSUER, "aud": AUDIENCE, "exp": int(time.time()) + 300, **claims}
        kid = kid or self.kid
        return jwt.encode(body, self.keys[kid], algorithm="RS256", headers={"kid": kid})


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def idp():
    return FakeIssuer()


def _issuer(idp, clock=None):
    return members.Issuer(ISSUER, AUDIENCE, idp.fetch_json, clock or Clock())


# --- Tokens -------------------------------------------------------------------


def test_a_member_is_named_by_their_verified_email(idp):
    """FR-001: the email is compared without regard to case."""
    identity = _run(_issuer(idp).verify(idp.token(email="Alice@Example.com", sub="u1")))
    assert identity == members.Identity(members.MEMBER, "alice@example.com")
    assert identity.mark == "member:alice@example.com"


def test_an_application_is_named_by_its_client_id(idp):
    """FR-017."""
    token = idp.token(sub="medic-Client", client_id="medic-Client")
    assert _run(_issuer(idp).verify(token)).mark == "app:medic-Client"


@pytest.mark.parametrize(
    "claims",
    [
        {"email": "a@example.com", "email_verified": False},
        {"sub": "u1"},
        {"sub": "u1", "client_id": "other"},
        {"email": "a@example.com", "aud": "another-service"},
        {"email": "a@example.com", "iss": "https://elsewhere.example.com"},
        {"email": "a@example.com", "exp": int(time.time()) - 60},
    ],
)
def test_a_token_that_names_nobody_here_is_refused(idp, claims):
    """FR-001, FR-002."""
    with pytest.raises(members.InvalidTokenError):
        _run(_issuer(idp).verify(idp.token(**claims)))


def test_a_symmetric_or_unsigned_token_is_refused(idp):
    issuer = _issuer(idp)
    for token in (
        jwt.encode(
            {"iss": ISSUER, "aud": AUDIENCE, "email": "a@x.io"},
            "a-shared-secret-of-thirty-two-bytes",
            "HS256",
        ),
        jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "email": "a@x.io"}, None, "none"),
        "not.a.token",
    ):
        with pytest.raises(members.InvalidTokenError):
            _run(issuer.verify(token))


def test_a_new_signing_key_is_fetched_at_most_once_a_minute(idp):
    """Edge case: a key the issuer added later is accepted once it is fetched."""
    clock = Clock()
    issuer = _issuer(idp, clock)
    _run(issuer.verify(idp.token(email="a@example.com")))
    idp.rotate("key-2")
    clock.now += 10
    with pytest.raises(members.InvalidTokenError):
        _run(issuer.verify(idp.token(email="a@example.com")))
    assert idp.fetches == 1
    clock.now += 60
    assert _run(issuer.verify(idp.token(email="a@example.com"))).name == "a@example.com"
    assert idp.fetches == 2


def test_an_unreachable_issuer_is_unavailable_not_a_bad_token(idp):
    """FR-015: and keys already held keep verifying their tokens."""
    clock = Clock()
    down = FakeIssuer()
    down.down = True
    with pytest.raises(members.IssuerUnavailableError):
        _run(_issuer(down, clock).verify(down.token(email="a@example.com")))

    issuer = _issuer(idp, clock)
    _run(issuer.verify(idp.token(email="a@example.com")))
    idp.down = True
    clock.now += members.KEYS_LIFETIME + 1
    assert _run(issuer.verify(idp.token(email="a@example.com"))).name == "a@example.com"


def test_a_person_without_an_email_in_their_token_is_looked_up_once(idp):
    """FR-001: the issuer's userinfo names the person when the access token does not."""
    idp.people["u-dana"] = {"email": "Dana@Example.com", "email_verified": True}
    issuer = _issuer(idp)
    token = idp.token(sub="u-dana", client_id="claude-code")
    for _ in range(2):
        assert _run(issuer.verify(token)).mark == "member:dana@example.com"
    assert idp.userinfo_calls == 1


def test_userinfo_without_a_verified_email_is_refused(idp):
    """FR-002."""
    idp.people["u-eve"] = {"email": "eve@example.com", "email_verified": False}
    issuer = _issuer(idp)
    for sub in ("u-eve", "u-nobody"):
        with pytest.raises(members.InvalidTokenError):
            _run(issuer.verify(idp.token(sub=sub, client_id="claude-code")))


# --- Grantees and configuration -------------------------------------------------


def test_grantees_are_one_email_or_a_client_id():
    """Edge cases: emails in lowercase, client IDs as given, anything else 400."""
    assert grantee("Alice@Example.com") == "alice@example.com"
    assert grantee("Medic-Client_1") == "Medic-Client_1"
    for bad in ("a@b@c", "a@b,c@d", "two words", "", "x/y"):
        with pytest.raises(InvalidGranteeError):
            grantee(bad)


def test_member_access_needs_an_https_issuer_and_an_audience():
    """FR-013."""
    check_member_access(ISSUER, AUDIENCE)
    with pytest.raises(PolicyError, match="https"):
        check_member_access("http://login.example.com", AUDIENCE)
    with pytest.raises(PolicyError, match="member-audience"):
        check_member_access(ISSUER, "")


def test_the_grants_key_is_its_own_key():
    """FR-009, FR-013."""
    policy = load_policy(ADMIN_KEY, KEYS, json.dumps({"alice": {}}), GRANTS_KEY)
    assert policy.identify(GRANTS_KEY) == GRANTS
    with pytest.raises(PolicyError, match="grants key is the admin key"):
        load_policy(ADMIN_KEY, KEYS, "{}", ADMIN_KEY)
    with pytest.raises(PolicyError, match="the grants key"):
        load_policy(ADMIN_KEY, {"alice": GRANTS_KEY}, json.dumps({"alice": {}}), GRANTS_KEY)


# --- The extensions ---------------------------------------------------------------

CONFIG = {
    "api_key": ADMIN_KEY,
    "client_keys": json.dumps(KEYS),
    "bank_access": json.dumps({"alice": {"banks": ["alice-*"]}}),
    "grants_key": GRANTS_KEY,
    "member_issuer": ISSUER,
    "member_audience": AUDIENCE,
}


class FakeGrants:
    def __init__(self, grants):
        self.grants = {(bank, who) for bank, who in grants}

    async def banks_of(self, name):
        return frozenset(bank for bank, who in self.grants if who == name)

    async def holders(self, bank_id):
        return sorted(who for bank, who in self.grants if bank == bank_id)

    async def grant(self, bank_id, name):
        self.grants.add((bank_id, name))

    async def withdraw(self, bank_id, name):
        if (bank_id, name) not in self.grants:
            return False
        self.grants.discard((bank_id, name))
        return True


@pytest.fixture
def ext(monkeypatch):
    return _stand_in_hindsight(monkeypatch)


def test_the_tenant_marks_members_applications_and_the_grants_key(ext, idp):
    """FR-001, FR-017, and the edge case that keys come before tokens."""
    extension, authentication_error = ext
    tenant = extension.BankAccessTenant(CONFIG)
    tenant.issuer = _issuer(idp)
    for token, mark in (
        (idp.token(email="Bob@Example.com"), "member:bob@example.com"),
        (idp.token(sub="medic", client_id="medic"), "app:medic"),
        (GRANTS_KEY, GRANTS),
        ("k-alice", "alice"),
    ):
        context = _context(api_key=token)
        _run(tenant.authenticate(context))
        assert context.tenant_id == mark
    with pytest.raises(authentication_error):
        _run(tenant.authenticate(_context(api_key=idp.token(sub="nobody"))))


def test_tokens_are_refused_while_member_access_is_off(ext, idp):
    """FR-014."""
    extension, authentication_error = ext
    config = {k: v for k, v in CONFIG.items() if not k.startswith("member_")}
    with pytest.raises(authentication_error):
        _run(extension.BankAccessTenant(config).authenticate(_context(api_key=idp.token())))


def test_an_unreachable_issuer_answers_service_unavailable(ext, idp):
    """FR-015."""
    from fastapi import HTTPException

    extension, _ = ext
    tenant = extension.BankAccessTenant(CONFIG)
    idp.down = True
    tenant.issuer = _issuer(idp)
    with pytest.raises(HTTPException) as raised:
        _run(tenant.authenticate(_context(api_key=idp.token(email="a@example.com"))))
    assert raised.value.status_code == 503
    context = _context(api_key=ADMIN_KEY)
    _run(tenant.authenticate(context))
    assert context.tenant_id == "admin"


def _validator(extension, config=CONFIG):
    grants = FakeGrants({("team-notes", "bob@example.com"), ("team-notes", "medic")})
    return extension.BankAccessValidator(config, grants=grants)


def _hook(validator, hook, tenant, bank, operation=None):
    ctx = types.SimpleNamespace(
        request_context=_context(tenant), bank_id=bank, operation=operation
    )
    return _run(getattr(validator, hook)(ctx))


@pytest.mark.parametrize("tenant", ["member:bob@example.com", "app:medic"])
def test_a_grantee_uses_exactly_its_granted_banks(ext, tenant):
    """FR-003, FR-004."""
    extension, _ = ext
    validator = _validator(extension)
    for hook in ("validate_recall", "validate_retain", "validate_bank_write"):
        assert _hook(validator, hook, tenant, "team-notes").allowed
        assert not _hook(validator, hook, tenant, "other-notes").allowed
    assert _hook(validator, "validate_create_bank", tenant, "team-notes").allowed
    assert not _hook(validator, "validate_create_bank", tenant, "new-bank").allowed
    delete = types.SimpleNamespace(value="delete_bank")
    refused = _hook(validator, "validate_bank_write", tenant, "team-notes", delete)
    assert (refused.allowed, refused.status_code) == (False, 403)


def test_grants_apply_only_while_member_access_is_on(ext):
    """FR-014: a request marked as a member is refused once member access is off."""
    extension, _ = ext
    config = {k: v for k, v in CONFIG.items() if not k.startswith("member_")}
    validator = _validator(extension, config)
    assert not _hook(validator, "validate_recall", "member:bob@example.com", "team-notes").allowed


def test_the_grants_key_reaches_no_bank(ext):
    """FR-009."""
    extension, _ = ext
    validator = _validator(extension)
    assert not _hook(validator, "validate_recall", GRANTS, "team-notes").allowed
    assert not _hook(validator, "validate_create_bank", GRANTS, "x").allowed


def test_a_grantee_lists_and_is_offered_tools_only_on_granted_banks(ext):
    """FR-005, FR-006."""
    extension, _ = ext
    validator = _validator(extension)
    member = _context("member:bob@example.com")
    banks = [{"bank_id": b} for b in ("team-notes", "other-notes")]
    listed = _run(
        validator.filter_bank_list(types.SimpleNamespace(banks=banks, request_context=member))
    )
    assert [b["bank_id"] for b in listed.banks] == ["team-notes"]
    assert _run(validator.bank_list_scope(member)) is None
    tools = frozenset({"recall", "retain"})
    assert _run(validator.filter_mcp_tools("team-notes", member, tools)) == tools
    assert _run(validator.filter_mcp_tools("other-notes", member, tools)) == frozenset()


# --- The grants API ---------------------------------------------------------------


def _stand_in_http(monkeypatch):
    class HttpExtension:
        def __init__(self, config):
            self.config = config

    class RequestContext:
        def __init__(self, api_key=None):
            self.api_key = api_key

    monkeypatch.setitem(
        sys.modules,
        "hindsight_api.extensions.http",
        types.SimpleNamespace(HttpExtension=HttpExtension),
    )
    monkeypatch.setitem(
        sys.modules, "hindsight_api.models", types.SimpleNamespace(RequestContext=RequestContext)
    )
    monkeypatch.delitem(sys.modules, "bank_access.grants_api", raising=False)
    import bank_access.grants_api as grants_api

    return grants_api


class FakeMemory:
    def __init__(self, banks):
        self.banks = set(banks)
        self.keys_used = []

    async def get_bank_profile(self, bank_id, *, request_context):
        self.keys_used.append(request_context.api_key)
        return {"bank_id": bank_id} if bank_id in self.banks else None

    async def ensure_bank_profile(self, bank_id, *, request_context):
        self.keys_used.append(request_context.api_key)
        self.banks.add(bank_id)
        return {"bank_id": bank_id}


@pytest.fixture
def api(ext, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    grants_api = _stand_in_http(monkeypatch)
    memory = FakeMemory({"team-notes"})
    grants = FakeGrants({("team-notes", "bob@example.com")})
    app = FastAPI()
    extension = grants_api.GrantsApi({"api_key": ADMIN_KEY, "grants_key": GRANTS_KEY})
    app.include_router(extension.get_router(memory, grants), prefix="/ext")
    client = TestClient(app, headers={"Authorization": f"Bearer {GRANTS_KEY}"})
    return client, memory, grants


def test_the_grants_api_creates_banks_and_grants_them(api):
    """FR-007, FR-008, through the engine as the admin."""
    client, memory, grants = api
    for _ in range(2):
        assert client.put("/ext/admin/banks/res-team-carol").status_code == 200
        response = client.put("/ext/admin/banks/res-team-carol/grants/Carol@Example.com")
        assert response.status_code == 200
        assert client.put("/ext/admin/banks/res-team-carol/grants/medic-app").status_code == 200
    assert "res-team-carol" in memory.banks
    assert set(memory.keys_used) == {ADMIN_KEY}
    assert client.get("/ext/admin/banks/res-team-carol/grants").json() == {
        "grants": ["carol@example.com", "medic-app"]
    }


def test_the_grants_api_answers_404_and_400(api):
    """FR-007 and the edge case of a grantee that is not one address."""
    client, _, _ = api
    assert client.get("/ext/admin/banks/missing/grants").status_code == 404
    assert client.put("/ext/admin/banks/missing/grants/a@example.com").status_code == 404
    assert (
        client.delete("/ext/admin/banks/team-notes/grants/nobody@example.com").status_code == 404
    )
    assert client.delete("/ext/admin/banks/team-notes/grants/bob@example.com").status_code == 200
    assert client.put("/ext/admin/banks/team-notes/grants/a@b,c@d").status_code == 400


def test_the_grants_api_needs_the_grants_or_admin_key(api):
    """FR-007."""
    client, _, _ = api
    path = "/ext/admin/banks/team-notes/grants"
    for key, status in (("k-alice", 401), ("nonsense", 401), (ADMIN_KEY, 200)):
        assert client.get(path, headers={"Authorization": f"Bearer {key}"}).status_code == status
    assert client.get(path, headers={"Authorization": ""}).status_code == 401
