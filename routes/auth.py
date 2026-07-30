# routes/auth.py

import os
import secrets
from urllib.parse import urlencode

import requests
from flask import Blueprint, redirect, request, url_for, session, current_app
from flask_login import login_user, logout_user, login_required

from utils.auth_user import AdminUser
from utils.admin_logging import log_admin_session, log_activity

auth_bp = Blueprint("auth", __name__)

SCOPES = ["openid", "email", "profile"]


def _oauth_settings():
    from utils.system_settings import get_setting_str
    # Client secret is env-only (not stored in Mongo System Settings).
    return {
        "client_id": get_setting_str("GOOGLE_CLIENT_ID"),
        "client_secret": (os.getenv("GOOGLE_CLIENT_SECRET") or "").strip(),
        "redirect_uri": get_setting_str("REDIRECT_URI", "http://127.0.0.1:5000/callback"),
        "domain": get_setting_str("GOOGLE_WORKSPACE_DOMAIN"),
        "admin_emails": [
            e.strip().lower()
            for e in get_setting_str("ADMIN_EMAILS", "").split(",")
            if e.strip()
        ],
    }


def _oauth_fail(log_message: str, status: int = 400):
    """Log details server-side; return a generic message to the browser."""
    try:
        current_app.logger.error("[oauth] %s", log_message)
    except Exception:
        print(f"[oauth] {log_message}")
    return "Sign-in failed. Please try again or contact your administrator.", status


@auth_bp.route("/login")
def login():
    oauth = _oauth_settings()
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state
    params = {
        "client_id":     oauth["client_id"],
        "redirect_uri":  oauth["redirect_uri"],
        "response_type": "code",
        "scope":         " ".join(SCOPES),
        "access_type":   "online",
        "prompt":        "select_account",
        "hd":            oauth["domain"],
        "state":         state,
    }
    auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)
    return redirect(auth_url)


@auth_bp.route("/callback")
def callback():
    if error := request.args.get("error"):
        return _oauth_fail(f"provider error={error!r}")

    expected_state = session.pop("oauth_state", None)
    returned_state = request.args.get("state")
    if not expected_state or not returned_state or returned_state != expected_state:
        return _oauth_fail("missing or mismatched OAuth state", 403)

    code = request.args.get("code")
    if not code:
        return _oauth_fail("missing authorization code")

    from requests.auth import HTTPBasicAuth
    oauth = _oauth_settings()
    if not oauth["client_id"] or not oauth["client_secret"]:
        return _oauth_fail("OAuth client id/secret not configured")

    token_resp = requests.post(
        "https://oauth2.googleapis.com/token",
        auth=HTTPBasicAuth(oauth["client_id"], oauth["client_secret"]),
        data={
            "code":         code,
            "redirect_uri": oauth["redirect_uri"],
            "grant_type":   "authorization_code",
        },
    )
    if token_resp.status_code != 200:
        return _oauth_fail(
            f"token exchange HTTP {token_resp.status_code}: {token_resp.text[:500]}"
        )

    token_data = token_resp.json()
    access_token = token_data.get("access_token")
    if not access_token:
        return _oauth_fail("token response missing access_token")

    userinfo_resp = requests.get(
        "https://openidconnect.googleapis.com/v1/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if userinfo_resp.status_code != 200:
        return _oauth_fail(
            f"userinfo HTTP {userinfo_resp.status_code}: {userinfo_resp.text[:500]}"
        )

    userinfo = userinfo_resp.json()
    email   = userinfo.get("email")
    hd      = userinfo.get("hd")
    picture = userinfo.get("picture")
    email_lower = (email or "").lower()

    if hd != oauth["domain"]:
        return _oauth_fail(f"unauthorized domain hd={hd!r}", 403)

    has_admin_access = False
    admin_emails_lower = oauth["admin_emails"]
    if email_lower in admin_emails_lower:
        has_admin_access = True
    else:
        from utils.google_workspace import is_user_in_group
        for admin_entry in admin_emails_lower:
            if is_user_in_group(email_lower, admin_entry):
                has_admin_access = True
                break

    if not has_admin_access:
        return _oauth_fail(f"not in admin list: {email_lower}", 403)

    # New session id after login
    session.clear()
    session["user_picture"] = picture
    session["user_email"] = email_lower

    user = AdminUser(email=email_lower, picture=picture)
    login_user(user)

    log_admin_session(email_lower, "login", {"domain": hd})
    log_activity(email_lower, "login", "Admin logged in", {"domain": hd})

    return redirect(url_for("admin.dashboard"))


@auth_bp.route("/logout")
def logout():
    from flask_login import current_user

    if current_user.is_authenticated:
        admin_email = current_user.id
        log_admin_session(admin_email, "logout")
        log_activity(admin_email, "logout", "Admin logged out")

    session.clear()
    logout_user()

    return redirect(url_for("auth.login"))
