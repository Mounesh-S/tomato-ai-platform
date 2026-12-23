import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass

import asyncpg

INSERT_API_KEY = "INSERT INTO api_keys (team_id, key_hash, prefix, rpm) VALUES ($1, $2, $3, $4) RETURNING id"
API_KEY_PREFIX = "tmt_"
DISPLAY_PREFIX_LENGTH = 12
# What generate_api_key makes: the prefix and 32 random bytes in URL-safe base64.
API_KEY_SHAPE = re.compile(rf"{API_KEY_PREFIX}[A-Za-z0-9_-]{{43}}")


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


def looks_like_api_key(plain_key: str) -> bool:
    return API_KEY_SHAPE.fullmatch(plain_key) is not None


def hash_api_key(plain_key: str) -> bytes:
    return hashlib.sha256(plain_key.encode()).digest()


def generate_api_key() -> NewApiKey:
    plain_key = API_KEY_PREFIX + secrets.token_urlsafe(32)
    return NewApiKey(
        plain_key=plain_key,
        display_prefix=plain_key[:DISPLAY_PREFIX_LENGTH],
        key_hash=hash_api_key(plain_key),
    )


@dataclass(frozen=True, slots=True)
class IssuedKey:
    key_id: uuid.UUID
    plain_key: str


async def issue_api_key(postgres_pool: asyncpg.Pool, team_id: uuid.UUID, rpm: int) -> IssuedKey:
    # For services that call the gateway themselves: the plain key stays in their memory only.
    api_key = generate_api_key()
    key_id = await postgres_pool.fetchval(INSERT_API_KEY, team_id, api_key.key_hash, api_key.display_prefix, rpm)
    return IssuedKey(key_id=key_id, plain_key=api_key.plain_key)
