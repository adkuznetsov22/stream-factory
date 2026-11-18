import base64
import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

ROLES = ("owner", "moderator")
SESSION_DAYS = 14


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:
        return False


def load_secret(data_dir: Path, env_value: str | None = None) -> bytes:
    """Server secret for session signing and for encrypting stored keys. LC_SECRET_KEY wins, otherwise data/secret.key."""
    if env_value:
        return hashlib.sha256(env_value.encode()).digest()
    path = data_dir / "secret.key"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(48))
        path.chmod(0o600)
    return hashlib.sha256(path.read_text().strip().encode()).digest()


def make_token(secret: bytes, user_id: int, pw_hash: str) -> str:
    exp = int(time.time()) + SESSION_DAYS * 86400
    body = f"{user_id}.{exp}"
    sig = hmac.new(secret, f"{body}.{pw_hash[-12:]}".encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def parse_token(secret: bytes, token: str, lookup) -> dict | None:
    """lookup(user_id) -> user dict. A password change invalidates old sessions (signature includes the hash tail)."""
    try:
        uid, exp, sig = token.split(".")
        user = lookup(int(uid))
        if not user or not user["active"] or int(exp) < time.time():
            return None
        good = hmac.new(secret, f"{uid}.{exp}.{user['pw_hash'][-12:]}".encode(), hashlib.sha256).hexdigest()
        return user if hmac.compare_digest(sig, good) else None
    except Exception:
        return None
