"""Shared configuration and helpers for spike (b). Throw-away code."""

from __future__ import annotations

import base64
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(os.environ.get("SPIKE_B_OUT", ROOT / "out"))
KEYS = ROOT / "keys"

KC = "http://127.0.0.1:56280"
REALM = "flow-spike"
ISSUER = f"{KC}/realms/{REALM}"
TOKEN_URL = f"{ISSUER}/protocol/openid-connect/token"
CERTS_URL = f"{ISSUER}/protocol/openid-connect/certs"

CONTROL_URL = "http://127.0.0.1:56210"
TARGETS = {"target-a": "http://127.0.0.1:56221", "target-b": "http://127.0.0.1:56222"}

TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"

# Pool credentials of the worker protocol. mTLS is out of scope for the spike
# (part 5.3 a); a per-pool bearer secret stands in for the pool certificate.
POOL_SECRETS_FILE = KEYS / "pools.json"


def env() -> dict[str, str]:
    values = {}
    for line in (ROOT / ".env").read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            values[k] = v
    return values


def private_key(client_id: str) -> rsa.RSAPrivateKey:
    """RSA key of a private_key_jwt client; created on first use."""
    KEYS.mkdir(exist_ok=True)
    path = KEYS / f"{client_id}.pem"
    if not path.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        path.chmod(0o600)
    loaded = serialization.load_pem_private_key(path.read_bytes(), password=None)
    assert isinstance(loaded, rsa.RSAPrivateKey)
    return loaded


def jwks(client_id: str) -> dict[str, Any]:
    pub = private_key(client_id).public_key()
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(pub))
    jwk.update({"kid": client_id, "use": "sig", "alg": "RS256"})
    return {"keys": [jwk]}


def client_assertion(client_id: str) -> str:
    now = int(time.time())
    claims = {
        "iss": client_id,
        "sub": client_id,
        "aud": ISSUER,
        "jti": str(uuid.uuid4()),
        "iat": now,
        "exp": now + 60,
    }
    return jwt.encode(claims, private_key(client_id), algorithm="RS256", headers={"kid": client_id})


def client_auth(client_id: str) -> dict[str, str]:
    return {
        "client_id": client_id,
        "client_assertion_type": ASSERTION_TYPE,
        "client_assertion": client_assertion(client_id),
    }


def claims(token: str) -> dict[str, Any]:
    """Decode without verification (for measurement only; targets verify)."""
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    result: dict[str, Any] = json.loads(base64.urlsafe_b64decode(payload))
    return result


def audiences(c: dict[str, Any]) -> list[str]:
    aud = c.get("aud", [])
    return aud if isinstance(aud, list) else [aud]


def pool_secrets() -> dict[str, str]:
    return dict(json.loads(POOL_SECRETS_FILE.read_text()))
