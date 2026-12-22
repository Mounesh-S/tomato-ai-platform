import hashlib
import secrets
from dataclasses import dataclass

API_KEY_PREFIX = "tmt_"
DISPLAY_PREFIX_LENGTH = 12


@dataclass(frozen=True, slots=True)
class NewApiKey:
    plain_key: str
    display_prefix: str
    key_hash: bytes


def key_from_authorization_header(authorization_header: str | None) -> str | None:
    scheme, _, plain_key = (authorization_header or "").partition(" ")
    if scheme.lower() != "bearer" or not plain_key.strip():
        return None
    return plain_key.strip()


def hash_api_key(plain_key: str) -> bytes:
    return hashlib.sha256(plain_key.encode()).digest()


def generate_api_key() -> NewApiKey:
    plain_key = API_KEY_PREFIX + secrets.token_urlsafe(32)
    return NewApiKey(
        plain_key=plain_key,
        display_prefix=plain_key[:DISPLAY_PREFIX_LENGTH],
        key_hash=hash_api_key(plain_key),
    )
