# utils/mail.py

import os
import base64
from email.message import EmailMessage
import json
from datetime import datetime

from google.oauth2 import service_account
from googleapiclient.discovery import build

from utils.database import get_credentials_by_capid
from utils.template_store import get_template
from flask import current_app

# Reuse your existing env vars
SERVICE_ACCOUNT_FILE = os.getenv("SERVICE_ACCOUNT_FILE")
SERVICE_ACCOUNT_SUBJECT = os.getenv("DELEGATED_USER")
BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:5000")
TOKEN_LIFESPAN_DAYS = int(os.getenv("TOKEN_LIFESPAN_DAYS", "7"))
from utils.env_config import get_it_support_email

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.send"]


def _email_template_context(**extra):
    """Build Jinja context with required IT_SUPPORT_EMAIL for all mail templates."""
    context = {"it_support_email": get_it_support_email()}
    context.update(extra)
    return context


def _render_email_template(template, **context):
    from utils.template_render import render_stored_email
    ctx = _email_template_context(**context)
    subject = render_stored_email(template["subject"], **ctx)
    body_txt = render_stored_email(template["body"], **ctx)
    return subject, body_txt

def _get_gmail_service():
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE,
        scopes=GMAIL_SCOPES,
        subject=SERVICE_ACCOUNT_SUBJECT
    )
    return build("gmail", "v1", credentials=creds)

def _send_via_gmail(msg: EmailMessage):
    """
    Base64-encode the full RFC822 message and send via Gmail API.
    """
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    body = {"raw": raw}
    service = _get_gmail_service()
    return service.users().messages().send(userId="me", body=body).execute()

def get_provisioned_user(capid):
    """
    Get provisioned user data from MongoDB.
    """
    from utils.secrets_crypto import decrypt_secret
    db = current_app.mongo.db
    user = db.pending_members.find_one(
        {"CAPID": capid, "workspace_email": {"$exists": True}},
        {
            "workspace_email": 1, 
            "workspace_password": 1, 
            "contact_email": 1,
            "NameFirst": 1,
            "NameLast": 1,
            "Rank": 1,
            "Unit": 1
        }
    )
    if user:
        return {
            "email": user.get("workspace_email"),
            "Password": decrypt_secret(user.get("workspace_password", "")),
            "contact_email": user.get("contact_email"),
            "NameFirst": user.get("NameFirst", ""),
            "NameLast": user.get("NameLast", ""),
            "Rank": user.get("Rank", ""),
            "Unit": user.get("Unit", "")
        }
    return {}

def send_token_link(capid: str, first_name: str, last_name: str, token: str, email: str, allow_resend: bool = False):
    """
    Send the TOS-invite email using the 'tos_invite' template.
    Includes safety checks to prevent sending if:
    - User already has TOS_SENT or beyond (unless allow_resend=True for TOS_SENT status)
    - User already has a workspace account
    
    Args:
        allow_resend: If True, allows resending to users with TOS_SENT status
    """
    db = current_app.mongo.db
    user = db.pending_members.find_one({"CAPID": capid})
    
    from utils.debug_logger import get_debug_logger
    debug_logger = get_debug_logger()
    
    # Safety check 1: Don't send if user already has TOS_SENT or beyond
    if user:
        current_status = user.get("status")
        # Allow resending to TOS_SENT if explicitly requested, but never to statuses beyond that
        if current_status in ["TOS_ACCEPTED", "PROVISIONING_IN_PROGRESS", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]:
            debug_logger.warning(f"[send_token_link] Skipping email to CAPID {capid} - status is already {current_status}")
            raise ValueError(f"Cannot send TOS email to CAPID {capid} - user status is already {current_status}")
        elif current_status == "TOS_SENT" and not allow_resend:
            debug_logger.warning(f"[send_token_link] Skipping email to CAPID {capid} - status is already {current_status}")
            raise ValueError(f"CAPID {capid} already has status 'TOS_SENT' - skipping to prevent duplicate email. Use 'Resend TOS' if needed.")
    
    # Safety check 2: Don't send if user already has a workspace account
    try:
        from utils.google_workspace import get_workspace_users
        workspace_users = get_workspace_users()
        for ws_user in workspace_users:
            ws_capid = (
                ws_user.get("customSchemas", {})
                .get("CAP", {})
                .get("CAPID")
            )
            if ws_capid and str(ws_capid) == str(capid):
                workspace_email = ws_user.get("primaryEmail", "")
                debug_logger.warning(f"[send_token_link] Skipping email to CAPID {capid} - user already has workspace account: {workspace_email}")
                raise ValueError(f"Cannot send TOS email to CAPID {capid} - user already has workspace account: {workspace_email}")
    except ValueError:
        # Re-raise ValueError (our check failed)
        raise
    except Exception as e:
        # Log but don't fail on workspace check errors (better to send TOS than skip if check fails)
        debug_logger.warning(f"[send_token_link] Error checking workspace for CAPID {capid}: {e} - continuing anyway")
    
    rank = user.get("Rank", "") if user else ""

    template = get_template("tos_invite")
    if not template:
        raise ValueError("Template 'tos_invite' not found.")

    # For initial TOS invites, always show the full lifespan (not remaining time)
    # This ensures consistency even if the token was created/reused earlier
    token_expiration_days = TOKEN_LIFESPAN_DAYS

    context = {
        "first_name": first_name,
        "last_name": last_name,
        "rank": rank,  # Added rank from pending_members
        "tos_link": f"{BASE_URL}/tos?token={token}",
        "token_expiration_days": token_expiration_days,
    }

    subject, body_txt = _render_email_template(template, **context)
    body_html = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>"
        for p in body_txt.split("\n\n") if p
    )

    msg = EmailMessage()
    msg["To"] = email
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")

    return _send_via_gmail(msg)


def send_cadet_tos_invite(capid: str, first_name: str, last_name: str, rank: str, email: str, token: str,
                          selected_domain: str, notes: str = ""):
    """Send cadet TOS invitation using cadet_tos_invite template (link to /tos?token=...; cadet_tos purpose)."""
    template = get_template("cadet_tos_invite")
    if not template:
        raise ValueError("Template 'cadet_tos_invite' not found.")
    context = {
        "first_name": first_name,
        "last_name": last_name,
        "rank": rank or "",
        "tos_link": f"{BASE_URL}/tos?token={token}",
        "token_expiration_days": TOKEN_LIFESPAN_DAYS,
        "selected_domain": selected_domain,
        "notes": notes or "",
    }
    subject, body_txt = _render_email_template(template, **context)
    body_html = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>"
        for p in body_txt.split("\n\n") if p
    )
    msg = EmailMessage()
    msg["To"] = email
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")
    return _send_via_gmail(msg)


def send_parent_consent(capid: str, cadet_name: str, parent_email: str, token: str,
                        selected_domain: str, notes: str = ""):
    """Send parental consent email with tokenized link to /parent_consent/<token>."""
    template = get_template("parental_consent_invite")
    if not template:
        raise ValueError("Template 'parental_consent_invite' not found.")
    context = {
        "cadet_name": cadet_name,
        "consent_link": f"{BASE_URL}/parent_consent/{token}",
        "token_expiration_days": TOKEN_LIFESPAN_DAYS,
        "selected_domain": selected_domain,
        "notes": notes or "",
    }
    subject, body_txt = _render_email_template(template, **context)
    body_html = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>"
        for p in body_txt.split("\n\n") if p
    )
    msg = EmailMessage()
    msg["To"] = parent_email
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")
    return _send_via_gmail(msg)


def send_login_reminder(capid: str, workspace_email: str, password: str, recipient_email: str, provision_link: str = None):
    """
    Send a login reminder email using the 'login_reminder' template.
    This reminds users who haven't logged in to access their provisioned account.
    """
    from utils.debug_logger import get_debug_logger
    
    debug_logger = get_debug_logger()
    
    print(f"[send_login_reminder] Starting login reminder email for CAPID {capid}, recipient: {recipient_email}")
    debug_logger.info(f"[send_login_reminder] Starting login reminder email for CAPID {capid}, recipient: {recipient_email}")
    
    # Fetch from pending_members
    db = current_app.mongo.db
    user = db.pending_members.find_one({"CAPID": capid})
    if not user:
        current_app.logger.warning(f"[send_login_reminder] No pending member data found for CAPID {capid}")
        user = {}
    
    first_name = user.get("NameFirst", "")
    last_name = user.get("NameLast", "")
    rank = user.get("Rank", "")
    
    print(f"[send_login_reminder] User data: rank={rank}, first_name={first_name}, last_name={last_name}")
    debug_logger.info(f"[send_login_reminder] User data: rank={rank}, first_name={first_name}, last_name={last_name}")
    
    print(f"[send_login_reminder] Loading email template 'login_reminder'...")
    debug_logger.info(f"[send_login_reminder] Loading email template 'login_reminder'...")
    template = get_template("login_reminder")
    if not template:
        print(f"[send_login_reminder] Template 'login_reminder' not found, using fallback")
        debug_logger.warning(f"[send_login_reminder] Template 'login_reminder' not found, using fallback")
        # Fallback to a simple reminder if template not found
        subject = f"Reminder: Please Log In to Your Workspace Account - {first_name} {last_name}"
        body_txt = (
            f"Hello {first_name} {last_name},\n\n"
            f"Your CAPWATCH Google Workspace account has been created, but we notice you have not yet logged in.\n\n"
            f"Please use the secure link below to view your credentials and activate your account:\n\n"
            f"{provision_link or 'Contact IT support for a new credentials link.'}\n\n"
            f"Username: {workspace_email}\n\n"
            f"If you encounter any issues signing in, please contact {get_it_support_email()}.\n\n"
            "Thank you,\nCAPWATCH Automation"
        )
        body_html = "".join(
            "<p>" + p.replace("\n", "<br>") + "</p>"
            for p in body_txt.split("\n\n") if p
        )
    else:
        print(f"[send_login_reminder] Template found, rendering with context...")
        debug_logger.info(f"[send_login_reminder] Template found, rendering with context...")
        context = {
            "first_name": first_name,
            "last_name": last_name,
            "rank": rank,
            "nick_name": "",
            "email": workspace_email,
            "temp_password": "",
            "provision_link": provision_link if provision_link else "",
            "members_unit": user.get("Unit", ""),
            "provisioned_datetime": user.get("provisioned_datetime", user.get("provisioned_at", datetime.utcnow()).isoformat() if isinstance(user.get("provisioned_at"), datetime) else str(user.get("provisioned_at", datetime.utcnow()))),
            "is_reset": False
        }
        debug_logger.info("[send_login_reminder] Rendering login reminder (password omitted)")
        subject, body_txt = _render_email_template(template, **context)
        body_html = "".join(
            "<p>" + p.replace("\n", "<br>") + "</p>"
            for p in body_txt.split("\n\n") if p
        )
        print(f"[send_login_reminder] Template rendered successfully")
        debug_logger.info(f"[send_login_reminder] Template rendered successfully")
    
    print(f"[send_login_reminder] Creating email message...")
    print(f"[send_login_reminder]   To: {recipient_email}")
    print(f"[send_login_reminder]   From: {SERVICE_ACCOUNT_SUBJECT}")
    print(f"[send_login_reminder]   Subject: {subject}")
    debug_logger.info(f"[send_login_reminder] Creating email message - To: {recipient_email}, From: {SERVICE_ACCOUNT_SUBJECT}, Subject: {subject}")
    
    msg = EmailMessage()
    msg["To"] = recipient_email
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")
    
    print(f"[send_login_reminder] Sending email via Gmail API...")
    debug_logger.info(f"[send_login_reminder] Sending email via Gmail API to {recipient_email}...")
    try:
        result = _send_via_gmail(msg)
        print(f"[send_login_reminder] ✓ Email sent successfully via Gmail API")
        print(f"[send_login_reminder] Gmail API response: {result}")
        debug_logger.info(f"[send_login_reminder] ✓ Email sent successfully via Gmail API")
        debug_logger.info(f"[send_login_reminder] Gmail API response: {result}")
        return result
    except Exception as e:
        print(f"[send_login_reminder] ✗ ERROR sending email: {e}")
        debug_logger.error(f"[send_login_reminder] ✗ ERROR sending email to {recipient_email}: {e}", exc_info=True)
        raise


def send_tos_reminder(capid: str, first_name: str, last_name: str, token: str, email: str):
    """
    Send a TOS reminder email using the 'tos_reminder' template.
    This is a gentle reminder for users who haven't accepted TOS yet.
    """
    from utils.tokens import _load_tokens
    from datetime import datetime
    from utils.debug_logger import get_debug_logger
    
    debug_logger = get_debug_logger()
    
    print(f"[send_tos_reminder] Starting reminder email for CAPID {capid}, email: {email}")
    debug_logger.info(f"[send_tos_reminder] Starting reminder email for CAPID {capid}, email: {email}")
    
    db = current_app.mongo.db
    user = db.pending_members.find_one({"CAPID": capid})
    rank = user.get("Rank", "") if user else ""
    
    print(f"[send_tos_reminder] User data: rank={rank}, first_name={first_name}, last_name={last_name}")
    debug_logger.info(f"[send_tos_reminder] User data: rank={rank}, first_name={first_name}, last_name={last_name}")

    # Calculate actual remaining days for this token
    print(f"[send_tos_reminder] Loading token expiration data...")
    debug_logger.info(f"[send_tos_reminder] Loading token expiration data for token {token[:20]}...")
    tokens = _load_tokens()
    token_entry = tokens.get(token)
    if token_entry and token_entry.get('expires'):
        expires = datetime.fromisoformat(token_entry['expires'])
        now = datetime.utcnow()
        remaining_days = max(0, (expires - now).days)
        # If less than 1 day remains, show "less than 1 day" or the actual hours
        if remaining_days == 0:
            hours_remaining = (expires - now).total_seconds() / 3600
            if hours_remaining < 1:
                token_expiration_days = "less than 1 day"
            else:
                token_expiration_days = f"{int(hours_remaining)} hours"
        else:
            token_expiration_days = remaining_days
        print(f"[send_tos_reminder] Token expires in {token_expiration_days}")
        debug_logger.info(f"[send_tos_reminder] Token expires in {token_expiration_days}")
    else:
        # Fallback to static value if token not found - show "X or less" to be accurate
        token_expiration_days = f"{TOKEN_LIFESPAN_DAYS} or less"
        print(f"[send_tos_reminder] Token not found in store, using fallback: {token_expiration_days}")
        debug_logger.warning(f"[send_tos_reminder] Token not found in store, using fallback: {token_expiration_days}")

    print(f"[send_tos_reminder] Loading email template 'tos_reminder'...")
    debug_logger.info(f"[send_tos_reminder] Loading email template 'tos_reminder'...")
    template = get_template("tos_reminder")
    if not template:
        print(f"[send_tos_reminder] Template 'tos_reminder' not found, using fallback")
        debug_logger.warning(f"[send_tos_reminder] Template 'tos_reminder' not found, using fallback")
        # Fallback to a simple reminder if template not found
        subject = f"Reminder: Please Complete Your CAPWATCH Google Workspace - {first_name} {last_name}"
        expiration_text = f"{token_expiration_days}" if isinstance(token_expiration_days, int) else token_expiration_days
        body_txt = (
            f"Hello {first_name} {last_name},\n\n"
            f"This is a friendly reminder that you have a pending Terms of Service acceptance.\n\n"
            f"Please review and accept our Terms of Service:\n"
            f"{BASE_URL}/tos?token={token}\n\n"
            f"(This link will expire in {expiration_text}.)\n\n"
            "Thank you,\nIT Support"
        )
        body_html = (
            f"<p>Hello {first_name} {last_name},</p>"
            f"<p>This is a friendly reminder that you have a pending Terms of Service acceptance.</p>"
            f"<p>Please review and accept our Terms of Service: "
            f"<a href=\"{BASE_URL}/tos?token={token}\">Review Terms of Service</a></p>"
            f"<p><em>(This link will expire in {expiration_text}.)</em></p>"
            "<p>Thank you,<br>IT Support</p>"
        )
    else:
        print(f"[send_tos_reminder] Template found, rendering with context...")
        debug_logger.info(f"[send_tos_reminder] Template found, rendering with context...")
        context = {
            "first_name": first_name,
            "last_name": last_name,
            "rank": rank,
            "tos_link": f"{BASE_URL}/tos?token={token}",
            "token_expiration_days": token_expiration_days,
        }
        debug_logger.info("[send_tos_reminder] Rendering TOS reminder")
        subject, body_txt = _render_email_template(template, **context)
        body_html = "".join(
            "<p>" + p.replace("\n", "<br>") + "</p>"
            for p in body_txt.split("\n\n") if p
        )
        print(f"[send_tos_reminder] Template rendered successfully")
        debug_logger.info(f"[send_tos_reminder] Template rendered successfully")

    print(f"[send_tos_reminder] Creating email message...")
    print(f"[send_tos_reminder]   To: {email}")
    print(f"[send_tos_reminder]   From: {SERVICE_ACCOUNT_SUBJECT}")
    print(f"[send_tos_reminder]   Subject: {subject}")
    debug_logger.info(f"[send_tos_reminder] Creating email message - To: {email}, From: {SERVICE_ACCOUNT_SUBJECT}, Subject: {subject}")
    
    msg = EmailMessage()
    msg["To"] = email
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")

    print(f"[send_tos_reminder] Sending email via Gmail API...")
    debug_logger.info(f"[send_tos_reminder] Sending email via Gmail API to {email}...")
    try:
        result = _send_via_gmail(msg)
        print(f"[send_tos_reminder] ✓ Email sent successfully via Gmail API")
        print(f"[send_tos_reminder] Gmail API response: {result}")
        debug_logger.info(f"[send_tos_reminder] ✓ Email sent successfully via Gmail API")
        debug_logger.info(f"[send_tos_reminder] Gmail API response: {result}")
        return result
    except Exception as e:
        print(f"[send_tos_reminder] ✗ ERROR sending email: {e}")
        debug_logger.error(f"[send_tos_reminder] ✗ ERROR sending email to {email}: {e}", exc_info=True)
        raise

def send_provision_email(capid: str, link: str, recipient_email: str = None, workspace_email: str = None, password: str = None, is_reset: bool = False):
    """
    Send the provision-notice email using the 'provision_notice' template.
    recipient_email: where to send the email (contact/original email)
    workspace_email: the new Google Workspace email (for the template context)
    """
    # Get credentials if needed
    creds = {}
    if workspace_email is None or password is None:
        creds = get_credentials_by_capid(capid) or {}
    
    if not workspace_email:
        workspace_email = creds.get("email", "")
    if not workspace_email:
        raise ValueError(f"No credentials/email found for CAPID {capid}")
    
    if not password:
        password = creds.get("Password", "")

    # Fetch from pending_members
    db = current_app.mongo.db
    user = db.pending_members.find_one({"CAPID": capid})
    if not user:
        current_app.logger.warning(f"No pending member data found for CAPID {capid}")
        user = {}

    # Fetch aliases from Google Workspace
    aliases = []
    try:
        from utils.google_workspace import get_directory_service
        service = get_directory_service()
        ws_user = service.users().get(userKey=workspace_email, projection="full").execute()
        aliases_raw = ws_user.get('aliases', [])
        # Extract just the email addresses
        if isinstance(aliases_raw, list):
            aliases = [alias if isinstance(alias, str) else alias.get('alias', '') for alias in aliases_raw]
    except Exception as e:
        current_app.logger.debug(f"Could not fetch aliases for {workspace_email}: {e}")
        # Not critical - continue without aliases

    context = {
        "first_name": user.get("NameFirst", creds.get("NameFirst", "")),
        "last_name": user.get("NameLast", creds.get("NameLast", "")),
        "rank": user.get("Rank", ""),
        "nick_name": "",
        "email": workspace_email,  # Always the new workspace email
        "aliases": aliases,  # List of alias email addresses
        "aliases_text": ", ".join(aliases) if aliases else "",  # Comma-separated for easy display
        "temp_password": password if password is not None else creds.get("password", ""),
        "provision_link": link,
        "members_unit": user.get("Unit", ""),
        "provisioned_datetime": user.get("provisioned_datetime", creds.get("created", datetime.utcnow().isoformat())),
        "is_reset": is_reset  # New parameter to distinguish reset from initial provision
    }

    template = get_template("provision_notice")
    if not template:
        raise ValueError("Template 'provision_notice' not found.")

    subject, body_txt = _render_email_template(template, **context)
    body_html = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>"
        for p in body_txt.split("\n\n") if p
    )

    msg = EmailMessage()
    msg["To"] = recipient_email or workspace_email  # fallback for backward compatibility
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")

    return _send_via_gmail(msg)

def send_admin_notice(
    capid: str,
    first_name: str,
    last_name: str,
    rank: str,
    nick_name: str,
    provisioned_email: str,
    members_unit: str,
    provisioned_datetime: str,
    temp_password: str
):
    """
    Send an admin-notice email (to IT support mailbox) using the 'admin_notice' template.
    """
    template = get_template("admin_notice")
    if not template:
        raise ValueError("Template 'admin_notice' not found.")

    # Fetch aliases from Google Workspace
    aliases = []
    try:
        from utils.google_workspace import get_directory_service
        service = get_directory_service()
        ws_user = service.users().get(userKey=provisioned_email, projection="full").execute()
        aliases_raw = ws_user.get('aliases', [])
        if isinstance(aliases_raw, list):
            aliases = [alias if isinstance(alias, str) else alias.get('alias', '') for alias in aliases_raw]
    except Exception as e:
        current_app.logger.debug(f"Could not fetch aliases for {provisioned_email}: {e}")

    context = {
        "capid": capid,
        "first_name": first_name,
        "last_name": last_name,
        "rank": rank,
        "nick_name": nick_name or "",
        "provisioned_email": provisioned_email,
        "aliases": aliases,
        "aliases_text": ", ".join(aliases) if aliases else "",
        "members_unit": members_unit,
        "provisioned_datetime": provisioned_datetime,
        "temp_password": "",
    }

    subject, body_txt = _render_email_template(template, **context)
    body_html = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>"
        for p in body_txt.split("\n\n") if p
    )

    msg = EmailMessage()
    msg["To"] = get_it_support_email()
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")

    return _send_via_gmail(msg)

def send_admin_reset_notice(
    capid: str,
    first_name: str,
    last_name: str,
    rank: str,
    workspace_email: str,
    contact_email: str,
    reset_by: str,
    temp_password: str,
    is_resend: bool = False
):
    """
    Send an admin reset notice email using the 'admin_reset_notice' template.
    """
    template = get_template("admin_reset_notice")
    if not template:
        raise ValueError("Template 'admin_reset_notice' not found.")

    context = {
        "capid": capid,
        "first_name": first_name,
        "last_name": last_name,
        "rank": rank,
        "workspace_email": workspace_email,
        "contact_email": contact_email,
        "reset_by": reset_by,
        "reset_datetime": datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC'),
        "temp_password": "",
        "is_resend": is_resend,
    }

    subject, body_txt = _render_email_template(template, **context)
    body_html = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>"
        for p in body_txt.split("\n\n") if p
    )

    msg = EmailMessage()
    msg["To"] = get_it_support_email()
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")

    return _send_via_gmail(msg)

def send_reset_aware_notifications(capid, admin_email, user_name, workspace_email, contact_email, reset_type="Password Reset"):
    """Send notifications to RESET_AWARE_EMAILS when credentials are reset."""
    from flask import current_app
    
    reset_aware_emails = current_app.config.get('RESET_AWARE_EMAILS', [])
    if not reset_aware_emails:
        return  # No emails configured
    
    subject = f"CAPWATCH Credential Reset Notification - {user_name} ({workspace_email})"
    body = (
        f"RESET AWARE NOTIFICATION\n\n"
        f"A credential reset has been performed:\n\n"
        f"CAPID: {capid}\n"
        f"Member: {user_name}\n"
        f"Workspace Email: {workspace_email}\n"
        f"Contact Email: {contact_email}\n"
        f"Reset By: {admin_email}\n"
        f"Reset Type: {reset_type}\n"
        f"Reset Date/Time: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}\n\n"
        f"This is an automated notification.\n\n"
        f"CAPWATCH Automation System"
    )
    
    # Send to all configured reset-aware emails
    for email in reset_aware_emails:
        try:
            msg = EmailMessage()
            msg["To"] = email
            msg["From"] = SERVICE_ACCOUNT_SUBJECT
            msg["Subject"] = subject
            msg.set_content(body)
            
            # Simple HTML version
            html_body = body.replace('\n', '<br>')
            msg.add_alternative(f"<p>{html_body}</p>", subtype="html")
            
            _send_via_gmail(msg)
        except Exception as e:
            print(f"[Mail] Failed to send reset notification to {email}: {e}")

def send_inactive_notice(capid: str, first_name: str, last_name: str, rank: str, workspace_email: str, contact_email: str, reason: str):
    """
    Send an inactive notice email using the 'inactive_notice' template.
    Sent when a user is moved to the Inactive OU.
    Sends one email to member (with workspace as BCC if different) and one to IT.
    """
    template = get_template("inactive_notice")
    if not template:
        raise ValueError("Template 'inactive_notice' not found.")

    context = {
        "capid": capid,
        "first_name": first_name,
        "last_name": last_name,
        "rank": rank or "",
        "workspace_email": workspace_email,
        "contact_email": contact_email,
        "reason": reason,
        "moved_datetime": datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC'),
    }

    subject, body_txt = _render_email_template(template, **context)
    body_html = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>"
        for p in body_txt.split("\n\n") if p
    )

    # Send to the user (with workspace email as BCC if different)
    msg = EmailMessage()
    msg["To"] = contact_email
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    
    # BCC workspace email if it's different from contact email
    if workspace_email and workspace_email.lower() != contact_email.lower():
        msg["Bcc"] = workspace_email
    
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")
    _send_via_gmail(msg)
    
    # Send one copy to IT with special subject
    admin_subject = f"[IT NOTIFICATION] {subject}"
    admin_msg = EmailMessage()
    admin_msg["To"] = get_it_support_email()
    admin_msg["From"] = SERVICE_ACCOUNT_SUBJECT
    admin_msg["Subject"] = admin_subject
    admin_msg.set_content(body_txt)
    admin_msg.add_alternative(body_html, subtype="html")
    _send_via_gmail(admin_msg)
    
    return True

def send_reactivate_notice(capid: str, first_name: str, last_name: str, rank: str, workspace_email: str, contact_email: str):
    """
    Send a reactivate notice email using the 'reactivate_notice' template.
    Sent when a user is moved back from the Inactive OU to the root OU.
    Sends one email to member (with workspace as BCC if different) and one to IT.
    """
    template = get_template("reactivate_notice")
    if not template:
        raise ValueError("Template 'reactivate_notice' not found.")

    context = {
        "capid": capid,
        "first_name": first_name,
        "last_name": last_name,
        "rank": rank or "",
        "workspace_email": workspace_email,
        "contact_email": contact_email,
        "reactivated_datetime": datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC'),
    }

    subject, body_txt = _render_email_template(template, **context)
    body_html = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>"
        for p in body_txt.split("\n\n") if p
    )

    # Send to the user (with workspace email as BCC if different)
    msg = EmailMessage()
    msg["To"] = contact_email
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    
    # BCC workspace email if it's different from contact email
    if workspace_email and workspace_email.lower() != contact_email.lower():
        msg["Bcc"] = workspace_email
    
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")
    _send_via_gmail(msg)
    
    # Send one copy to IT with special subject
    admin_subject = f"[IT NOTIFICATION] {subject}"
    admin_msg = EmailMessage()
    admin_msg["To"] = get_it_support_email()
    admin_msg["From"] = SERVICE_ACCOUNT_SUBJECT
    admin_msg["Subject"] = admin_subject
    admin_msg.set_content(body_txt)
    admin_msg.add_alternative(body_html, subtype="html")
    _send_via_gmail(admin_msg)
    
    return True

def send_tos_accepted_notice(capid: str, first_name: str, last_name: str, rank: str, contact_email: str):
    """
    Send a TOS acceptance confirmation email using the 'tos_accepted_notice' template.
    Sent when a user accepts the Terms of Service.
    """
    template = get_template("tos_accepted_notice")
    if not template:
        raise ValueError("Template 'tos_accepted_notice' not found.")

    context = {
        "capid": capid,
        "first_name": first_name,
        "last_name": last_name,
        "rank": rank or "",
        "contact_email": contact_email,
        "accepted_datetime": datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC'),
    }

    subject, body_txt = _render_email_template(template, **context)
    body_html = "".join(
        "<p>" + p.replace("\n", "<br>") + "</p>"
        for p in body_txt.split("\n\n") if p
    )

    # Send to the user only (no IT notification for TOS acceptance)
    msg = EmailMessage()
    msg["To"] = contact_email
    msg["From"] = SERVICE_ACCOUNT_SUBJECT
    msg["Subject"] = subject
    msg.set_content(body_txt)
    msg.add_alternative(body_html, subtype="html")
    
    return _send_via_gmail(msg)