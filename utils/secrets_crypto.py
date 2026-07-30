"""
Encrypt stored credentials with Fernet.

CRED_ENC_KEY must be set in .env (never store it in Mongo):
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

import os
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

_PREFIX = "enc:v1:"


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    key = os.getenv("CRED_ENC_KEY", "").strip()
    if not key:
        raise RuntimeError(
            "CRED_ENC_KEY is not set. Generate one with "
            '`python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"` and set it in .env.'
        )
    return Fernet(key.encode())


def encrypt_secret(plaintext: str) -> str:
    if not plaintext:
        return plaintext
    return _PREFIX + _fernet().encrypt(plaintext.encode()).decode()


def decrypt_secret(value: str) -> str:
    """Decrypt a stored value. Plaintext without the prefix is returned as-is."""
    if not value:
        return value
    if not value.startswith(_PREFIX):
        return value
    try:
        return _fernet().decrypt(value[len(_PREFIX):].encode()).decode()
    except InvalidToken:
        return ""
