# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Who may use which bank: the per-key access policy (requirements/001-per-key-bank-access).

Pure functions and no I/O, shared by the charm, which validates the
configuration, and by the Hindsight extension in ``extension.py``, which
enforces it. The extension runs inside the Hindsight image (Python 3.11), so
this module uses no newer syntax and nothing outside the standard library.
"""

from __future__ import annotations

import fnmatch
import hmac
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# The tenant id the extension gives requests made with the admin key. No client
# may take this name.
ADMIN = "admin"

# The tenant id of a request made with the grants key (requirements/002), which
# reaches only the grants API. It holds a ``:``, which no client name may.
GRANTS = ":grants"

# The tenant id prefixes of a member, by email, and of an application, by client ID.
MEMBER = "member:"
APPLICATION = "app:"

_CLIENT_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class PolicyError(ValueError):
    """The configured access policy is invalid."""


def _matches(bank: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(bank, pattern) for pattern in patterns)


@dataclass(frozen=True)
class Client:
    """A client application's API key and the banks it may use."""

    name: str
    key: str
    banks: tuple[str, ...] = ()  # read and write
    read_banks: tuple[str, ...] = ()  # read only

    def can_write(self, bank: str) -> bool:
        return _matches(bank, self.banks)

    def can_read(self, bank: str) -> bool:
        return self.can_write(bank) or _matches(bank, self.read_banks)


@dataclass
class Policy:
    """The admin key and every client key."""

    admin_key: str
    clients: tuple[Client, ...] = field(default_factory=tuple)
    grants_key: str = ""

    def identify(self, token: str | None) -> Client | str | None:
        """Return :data:`ADMIN`, :data:`GRANTS`, the matching :class:`Client`, or None.

        Every key is compared in constant time, so timing does not reveal
        which key a guess is close to.
        """
        if not token:
            return None
        found: Client | str | None = None
        if hmac.compare_digest(token.encode(), self.admin_key.encode()):
            found = ADMIN
        if self.grants_key and hmac.compare_digest(token.encode(), self.grants_key.encode()):
            found = found or GRANTS
        for client in self.clients:
            if hmac.compare_digest(token.encode(), client.key.encode()) and found is None:
                found = client
        return found

    def client(self, name: str | None) -> Client | None:
        return next((c for c in self.clients if c.name == name), None)


def load_policy(
    admin_key: str, keys: Mapping[str, str], access: str, grants_key: str = ""
) -> Policy:
    """Build a policy from the admin key, the client keys and the bank-access mapping.

    ``keys`` maps client names to API keys (the ``access-keys`` secret).
    ``access`` maps client names to ``{"banks": [...], "read-banks": [...]}``,
    as JSON; the charm converts the operator's YAML before passing it.
    ``grants_key`` is the key of the grants API, when member access is on.
    """
    if not admin_key:
        raise PolicyError("an admin key (tenant-api-key) is required")
    try:
        mapping = json.loads(access) if access.strip() else {}
    except ValueError as exc:
        raise PolicyError(f"bank-access is not valid: {exc}") from exc
    if not isinstance(mapping, dict):
        raise PolicyError("bank-access must map client names to their banks")
    clients = []
    seen_keys = {admin_key}
    if grants_key:
        if grants_key == admin_key:
            raise PolicyError("the grants key is the admin key")
        seen_keys.add(grants_key)
    for name, rules in mapping.items():
        if not isinstance(name, str) or not _CLIENT_NAME.match(name) or name == ADMIN:
            raise PolicyError(f"invalid client name {name!r}")
        if not isinstance(rules, dict) or set(rules) - {"banks", "read-banks"}:
            raise PolicyError(f"{name}: only 'banks' and 'read-banks' are allowed")
        banks = rules.get("banks", [])
        read_banks = rules.get("read-banks", [])
        for patterns in (banks, read_banks):
            if not isinstance(patterns, list) or not all(
                isinstance(p, str) and p for p in patterns
            ):
                raise PolicyError(f"{name}: banks must be a list of names or patterns")
        key = keys.get(name)
        if not key:
            raise PolicyError(f"{name}: no key for this client in access-keys")
        if key in seen_keys:
            raise PolicyError(
                f"{name}: its key is the admin key, the grants key or another client's"
            )
        seen_keys.add(key)
        clients.append(Client(name, key, tuple(banks), tuple(read_banks)))
    return Policy(admin_key=admin_key, clients=tuple(clients), grants_key=grants_key)


def check_member_access(issuer: str, audience: str) -> None:
    """Raise :class:`PolicyError` unless the issuer and audience can verify tokens."""
    if not issuer.startswith("https://") or len(issuer) <= len("https://"):
        raise PolicyError("member-issuer must be an https URL")
    if not audience:
        raise PolicyError("member-audience is required with member-issuer")
