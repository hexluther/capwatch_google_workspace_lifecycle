"""
Runtime system settings stored in MongoDB (seeded from .env on first run).

MongoDB values take precedence over .env for UI-managed keys.
SUPERADMIN_EMAILS is always read from .env only (never stored here).
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from flask import current_app

# Bootstrap keys: .env only, not editable via System Settings UI.
ENV_ONLY_KEYS = frozenset({
    "SUPERADMIN_EMAILS",
    "MONGO_HOST",
    "MONGO_DB",
    "FLASK_SECRET_KEY",
    "CRED_ENC_KEY",
    "GOOGLE_CLIENT_SECRET",
})

SETTINGS_DOC_ID = "config"

_SETTINGS_CACHE: Dict[str, Any] = {}


def _field(key: str, label: str, field_type: str = "text", help_text: str = "", choices: Optional[List[str]] = None):
    return {
        "key": key,
        "label": label,
        "type": field_type,
        "help": help_text,
        "choices": choices or [],
    }


SETTING_GROUPS: List[Dict[str, Any]] = [
    {
        "id": "application",
        "title": "Application",
        "description": "Core application behavior and paths.",
        "fields": [
            _field("TIME_ZONE", "Timezone", "text", "Used for scheduler and log timestamps."),
            _field("CAPWATCH_DIR", "CAPWATCH directory", "text", "Folder containing CAPWATCH export files."),
            _field("OUTPUT_DIR", "Output / data directory", "text", "Writable folder for templates, tokens, and runtime files."),
            _field("PARENT_ORGID", "Wing ORGID", "text", "Numeric ORGID from Organization.txt for this wing."),
        ],
    },
    {
        "id": "oauth",
        "title": "OAuth and public URLs",
        "description": "Google OAuth client and callback URLs. Restart the app after changing OAuth values.",
        "fields": [
            _field("GOOGLE_CLIENT_ID", "Google OAuth client ID", "text"),
            _field("BASE_URL", "Public app URL", "text", "Must match your deployment URL."),
            _field("REDIRECT_URI", "OAuth redirect URI", "text", "Must match Google Cloud OAuth config."),
        ],
    },
    {
        "id": "workspace",
        "title": "Google Workspace",
        "description": "Domain, service account, and organizational units.",
        "fields": [
            _field("GOOGLE_WORKSPACE_DOMAIN", "Workspace domain", "text", "Primary Google Workspace domain."),
            _field("SERVICE_ACCOUNT_FILE", "Service account JSON path", "text", "Path to domain-wide delegation JSON key file."),
            _field("DELEGATED_USER", "Delegated admin mailbox", "text", "Mailbox the service account impersonates."),
            _field("GOOGLE_OU_PATH", "New user OU path", "text", "OU where newly provisioned accounts are created."),
            _field("INACTIVE_OU", "Inactive OU path", "text"),
            _field("DECEASED_OU", "Deceased OU path", "text"),
            _field("RETIRED_OU", "Retired OU path", "text"),
        ],
    },
    {
        "id": "access",
        "title": "Admin access",
        "description": "Comma-separated email lists or group addresses.",
        "fields": [
            _field("ADMIN_EMAILS", "Admin emails (login gate)", "textarea", "Users who may sign in to /admin."),
            _field("ADMIN_HELPER_EMAILS", "Admin helper emails", "textarea", "Can view most admin pages; blocked from credential resets and other sensitive actions."),
            _field("RESET_AWARE_EMAILS", "Reset-aware emails", "textarea", "Notified when credentials are reset."),
        ],
    },
    {
        "id": "notifications",
        "title": "Notifications",
        "fields": [
            _field(
                "IT_SUPPORT_EMAIL",
                "IT support mailbox",
                "text",
                "Shown on user-facing pages and workflow emails.",
            ),
        ],
    },
    {
        "id": "timing",
        "title": "Timing and tokens",
        "fields": [
            _field("PENDING_LOGIN_GRACE_HOURS", "Pending login grace (hours)", "number"),
            _field("TOKEN_LIFESPAN_DAYS", "Token lifespan (days)", "number"),
            _field("LOGFILE_LIFESPAN_DAYS", "Log retention (days)", "number"),
        ],
    },
    {
        "id": "username",
        "title": "Username and reminders",
        "fields": [
            _field("USERNAME_METHOD", "Username method", "select", choices=["Name", "CAPID"]),
            _field("GRADUATED_NUDGES", "Graduated nudges", "select", choices=["True", "False"]),
            _field("HOURS_BEFORE_NUDGE", "Hours before nudge (fixed mode)", "number"),
            _field("FIRST_NUDGE_DAYS", "First nudge (days)", "number"),
            _field("SECOND_NUDGE_DAYS", "Second nudge (days)", "number"),
            _field("THIRD_AND_SUBSEQUENT_NUDGE_DAYS", "Third+ nudge (days)", "number"),
        ],
    },
]


def managed_setting_keys() -> List[str]:
    keys: List[str] = []
    for group in SETTING_GROUPS:
        for field in group["fields"]:
            keys.append(field["key"])
    return keys


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "True" if value else "False"
    return str(value).strip()


def _parse_env_value(key: str, raw: str) -> Any:
    if key == "GRADUATED_NUDGES":
        return _stringify(raw).lower() in ("1", "true", "yes", "on")
    if key in {
        "PENDING_LOGIN_GRACE_HOURS",
        "TOKEN_LIFESPAN_DAYS",
        "LOGFILE_LIFESPAN_DAYS",
        "HOURS_BEFORE_NUDGE",
        "FIRST_NUDGE_DAYS",
        "SECOND_NUDGE_DAYS",
        "THIRD_AND_SUBSEQUENT_NUDGE_DAYS",
    }:
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            return raw
    return _stringify(raw)


def _seed_values_from_env() -> Dict[str, Any]:
    values: Dict[str, Any] = {}
    for key in managed_setting_keys():
        values[key] = _parse_env_value(key, os.getenv(key, ""))
    return values


def ensure_system_settings() -> None:
    """Seed MongoDB from .env on first run; merge any new keys on upgrade."""
    from utils.db import get_db

    db = get_db()
    doc = db.system_settings.find_one({"_id": SETTINGS_DOC_ID})
    env_values = _seed_values_from_env()

    if not doc:
        db.system_settings.insert_one({
            "_id": SETTINGS_DOC_ID,
            "values": env_values,
            "seeded_at": datetime.utcnow(),
            "updated_at": datetime.utcnow(),
        })
    else:
        existing = doc.get("values") or {}
        merged = dict(existing)
        changed = False
        for key, value in env_values.items():
            if key not in merged:
                merged[key] = value
                changed = True
        # Drop secrets that must stay env-only if they were previously stored
        for key in ENV_ONLY_KEYS:
            if key in merged:
                del merged[key]
                changed = True
        if changed:
            db.system_settings.update_one(
                {"_id": SETTINGS_DOC_ID},
                {"$set": {"values": merged, "updated_at": datetime.utcnow()}},
            )

    reload_settings_cache()


def reload_settings_cache() -> Dict[str, Any]:
    from utils.db import get_db

    global _SETTINGS_CACHE
    db = get_db()
    doc = db.system_settings.find_one({"_id": SETTINGS_DOC_ID})
    _SETTINGS_CACHE = dict((doc or {}).get("values") or {})
    return _SETTINGS_CACHE


def get_all_settings() -> Dict[str, Any]:
    if not _SETTINGS_CACHE:
        reload_settings_cache()
    return dict(_SETTINGS_CACHE)


def get_setting(key: str, default: Any = None) -> Any:
    if key in ENV_ONLY_KEYS:
        raw = os.getenv(key, default if default is not None else "")
        return _stringify(raw) if raw is not None else default

    if not _SETTINGS_CACHE:
        reload_settings_cache()

    if key in _SETTINGS_CACHE:
        value = _SETTINGS_CACHE[key]
        if value is not None and _stringify(value) != "":
            return value

    env_raw = os.getenv(key)
    if env_raw is not None and str(env_raw).strip() != "":
        return _parse_env_value(key, env_raw)
    return default


def get_setting_str(key: str, default: str = "") -> str:
    return _stringify(get_setting(key, default))


def get_setting_bool(key: str, default: bool = False) -> bool:
    raw = get_setting(key, default)
    if isinstance(raw, bool):
        return raw
    return _stringify(raw).lower() in ("1", "true", "yes", "on")


def get_setting_int(key: str, default: int = 0) -> int:
    raw = get_setting(key, default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def get_email_list(key: str) -> List[str]:
    raw = get_setting_str(key, "")
    return [e.strip().lower() for e in raw.split(",") if e.strip()]


def validate_settings(values: Dict[str, Any]) -> List[str]:
    errors: List[str] = []

    it_support = _stringify(values.get("IT_SUPPORT_EMAIL"))
    if not it_support or "@" not in it_support:
        errors.append("IT_SUPPORT_EMAIL must be a valid email address.")

    parent_orgid = _stringify(values.get("PARENT_ORGID"))
    if not parent_orgid:
        errors.append("PARENT_ORGID is required.")
    elif not parent_orgid.isdigit():
        errors.append("PARENT_ORGID must be numeric (ORGID from Organization.txt).")

    username_method = _stringify(values.get("USERNAME_METHOD"))
    if username_method not in ("Name", "CAPID"):
        errors.append("USERNAME_METHOD must be Name or CAPID.")

    for key in (
        "PENDING_LOGIN_GRACE_HOURS",
        "TOKEN_LIFESPAN_DAYS",
        "LOGFILE_LIFESPAN_DAYS",
        "HOURS_BEFORE_NUDGE",
        "FIRST_NUDGE_DAYS",
        "SECOND_NUDGE_DAYS",
        "THIRD_AND_SUBSEQUENT_NUDGE_DAYS",
    ):
        raw = _stringify(values.get(key))
        if raw and not raw.isdigit():
            errors.append(f"{key} must be a whole number.")

    return errors


def save_settings(values: Dict[str, Any]) -> None:
    from utils.db import get_db

    parsed: Dict[str, Any] = {}
    for key in managed_setting_keys():
        parsed[key] = _parse_env_value(key, values.get(key, ""))

    errors = validate_settings(parsed)
    if errors:
        raise ValueError("; ".join(errors))

    db = get_db()
    db.system_settings.update_one(
        {"_id": SETTINGS_DOC_ID},
        {
            "$set": {
                "values": parsed,
                "updated_at": datetime.utcnow(),
            }
        },
        upsert=True,
    )
    reload_settings_cache()


def apply_settings_to_runtime(app=None) -> None:
    """Push effective settings into os.environ and Flask app.config."""
    settings = get_all_settings()

    for key in managed_setting_keys():
        os.environ[key] = _stringify(settings.get(key, ""))

    target = app or (current_app._get_current_object() if current_app else None)
    if not target:
        return

    target.config["OUTPUT_DIR"] = get_setting_str("OUTPUT_DIR")
    target.config["GOOGLE_WORKSPACE_DOMAIN"] = get_setting_str("GOOGLE_WORKSPACE_DOMAIN")
    target.config["IT_SUPPORT_EMAIL"] = get_setting_str("IT_SUPPORT_EMAIL")
    target.config["PARENT_ORGID"] = get_setting_str("PARENT_ORGID")
    target.config["ADMIN_EMAILS"] = get_email_list("ADMIN_EMAILS")
    target.config["ADMIN_HELPER_EMAILS"] = get_email_list("ADMIN_HELPER_EMAILS")
    target.config["RESET_AWARE_EMAILS"] = get_email_list("RESET_AWARE_EMAILS")

    # Superadmin list is env-only by design.
    superadmins = os.getenv("SUPERADMIN_EMAILS", "")
    target.config["SUPERADMIN_EMAILS"] = [
        e.strip().lower() for e in superadmins.split(",") if e.strip()
    ]
