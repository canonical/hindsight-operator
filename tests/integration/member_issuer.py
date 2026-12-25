# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""A test OpenID Connect issuer, run in the workload container by test_member_access.py.

``serve`` writes a self-signed certificate and a signing key to its directory,
then serves discovery and the signing key's JWKS on https://localhost:8443.
``mint KEY=VALUE...`` prints a token signed with that key, with the given claims.
It runs on the image's Python, which has PyJWT and cryptography.
"""

import datetime
import json
import ssl
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ISSUER = "https://localhost:8443"
AUDIENCE = "hindsight"
HERE = Path(__file__).parent


def _pem(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def serve() -> None:
    signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    tls = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(tls.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(tls, hashes.SHA256())
    )
    (HERE / "ca.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (HERE / "tls.key").write_bytes(_pem(tls))
    (HERE / "signing.key").write_bytes(_pem(signing))
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing.public_key()))
    keys = {"keys": [{**jwk, "kid": "it-1", "alg": "RS256", "use": "sig"}]}
    documents = {
        "/.well-known/openid-configuration": {"issuer": ISSUER, "jwks_uri": f"{ISSUER}/keys"},
        "/keys": keys,
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = documents.get(self.path)
            data = json.dumps(body or {}).encode()
            self.send_response(200 if body else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 8443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(HERE / "ca.pem", HERE / "tls.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


def mint(pairs: list[str]) -> str:
    claims = {"iss": ISSUER, "aud": AUDIENCE, "exp": int(time.time()) + 600}
    for pair in pairs:
        key, _, value = pair.partition("=")
        claims[key] = {"true": True, "false": False}.get(value, value)
    claims["exp"] = int(time.time()) + int(claims.pop("ttl", 600))
    key = serialization.load_pem_private_key((HERE / "signing.key").read_bytes(), None)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "it-1"})


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve()
    else:
        print(mint(sys.argv[2:]))
