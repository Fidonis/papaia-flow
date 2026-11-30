"""Target resource server: accepts only valid tokens whose audience is its own name.

Run: python -m spike_b.target target-a 56221
Every request is logged with status and reason; tokens are never logged.
"""

from __future__ import annotations

import logging
import sys

import jwt
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from spike_b.common import CERTS_URL, ISSUER, OUT

NAME = sys.argv[1] if len(sys.argv) > 1 else "target-a"
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 56221

OUT.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    filename=OUT / f"{NAME}.log", level=logging.INFO, format="%(asctime)s %(message)s"
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(NAME)
jwks = jwt.PyJWKClient(CERTS_URL, cache_keys=True)


async def resource(request: Request) -> JSONResponse:
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        log.info("401 no_token")
        return JSONResponse({"error": "no_token"}, 401)
    token = header[7:]
    try:
        key = jwks.get_signing_key_from_jwt(token)
        c = jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=NAME,
            issuer=ISSUER,
            options={"require": ["exp", "aud", "iss"]},
        )
    except jwt.ExpiredSignatureError:
        log.info("401 expired")
        return JSONResponse({"error": "expired"}, 401)
    except jwt.InvalidAudienceError:
        log.info("401 wrong_audience")
        return JSONResponse({"error": "wrong_audience"}, 401)
    except jwt.PyJWTError as exc:
        log.info("401 invalid %s", type(exc).__name__)
        return JSONResponse({"error": "invalid"}, 401)
    log.info("200 azp=%s", c.get("azp"))
    return JSONResponse({"ok": True, "sub": c.get("sub")})


app = Starlette(routes=[Route("/resource", resource)])

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
