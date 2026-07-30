# __init__.py

from dotenv import load_dotenv
load_dotenv()

import os
import hashlib
from flask import Flask, session, redirect, url_for
from flask_login import LoginManager
from flask_pymongo import PyMongo
from flask_wtf import CSRFProtect
# flask-dance google blueprint not used; custom oauth in routes/auth.py
from werkzeug.middleware.proxy_fix import ProxyFix

from routes.auth import auth_bp
from routes.admin import admin_bp
from routes.user import user_bp
from routes.admin_templates import admin_templates_bp
from routes.credentials_token import credentials_token_bp
from routes.admin_name_changes import admin_name_changes_bp
from routes.admin_settings import admin_settings_bp
from scheduler import start_scheduler
from utils.auth_user import AdminUser
from utils.security import security_middleware

# Flask-Login setup
login_manager = LoginManager()
login_manager.login_view = 'auth.login'
csrf = CSRFProtect()


def gravatar_url(email, size=40):
    """
    Return a Gravatar URL for the given email (fallback).
    """
    digest = hashlib.md5(email.strip().lower().encode('utf-8')).hexdigest()
    return f"https://www.gravatar.com/avatar/{digest}?s={size}&d=identicon"


def create_app():
    app = Flask(__name__)
    secret = os.environ.get("FLASK_SECRET_KEY", "").strip()
    _placeholders = {"changeme", "change-me-to-a-long-random-string"}
    if not secret or secret in _placeholders or len(secret) < 32:
        raise SystemExit(
            "[Config] FLASK_SECRET_KEY is missing, a placeholder, or too short. "
            "Set a long random value (>=32 chars) in .env and restart. Generate one:\n"
            "  python -c \"import secrets; print(secrets.token_urlsafe(48))\""
        )
    app.secret_key = secret

    # Session cookies
    app.config.update(
        SESSION_COOKIE_SECURE=os.getenv("FORCE_HTTPS", "true").lower() == "true",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=60 * 60 * 8,
    )

    # CSRF for admin POSTs (member token routes are exempted below)
    csrf.init_app(app)
    
    # Handle reverse proxy headers from nginx
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)

    # block .env/.git probes and set basic security headers
    security_middleware(app)

    # ---- MongoDB Configuration ----
    mongo_host = os.environ.get("MONGO_HOST", "mongodb://localhost:27017")
    mongo_db   = os.environ.get("MONGO_DB",   "cap_google_onboarding")
    app.config["MONGO_URI"] = f"{mongo_host}/{mongo_db}"
    mongo = PyMongo(app)
    app.mongo = mongo  # accesible on current_app.mongo

    with app.app_context():
        from utils.member_lists import ensure_member_list_indexes, migrate_member_lists_from_csv
        from utils.system_settings import ensure_system_settings, apply_settings_to_runtime
        ensure_member_list_indexes()
        migrate_member_lists_from_csv()
        ensure_system_settings()
        apply_settings_to_runtime(app)

    from utils.env_config import validate_required_env
    validate_required_env()

    # ---- Application Config ----
    # Effective values loaded from MongoDB (see utils/system_settings.py).
    ADMIN_EMAILS = app.config.get("ADMIN_EMAILS", [])

    # ---- Login Manager ----
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        """
        Given the user_id (email), return an AdminUser with picture from session.
        Supports individual emails and Google Group membership in ADMIN_EMAILS.
        """
        email = (user_id or "").strip().lower()
        if not email:
            return None

        admin_emails = [
            e.strip().lower()
            for e in (app.config.get("ADMIN_EMAILS") or [])
            if e and str(e).strip()
        ]
        helper_emails = [
            e.strip().lower()
            for e in (app.config.get("ADMIN_HELPER_EMAILS") or [])
            if e and str(e).strip()
        ]
        superadmin_emails = [
            e.strip().lower()
            for e in (app.config.get("SUPERADMIN_EMAILS") or [])
            if e and str(e).strip()
        ]

        allowed = False
        if email in admin_emails or email in helper_emails or email in superadmin_emails:
            allowed = True
        else:
            try:
                from utils.google_workspace import is_user_in_group
                for entry in admin_emails + helper_emails + superadmin_emails:
                    if is_user_in_group(email, entry):
                        allowed = True
                        break
            except Exception:
                allowed = False

        if not allowed:
            return None

        picture = session.get("user_picture")
        return AdminUser(email=email, picture=picture)

    # ---- Jinja Filters ----
    app.jinja_env.filters['gravatar'] = gravatar_url

    # ---- Google OAuth Blueprint ----
    # Using custom OAuth implementation in routes/auth.py instead of Flask-Dance
    # Flask-Dance was causing redirect_uri_mismatch errors

    # ---- Root Route ----
    @app.route('/')
    def index():
        return redirect(url_for('admin.dashboard'))
    
    # ---- Register Timezone Template Filters ----
    from utils.timezone import (
        format_datetime,
        format_date,
        format_time,
        format_datetime_short,
        format_datetime_short_year,
    )
    app.jinja_env.filters['format_datetime'] = format_datetime
    app.jinja_env.filters['format_date'] = format_date
    app.jinja_env.filters['format_time'] = format_time
    app.jinja_env.filters['format_datetime_short'] = format_datetime_short
    app.jinja_env.filters['format_datetime_short_year'] = format_datetime_short_year
    
    # ---- Register Blueprints ----
    app.register_blueprint(auth_bp)                       # /login, /callback, /logout
    app.register_blueprint(admin_bp, url_prefix="/admin") # /admin/, /admin/unmatched, etc.
    app.register_blueprint(user_bp)                       # /user/...
    app.register_blueprint(admin_templates_bp)            # /admin/templates/
    app.register_blueprint(credentials_token_bp)          # /credentials/<token>
    app.register_blueprint(admin_name_changes_bp)         # /admin/name_changes/
    app.register_blueprint(admin_settings_bp)             # /admin/settings/

    # Member token pages use the URL token, not a session cookie
    csrf.exempt(user_bp)
    csrf.exempt(credentials_token_bp)

    # ---- Start Background Scheduler ----
    start_scheduler(app)

    SUPERADMIN_EMAILS = os.getenv("SUPERADMIN_EMAILS", "").split(",")
    app.config["SUPERADMIN_EMAILS"] = [e.strip().lower() for e in SUPERADMIN_EMAILS if e.strip()]
    
    ADMIN_HELPER_EMAILS = app.config.get("ADMIN_HELPER_EMAILS", [])
    app.config["ADMIN_HELPER_EMAILS"] = ADMIN_HELPER_EMAILS
    
    RESET_AWARE_EMAILS = app.config.get("RESET_AWARE_EMAILS", [])
    app.config["RESET_AWARE_EMAILS"] = RESET_AWARE_EMAILS

    def is_superadmin(email):
        return email and email.lower() in app.config["SUPERADMIN_EMAILS"]
    
    def is_admin_helper(email):
        return email and email.lower() in app.config["ADMIN_HELPER_EMAILS"]
    
    def get_user_role(email):
        """Determine user role based on email."""
        if not email:
            return "Guest"
        email = email.lower()
        if email in app.config["SUPERADMIN_EMAILS"]:
            return "Super-Admin"
        elif email in app.config["ADMIN_HELPER_EMAILS"]:
            return "Helper"
        else:
            return "Admin"

    @app.context_processor
    def inject_superadmin():
        from flask_login import current_user
        email = getattr(current_user, "email", None)
        user_role = get_user_role(email)
        # CAPWATCH-resolved roles for WGCC Add Cadet access
        wc_emails  = []
        authorized_emails = []
        try:
            from utils.wing_commander import get_wing_commander_emails, get_wgcc_add_cadet_authorized_emails
            wc_emails         = get_wing_commander_emails()
            authorized_emails = get_wgcc_add_cadet_authorized_emails()
        except Exception:
            pass
        email_lower = (email or "").lower()
        is_wing_commander    = email_lower in wc_emails
        can_use_wgcc_add_cadet = (user_role == "Super-Admin") or (email_lower in authorized_emails)
        return {
            "is_superadmin": user_role == "Super-Admin",
            "is_admin_helper": user_role == "Helper",
            "user_role": user_role,
            "is_wing_commander": is_wing_commander,
            "can_use_wgcc_add_cadet": can_use_wgcc_add_cadet,
            "it_support_email": app.config["IT_SUPPORT_EMAIL"],
            "workspace_domain": app.config["GOOGLE_WORKSPACE_DOMAIN"],
        }

    return app
