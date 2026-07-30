"""
Required environment variables. Validated at application startup (no hardcoded wing/contact defaults).
"""

import os
import re
import sys

from utils.system_settings import get_setting_str


def _fail(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def validate_required_env() -> None:
    """Abort startup if required settings are missing or invalid."""
    it_support = get_setting_str("IT_SUPPORT_EMAIL")
    if not it_support:
        _fail(
            "\n[Config] IT_SUPPORT_EMAIL is required.\n"
            "Set it in System Settings or .env and restart.\n"
        )
    if "@" not in it_support:
        _fail(
            f"\n[Config] IT_SUPPORT_EMAIL must be a valid email address (got: {it_support!r}).\n"
        )

    parent_orgid = get_setting_str("PARENT_ORGID")
    if not parent_orgid:
        _fail(
            "\n[Config] PARENT_ORGID is required.\n"
            "Set the Wing ORGID from Organization.txt in System Settings or .env and restart.\n"
            "There is no default wing; using the wrong ORGID would assign the wrong Wing Commander and IT Director.\n"
        )
    if not re.fullmatch(r"\d+", parent_orgid):
        _fail(
            f"\n[Config] PARENT_ORGID must be numeric (ORGID from Organization.txt). Got: {parent_orgid!r}\n"
        )

    workspace_domain = get_setting_str("GOOGLE_WORKSPACE_DOMAIN")
    if not workspace_domain:
        _fail(
            "\n[Config] GOOGLE_WORKSPACE_DOMAIN is required.\n"
            "Set the primary Google Workspace domain in System Settings or .env and restart.\n"
            "There is no default domain; accounts and matching use this value for email addresses.\n"
        )

    cred_enc_key = (os.getenv("CRED_ENC_KEY") or "").strip()
    if not cred_enc_key:
        _fail(
            "\n[Config] CRED_ENC_KEY is required.\n"
            "Generate one and set it in .env, then restart:\n"
            '  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"\n'
        )

    client_secret = (os.getenv("GOOGLE_CLIENT_SECRET") or "").strip()
    if not client_secret:
        _fail(
            "\n[Config] GOOGLE_CLIENT_SECRET is required in .env.\n"
            "It is not stored in System Settings. Set it from your Google Cloud OAuth client and restart.\n"
        )


def get_parent_orgid() -> str:
    """Return configured wing ORGID."""
    parent_orgid = get_setting_str("PARENT_ORGID")
    if not parent_orgid:
        raise RuntimeError(
            "PARENT_ORGID is not set. Set it in System Settings or .env and restart the application."
        )
    return parent_orgid


def get_it_support_email() -> str:
    """Return configured IT support mailbox."""
    email = get_setting_str("IT_SUPPORT_EMAIL")
    if not email:
        raise RuntimeError(
            "IT_SUPPORT_EMAIL is not set. Set it in System Settings or .env and restart the application."
        )
    return email


def _setting_or_env(key: str) -> str:
    """Read a setting/env value safely outside (or inside) app context."""
    try:
        value = (get_setting_str(key) or "").strip()
        if value:
            return value
    except Exception:
        pass
    return (os.getenv(key) or "").strip()


def get_workspace_domain() -> str:
    """Return the primary Google Workspace domain from settings/env."""
    domain = _setting_or_env("GOOGLE_WORKSPACE_DOMAIN")
    if not domain:
        raise RuntimeError(
            "GOOGLE_WORKSPACE_DOMAIN is not set. Set it in System Settings or .env and restart the application."
        )
    return domain


def get_inactive_ou() -> str:
    """Return configured Inactive OU path (empty string when unset)."""
    return _setting_or_env("INACTIVE_OU")


def get_deceased_ou() -> str:
    """Return configured Deceased OU path (empty string when unset)."""
    return _setting_or_env("DECEASED_OU")


def get_retired_ou() -> str:
    """Return configured Retired OU path (empty string when unset)."""
    return _setting_or_env("RETIRED_OU")
