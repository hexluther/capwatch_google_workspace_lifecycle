# utils/database.py
from utils.tokens import _load_tokens, _save_tokens
from utils.storage import get_credentials_for_capid

def get_pending_user_by_token(token):
    tokens = _load_tokens()
    return tokens.get(token)

def get_token_by_capid(capid):
    tokens = _load_tokens()
    for t, rec in tokens.items():
        if rec.get("CAPID") == capid and not rec.get("used"):
            return t
    return None

def mark_user_token_sent(capid, token):
    tokens = _load_tokens()
    if token in tokens:
        tokens[token]['sent'] = True
        _save_tokens(tokens)

def get_credentials_by_capid(capid):
    return get_credentials_for_capid(capid)
