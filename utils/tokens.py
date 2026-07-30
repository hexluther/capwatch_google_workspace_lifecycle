# utils/tokens.py

import secrets
import string
import json
import os
import time
from datetime import datetime, timedelta
from contextlib import contextmanager

# Default lifespan for TOS tokens in days
TOKEN_LIFESPAN_DAYS = 7


def get_token_file():
    """
    Resolve the tokens.json path.
    Prefer TOKEN_FILE; otherwise OUTPUT_DIR/tokens.json; otherwise cwd.
    """
    explicit = os.getenv("TOKEN_FILE")
    if explicit:
        return explicit
    output_dir = os.getenv("OUTPUT_DIR")
    if output_dir:
        return os.path.join(output_dir, "tokens.json")
    return os.path.join(os.getcwd(), "tokens.json")


# Backwards-compatible module attribute (resolved at import; prefer get_token_file()).
token_file = get_token_file()


def _lock_path(path: str) -> str:
    return path + ".lock"


@contextmanager
def _token_file_lock(timeout: float = 10.0):
    """Exclusive lock around token file read/write (cross-process)."""
    path = get_token_file()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    lock_file = _lock_path(path)
    start = time.time()
    while True:
        try:
            fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("ascii", errors="ignore"))
            os.close(fd)
            break
        except FileExistsError:
            if time.time() - start > timeout:
                # Stale lock fallback: take over after timeout
                try:
                    os.remove(lock_file)
                except OSError:
                    pass
                start = time.time()
            else:
                time.sleep(0.05)
    try:
        yield
    finally:
        try:
            os.remove(lock_file)
        except OSError:
            pass


def _load_tokens_unlocked():
    path = get_token_file()
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_tokens_unlocked(tokens):
    path = get_token_file()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(tokens, f, indent=2)
    os.replace(tmp, path)


def _load_tokens():
    with _token_file_lock():
        return _load_tokens_unlocked()


def _save_tokens(tokens):
    with _token_file_lock():
        _save_tokens_unlocked(tokens)


def generate_token(capid, purpose):
    """
    Generate a new 32-character token for given CAPID and purpose.
    """
    token = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32))
    with _token_file_lock():
        tokens = _load_tokens_unlocked()
        now = datetime.utcnow()
        expires = (now + timedelta(days=TOKEN_LIFESPAN_DAYS)).isoformat()
        tokens[token] = {
            "CAPID": capid,
            "purpose": purpose,
            "created": now.isoformat(),
            "expires": expires,
            "used": False,
        }
        _save_tokens_unlocked(tokens)
    return token


def validate_token(token, purpose):
    """
    Validate token for given purpose; return entry if valid, else None.
    """
    with _token_file_lock():
        tokens = _load_tokens_unlocked()
        entry = tokens.get(token)
        if not entry:
            return None
        if entry.get("purpose") != purpose or entry.get("used"):
            return None
        if datetime.utcnow() > datetime.fromisoformat(entry["expires"]):
            return None
        return dict(entry)


def claim_token(token, purpose):
    """
    Atomically validate and mark a token used. Returns the entry, or None.
    """
    with _token_file_lock():
        tokens = _load_tokens_unlocked()
        entry = tokens.get(token)
        if not entry:
            return None
        if entry.get("purpose") != purpose or entry.get("used"):
            return None
        if datetime.utcnow() > datetime.fromisoformat(entry["expires"]):
            return None
        tokens[token]["used"] = True
        _save_tokens_unlocked(tokens)
        return dict(entry)


def mark_token_used(token):
    """
    Mark a token as used so it cannot be reused.
    """
    with _token_file_lock():
        tokens = _load_tokens_unlocked()
        if token in tokens:
            tokens[token]["used"] = True
            _save_tokens_unlocked(tokens)


def mark_parent_consent_used_and_siblings(token):
    """
    Mark this parent_consent token as used, and mark all other parent_consent
    tokens for the same CAPID (siblings) as used, so only the first parent
    to complete counts.
    """
    with _token_file_lock():
        tokens = _load_tokens_unlocked()
        entry = tokens.get(token)
        if not entry or entry.get("purpose") != "parent_consent":
            if token in tokens:
                tokens[token]["used"] = True
                _save_tokens_unlocked(tokens)
            return
        capid = entry.get("CAPID")
        tokens[token]["used"] = True
        for t, v in tokens.items():
            if v.get("purpose") == "parent_consent" and v.get("CAPID") == capid and not v.get("used"):
                tokens[t]["used"] = True
        _save_tokens_unlocked(tokens)


def get_tokens_by_purpose(purpose):
    """
    Return all unused tokens matching a purpose.
    """
    with _token_file_lock():
        tokens = _load_tokens_unlocked()
        now = datetime.utcnow().isoformat()
        return {
            t: v for t, v in tokens.items()
            if v.get("purpose") == purpose and not v.get("used") and v.get("expires", now) > now
        }


def get_or_create_token(capid, purpose):
    """
    Retrieve an existing unused token for CAPID/purpose or create a new one.
    """
    with _token_file_lock():
        tokens = _load_tokens_unlocked()
        now = datetime.utcnow()
        for t, v in tokens.items():
            if (
                v.get("CAPID") == capid
                and v.get("purpose") == purpose
                and not v.get("used")
                and now <= datetime.fromisoformat(v.get("expires", now.isoformat()))
            ):
                return t
        token = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32))
        expires = (now + timedelta(days=TOKEN_LIFESPAN_DAYS)).isoformat()
        tokens[token] = {
            "CAPID": capid,
            "purpose": purpose,
            "created": now.isoformat(),
            "expires": expires,
            "used": False,
        }
        _save_tokens_unlocked(tokens)
        return token
