import base64
import hashlib
import hmac
import json
import os
import time

from fastapi import Depends, Header

from . import config
from .errors import Forbidden, Unauthorized
from .store import store


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt_hex, digest_hex = stored.split("$")
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt_hex), 200_000)
    return hmac.compare_digest(digest.hex(), digest_hex)


def _sign(body: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), body.encode(), hashlib.sha256).hexdigest()


def make_token(user: dict) -> str:
    payload = {"uid": user["id"], "exp": time.time() + config.TOKEN_TTL_SECONDS}
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    return f"{body}.{_sign(body)}"


def user_from_token(token: str | None) -> dict:
    try:
        body, sig = (token or "").removeprefix("Bearer ").split(".")
        if not hmac.compare_digest(sig, _sign(body)):
            raise ValueError("bad signature")
        payload = json.loads(base64.urlsafe_b64decode(body))
        if payload["exp"] < time.time():
            raise ValueError("expired")
    except Exception:
        raise Unauthorized()
    user = store.get("users", payload["uid"])
    if not user:
        raise Unauthorized("This account no longer exists.")
    return user


def current_user(authorization: str | None = Header(default=None)) -> dict:
    return user_from_token(authorization)


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "admin":
        raise Forbidden()
    return user


def require_employee(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "employee":
        raise Forbidden()
    return user


def public_user(user: dict) -> dict:
    return {"id": user["id"], "org_id": config.ORG_ID, "email": user["email"], "name": user["name"], "role": user["role"]}
