# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Constants describing the Hindsight workload container layout.

The layout matches the upstream standalone image
(``ghcr.io/vectorize-io/hindsight``): the API virtualenv lives under
``/app/api/.venv``, the Control Plane Next.js standalone build under
``/app/control-plane``, and both run as the unprivileged ``hindsight`` user.
"""

CONTAINER = "hindsight"

# Workload identity (UID 1000 in the upstream image). pg0 refuses to run as root.
WORKLOAD_USER = "hindsight"
WORKLOAD_GROUP = "hindsight"
WORKLOAD_HOME = "/home/hindsight"

# API server
API_SERVICE = "hindsight-api"
API_DIR = "/app/api"
API_BIN = "/app/api/.venv/bin/hindsight-api"
API_PORT = 8888

# Control Plane web UI
CONTROL_PLANE_SERVICE = "hindsight-control-plane"
CONTROL_PLANE_DIR = "/app/control-plane"
CONTROL_PLANE_PORT = 9999

# Pebble checks
API_READY_CHECK = "hindsight-api-ready"
CONTROL_PLANE_CHECK = "hindsight-control-plane-up"

# Embedded PostgreSQL (pg0) data directory; backed by the `data` storage.
PG0_DATA_DIR = f"{WORKLOAD_HOME}/.pg0"

# Relations
DATABASE_RELATION = "database"
DATABASE_NAME = "hindsight"
INGRESS_RELATION = "ingress"
# Publishes the Control Plane (port 9999) on its own hostname, only with an access key.
CONTROL_PLANE_INGRESS_RELATION = "control-plane-ingress"

# Built-in API-key tenant extension, enabled when `tenant-api-key` is supplied.
API_KEY_TENANT_EXTENSION = "hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension"

SERVICE_PATH = "/app/api/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# The volume holding the embedded database; optional with an external one.
DATA_STORAGE = "data"

# Per-key bank access: a package the charm pushes into the workload, whose
# classes Hindsight loads as its tenant and operation-validator extensions
# (requirements/001-per-key-bank-access).
BANK_ACCESS_DIR = f"{WORKLOAD_HOME}/.hindsight-extensions"
BANK_ACCESS_FILES = (
    "bank_access/__init__.py",
    "bank_access/policy.py",
    "bank_access/extension.py",
    "bank_access/members.py",
    "bank_access/grants.py",
    "bank_access/grants_api.py",
)
BANK_ACCESS_TENANT = "bank_access.extension:BankAccessTenant"
BANK_ACCESS_VALIDATOR = "bank_access.extension:BankAccessValidator"
GRANTS_API = "bank_access.grants_api:GrantsApi"
