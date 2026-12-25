# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Member bank access (requirements/002) on a live unit, with a test issuer beside it.

The issuer in ``member_issuer.py`` runs as a Pebble service in the workload
container and serves https on localhost, with a certificate the API trusts
through ``SSL_CERT_FILE``. The grants API is driven as the agent provisioner
drives it, and members and an application then reach exactly their banks.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import jubilant
import pytest

from conftest import APP
from helpers import http, wait_active, workload

UNIT = f"{APP}/0"
ADMIN = "it-admin-key"
GRANTS = "it-grants-key"
ALICE = "it-key-alice"
ISSUER_DIR = "/tmp/it-issuer"
PYTHON = "/app/api/.venv/bin/python3"
G = "/ext/admin/banks"
LAYER = f"""
services:
  it-issuer:
    override: replace
    command: {PYTHON} {ISSUER_DIR}/member_issuer.py serve
    startup: enabled
"""


def _put_file(juju: jubilant.Juju, path: str, content: str) -> None:
    data = base64.b64encode(content.encode()).decode()
    code = (
        "import base64,os;"
        f"os.makedirs(os.path.dirname('{path}'),exist_ok=True);"
        f"open('{path}','wb').write(base64.b64decode('{data}'))"
    )
    workload(juju, UNIT, f'{PYTHON} -c "{code}"')


def _token(juju: jubilant.Juju, **claims) -> str:
    pairs = " ".join(f"{k}={v}" for k, v in claims.items())
    return workload(juju, UNIT, f"{PYTHON} {ISSUER_DIR}/member_issuer.py mint {pairs}").strip()


@pytest.fixture(scope="module", autouse=True)
def deployed(juju: jubilant.Juju, charm, resources):
    env = juju.add_secret("hindsight-env", {"tenant-api-key": ADMIN})
    keys = juju.add_secret("hindsight-access-keys", {"alice": ALICE})
    grants = juju.add_secret("hindsight-grants-key", {"key": GRANTS})
    juju.deploy(charm, APP, resources=resources, storage={"data": "1G"})
    for secret in (env, keys, grants):
        juju.grant_secret(secret, APP)
    juju.config(
        APP,
        {
            "env-secret": env,
            "access-keys": keys,
            "grants-key": grants,
            "bank-access": "alice: {banks: [alice-*]}",
        },
    )
    wait_active(juju)
    # The issuer writes the certificate the API is then told to trust. Hindsight
    # does not start while SSL_CERT_FILE names a file that does not exist.
    source = (Path(__file__).parent / "member_issuer.py").read_text()
    _put_file(juju, f"{ISSUER_DIR}/member_issuer.py", source)
    _put_file(juju, f"{ISSUER_DIR}/layer.yaml", LAYER)
    workload(juju, UNIT, f"/charm/bin/pebble add it-issuer {ISSUER_DIR}/layer.yaml")
    workload(juju, UNIT, "/charm/bin/pebble start it-issuer")
    juju.wait(lambda _: "ca.pem" in workload(juju, UNIT, f"ls {ISSUER_DIR}"), timeout=120)
    juju.config(
        APP,
        {
            "member-issuer": "https://localhost:8443",
            "member-audience": "hindsight",
            "extra-env": f"SSL_CERT_FILE={ISSUER_DIR}/ca.pem",
        },
    )
    wait_active(juju)
    for bank in ("alice-notes", "other-team"):
        assert http(juju, UNIT, "PUT", f"/v1/default/banks/{bank}", {}, token=ADMIN).status == 200


def _banks(juju, token):
    response = http(juju, UNIT, "GET", "/v1/default/banks", token=token)
    assert response.status == 200, response.body
    return sorted(b["bank_id"] for b in response.json()["banks"])


def test_the_grants_api_works_as_the_provisioner_calls_it(juju: jubilant.Juju):
    """FR-007, FR-008, FR-009."""
    for _ in range(2):
        assert http(juju, UNIT, "PUT", f"{G}/res-team-carol", token=GRANTS).status == 200
        for grantee in ("Carol@Example.com", "medic-app"):
            path = f"{G}/res-team-carol/grants/{grantee}"
            assert http(juju, UNIT, "PUT", path, token=GRANTS).status == 200
    listed = http(juju, UNIT, "GET", f"{G}/res-team-carol/grants", token=GRANTS)
    assert listed.json() == {"grants": ["carol@example.com", "medic-app"]}
    assert http(juju, UNIT, "GET", f"{G}/missing/grants", token=GRANTS).status == 404
    assert http(juju, UNIT, "GET", f"{G}/res-team-carol/grants", token=ALICE).status == 401
    recall = "/v1/default/banks/res-team-carol/memories/recall"
    assert http(juju, UNIT, "POST", recall, {"query": "x"}, token=GRANTS).status == 403


def test_a_member_reaches_only_the_banks_granted_to_them(juju: jubilant.Juju):
    """FR-001, FR-003, FR-004, FR-005."""
    carol = _token(juju, email="Carol@Example.com", email_verified="true", sub="u-carol")
    assert _banks(juju, carol) == ["res-team-carol"]
    retain = "/v1/default/banks/res-team-carol/memories"
    body = {"items": [{"content": "Carol's team ships on Fridays."}], "async": False}
    assert http(juju, UNIT, "POST", retain, body, token=carol).status == 200
    for path in ("res-team-carol", "other-team"):
        status = http(
            juju,
            UNIT,
            "POST",
            f"/v1/default/banks/{path}/memories/recall",
            {"query": "ship"},
            token=carol,
        ).status
        assert status == (200 if path == "res-team-carol" else 403)
    assert (
        http(juju, UNIT, "DELETE", "/v1/default/banks/res-team-carol", token=carol).status == 403
    )


def test_an_application_reaches_its_granted_bank(juju: jubilant.Juju):
    """FR-017."""
    medic = _token(juju, sub="medic-app", client_id="medic-app")
    assert _banks(juju, medic) == ["res-team-carol"]
    recall = "/v1/default/banks/alice-notes/memories/recall"
    assert http(juju, UNIT, "POST", recall, {"query": "x"}, token=medic).status == 403


@pytest.mark.parametrize(
    "claims",
    [
        {"email": "eve@example.com", "email_verified": "false"},
        {"email": "carol@example.com", "aud": "elsewhere"},
        {"email": "carol@example.com", "ttl": "-60"},
        {"sub": "x", "client_id": "medic-app"},
    ],
)
def test_a_token_that_names_nobody_is_refused(juju: jubilant.Juju, claims):
    """FR-002."""
    token = _token(juju, **claims)
    assert http(juju, UNIT, "GET", "/v1/default/banks", token=token).status == 401


def test_a_withdrawal_applies_to_the_next_request(juju: jubilant.Juju):
    """FR-010."""
    path = f"{G}/res-team-carol/grants/carol@example.com"
    assert http(juju, UNIT, "DELETE", path, token=GRANTS).status == 200
    carol = _token(juju, email="carol@example.com", sub="u-carol")
    assert _banks(juju, carol) == []


def test_turning_member_access_off_keeps_the_grants(juju: jubilant.Juju):
    """FR-014."""
    medic = _token(juju, sub="medic-app", client_id="medic-app")
    juju.config(APP, reset=["member-issuer"])
    wait_active(juju)
    assert http(juju, UNIT, "GET", "/v1/default/banks", token=medic).status == 401
    assert http(juju, UNIT, "GET", f"{G}/res-team-carol/grants", token=GRANTS).status == 404
    juju.config(APP, {"member-issuer": "https://localhost:8443"})
    wait_active(juju)
    listed = http(juju, UNIT, "GET", f"{G}/res-team-carol/grants", token=GRANTS)
    assert json.loads(listed.body) == {"grants": ["medic-app"]}
