# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Member and application tokens (requirements/002-member-bank-access).

A token is a JSON Web Token from the configured OpenID Connect issuer. It is
checked against the keys the issuer publishes, and names either a member, by a
verified email, or an application, by the client ID of a ``client_credentials``
token. Runs in the Hindsight image, which has PyJWT and httpx.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import jwt

from bank_access.policy import APPLICATION, MEMBER

# Only asymmetric algorithms: a symmetric one would let anyone holding the
# issuer's published key sign tokens.
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")
KEYS_LIFETIME = 600.0  # seconds before the issuer's keys are fetched again
REFETCH_INTERVAL = 60.0  # at most one fetch a minute for an unknown key ID

USERINFO_ENTRIES = 10_000  # people's answers held at once, each until its token expires

# Fetches a URL's JSON, with the bearer token when one is given.
FetchJson = Callable[..., Awaitable[dict]]


class InvalidTokenError(Exception):
    """The token is not a valid token of the configured issuer and audience."""


class IssuerUnavailableError(Exception):
    """The issuer's keys cannot be fetched."""


@dataclass(frozen=True)
class Identity:
    """A member, by lowercase email, or an application, by client ID."""

    kind: str  # MEMBER or APPLICATION
    name: str

    @property
    def mark(self) -> str:
        """The request's tenant id."""
        return f"{self.kind}{self.name}"


def from_mark(mark: str | None) -> Identity | None:
    """The identity a tenant id marks, or None for any other tenant id."""
    for kind in (MEMBER, APPLICATION):
        if mark and mark.startswith(kind) and len(mark) > len(kind):
            return Identity(kind, mark[len(kind) :])
    return None


def looks_like_token(value: str | None) -> bool:
    """Whether a bearer value has the three dot-separated parts of a JSON Web Token."""
    return bool(value) and value.count(".") == 2 and all(value.split("."))


def identify(claims: dict) -> Identity:
    """The member or application a verified token's claims name (FR-001, FR-002, FR-017)."""
    if claims.get("email_verified") is False:
        raise InvalidTokenError("the token's email is not verified")
    email = claims.get("email")
    if isinstance(email, str) and email:
        return Identity(MEMBER, email.lower())
    client_id = claims.get("client_id")
    if isinstance(client_id, str) and client_id and client_id == claims.get("sub"):
        return Identity(APPLICATION, client_id)
    raise InvalidTokenError("the token names neither an email nor an application")


async def _fetch_json(url: str, token: str | None = None) -> dict:
    import httpx  # the image's; the proxy settings in the environment apply

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(url, headers=headers)
        response.raise_for_status()
        return response.json()


class Issuer:
    """The configured issuer: its published keys, fetched when needed and cached."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        fetch_json: FetchJson = _fetch_json,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.issuer = issuer
        self.audience = audience
        self._fetch_json = fetch_json
        self._clock = clock
        self._keys: dict[str | None, jwt.PyJWK] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None
        self._userinfo_endpoint: str | None = None
        self._userinfo: dict[str, tuple[float, dict]] = {}
        self._lock = asyncio.Lock()

    async def _refresh(self) -> None:
        discovery_url = self.issuer.rstrip("/") + "/.well-known/openid-configuration"
        try:
            discovery = await self._fetch_json(discovery_url)
            jwks = await self._fetch_json(discovery["jwks_uri"])
            keys = {}
            for data in jwks.get("keys", []):
                try:
                    key = jwt.PyJWK(data)
                except jwt.PyJWTError:
                    continue  # a key of a type or algorithm PyJWT does not support
                keys[data.get("kid")] = key
        except Exception as exc:
            raise IssuerUnavailableError(f"cannot fetch the keys of {self.issuer}: {exc}") from exc
        self._keys = keys
        self._userinfo_endpoint = discovery.get("userinfo_endpoint")

    async def _key(self, kid: str | None) -> jwt.PyJWK:
        async with self._lock:
            now = self._clock()
            due = (
                self._fetched_at is None
                or now - self._fetched_at >= KEYS_LIFETIME
                or kid not in self._keys
            )
            recent = self._attempted_at is not None and now - self._attempted_at < REFETCH_INTERVAL
            if due and recent and not self._keys:
                raise IssuerUnavailableError(f"the keys of {self.issuer} could not be fetched")
            if due and not recent:
                self._attempted_at = now
                try:
                    await self._refresh()
                    self._fetched_at = now
                except IssuerUnavailableError:
                    # Keep the keys already held. A token they cannot verify
                    # waits for the issuer.
                    if kid not in self._keys:
                        raise
        if kid in self._keys:
            return self._keys[kid]
        if kid is None and len(self._keys) == 1:
            return next(iter(self._keys.values()))
        raise InvalidTokenError("the token is signed with a key the issuer does not publish")

    async def verify(self, token: str) -> Identity:
        """The token's member or application.

        Raises InvalidTokenError, or IssuerUnavailableError when the keys cannot be fetched.
        """
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise InvalidTokenError("not a JSON Web Token") from exc
        algorithm = header.get("alg")
        if algorithm not in ALGORITHMS:
            raise InvalidTokenError(f"the token's algorithm {algorithm!r} is not accepted")
        key = await self._key(header.get("kid"))
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=[algorithm],
                audience=self.audience,
                issuer=self.issuer,
                options={"require": ["exp", "iss", "aud"]},
            )
        except jwt.PyJWTError as exc:
            raise InvalidTokenError(str(exc)) from exc
        is_application = claims.get("client_id") and claims.get("client_id") == claims.get("sub")
        if not claims.get("email") and not is_application:
            claims = {**claims, **await self._person(token, claims)}
        return identify(claims)

    async def _person(self, token: str, claims: dict) -> dict:
        """A person's email from the issuer's userinfo, for an access token without one.

        Identity providers often leave the email out of access tokens. The
        answer is held until the token expires, so each token is looked up once.
        """
        digest = hashlib.sha256(token.encode()).hexdigest()
        now = time.time()
        held = self._userinfo.get(digest)
        if held and held[0] > now:
            return held[1]
        if not self._userinfo_endpoint:
            return {}
        try:
            info = await self._fetch_json(self._userinfo_endpoint, token)
        except Exception as exc:
            raise IssuerUnavailableError(
                f"cannot fetch userinfo from {self.issuer}: {exc}"
            ) from exc
        if info.get("sub") != claims.get("sub"):
            raise InvalidTokenError("the issuer's userinfo names another person")
        person = {k: info[k] for k in ("email", "email_verified") if k in info}
        if len(self._userinfo) >= USERINFO_ENTRIES:
            self._userinfo = {k: v for k, v in self._userinfo.items() if v[0] > now}
        if len(self._userinfo) < USERINFO_ENTRIES:
            self._userinfo[digest] = (float(claims.get("exp", now)), person)
        return person
