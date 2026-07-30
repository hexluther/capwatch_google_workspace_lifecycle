# utils/google_workspace.py

import os
import secrets
import string
import threading as _threading
import time as _time
from pathlib import Path

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

_sysrand = secrets.SystemRandom()


def get_new_user_ou_path() -> str:
    """OU path for newly provisioned accounts."""
    from utils.system_settings import get_setting_str
    path = get_setting_str("GOOGLE_OU_PATH", "/")
    return path or "/"

# ---------------------------------------------------------------------------
# In-process cache for get_workspace_users()
# Avoids hammering the Directory API when multiple call-sites need the list
# within the same scheduler cycle or request.  TTL is configurable via env.
# ---------------------------------------------------------------------------
_WS_USERS_CACHE: dict = {"users": None, "fetched_at": 0.0}
_WS_USERS_LOCK = _threading.Lock()
_WS_USERS_TTL_SECONDS = int(os.getenv("WORKSPACE_USERS_CACHE_TTL_SECONDS", "300"))  # default 5 min


def invalidate_workspace_users_cache():
    """Force the next call to get_workspace_users() to fetch fresh data.
    Call this immediately after creating or deleting a Workspace account."""
    with _WS_USERS_LOCK:
        _WS_USERS_CACHE["users"] = None
        _WS_USERS_CACHE["fetched_at"] = 0.0


SCOPES = [
    'https://www.googleapis.com/auth/admin.directory.user',
    'https://www.googleapis.com/auth/admin.directory.group.readonly',
]

# Separate scope set for domain listing - only used if authorized in DWD
_DOMAIN_SCOPES = [
    'https://www.googleapis.com/auth/admin.directory.user',
    'https://www.googleapis.com/auth/admin.directory.group.readonly',
    'https://www.googleapis.com/auth/admin.directory.domain.readonly',
]

_GMAIL_SENDAS_SCOPES = [
    "https://www.googleapis.com/auth/gmail.settings.basic",
]


def get_directory_service():
    """
    Returns a delegated Admin SDK Directory API client.
    """
    service_file   = os.getenv("SERVICE_ACCOUNT_FILE")
    delegated_user = os.getenv("DELEGATED_USER")
    creds = service_account.Credentials.from_service_account_file(
        service_file,
        scopes=SCOPES
    )
    delegated = creds.with_subject(delegated_user)
    return build('admin', 'directory_v1', credentials=delegated)


def is_user_in_group(user_email, group_email):
    """
    Check if a user is a member of a Google Group.
    
    Args:
        user_email: The email address of the user to check
        group_email: The email address of the group
        
    Returns:
        True if user is a member of the group, False otherwise
    """
    try:
        service = get_directory_service()
        
        # Check if the user is a member of the group
        try:
            result = service.members().hasMember(
                groupKey=group_email,
                memberKey=user_email
            ).execute()
            
            # hasMember returns {'isMember': True/False}
            return result.get('isMember', False)
        except HttpError as e:
            # If group doesn't exist or user doesn't have permission, return False
            if e.resp.status == 404:
                return False
            # Re-raise other errors
            raise
            
    except Exception as e:
        # Log error but don't fail authentication - return False to be safe
        print(f"[WARNING] Failed to check group membership for {user_email} in {group_email}: {e}")
        return False


def get_workspace_users(force_refresh: bool = False):
    """
    Return a list of raw user dicts from Admin SDK, projection=full.

    Results are cached for _WS_USERS_TTL_SECONDS (default 5 min) to avoid
    redundant full paginated fetches across multiple call-sites in the same
    scheduler cycle.  Pass force_refresh=True or call
    invalidate_workspace_users_cache() to bypass the cache.
    """
    with _WS_USERS_LOCK:
        if not force_refresh and _WS_USERS_CACHE["users"] is not None:
            age = _time.time() - _WS_USERS_CACHE["fetched_at"]
            if age < _WS_USERS_TTL_SECONDS:
                print(f"[get_workspace_users] Returning cached result "
                      f"({len(_WS_USERS_CACHE["users"])} users, "
                      f"age={age:.0f}s / ttl={_WS_USERS_TTL_SECONDS}s)")
                return list(_WS_USERS_CACHE["users"])

    # Cache miss or forced refresh - fetch from API
    service = get_directory_service()
    domain  = os.getenv("GOOGLE_WORKSPACE_DOMAIN")
    page_token = None
    users = []
    page_num = 0

    while True:
        page_num += 1
        resp = service.users().list(
            customer='my_customer',
            domain=domain,
            projection='full',
            maxResults=500,
            pageToken=page_token
        ).execute()

        batch_users = resp.get('users', [])
        users.extend(batch_users)
        print(f"[get_workspace_users] Fetched page {page_num}: {len(batch_users)} users (total: {len(users)})")

        page_token = resp.get('nextPageToken')
        if not page_token:
            break

    print(f"[get_workspace_users] Completed: {len(users)} total workspace users fetched")

    with _WS_USERS_LOCK:
        _WS_USERS_CACHE["users"] = users
        _WS_USERS_CACHE["fetched_at"] = _time.time()

    return list(users)


def get_workspace_domains():
    """
    Return list of domain names for the customer's Google Workspace.

    Resolution order:
      1. domains.list API (requires admin.directory.domain.readonly in DWD).
      2. WORKSPACE_DOMAINS env var (comma-separated) - fallback if API is unavailable.
         Example:  WORKSPACE_DOMAINS=capwatch.cap.gov,aux.cap.gov
      3. GOOGLE_WORKSPACE_DOMAIN env var (single domain last resort).
    """
    service_file   = os.getenv("SERVICE_ACCOUNT_FILE")
    delegated_user = os.getenv("DELEGATED_USER")

    # 1. Try the Directory API
    try:
        creds = service_account.Credentials.from_service_account_file(
            service_file, scopes=_DOMAIN_SCOPES
        )
        delegated = creds.with_subject(delegated_user)
        service = build('admin', 'directory_v1', credentials=delegated)
        resp = service.domains().list(customer='my_customer').execute()
        names = [d.get('domainName', '').strip() for d in resp.get('domains', []) if d.get('domainName')]
        if names:
            return names
    except Exception as e:
        print(f"[get_workspace_domains] API unavailable ({type(e).__name__}: {e}). "
              f"Falling back to WORKSPACE_DOMAINS env var.")

    # 2. WORKSPACE_DOMAINS env var fallback
    workspace_domains_env = os.getenv("WORKSPACE_DOMAINS", "").strip()
    if workspace_domains_env:
        domains = [d.strip() for d in workspace_domains_env.split(",") if d.strip()]
        if domains:
            return domains

    # 3. Single-domain last resort
    env_domain = os.getenv("GOOGLE_WORKSPACE_DOMAIN", "").strip()
    return [env_domain] if env_domain else []


def list_aliases_for_user(primary_email):
    """
    Return a list of alias strings for the given primary email.
    If unauthorized, returns empty list.
    """
    service = get_directory_service()
    try:
        resp = service.users().aliases().list(
            userKey=primary_email,
        ).execute()
        return [a['alias'].lower() for a in resp.get('aliases', [])]
    except HttpError as e:
        print(f"[WARN] Unable to fetch aliases for {primary_email}: {e}")
        return []


def batch_fetch_aliases(primary_emails, batch_size=50):
    """
    Fetch aliases for multiple users in batches to reduce API calls.
    Returns a dict mapping primary_email -> list of aliases.
    """
    service = get_directory_service()
    alias_map = {}
    
    # Process in batches to avoid overwhelming the API
    for i in range(0, len(primary_emails), batch_size):
        batch = primary_emails[i:i + batch_size]
        print(f"[batch_fetch_aliases] Processing batch {i//batch_size + 1}/{(len(primary_emails) + batch_size - 1)//batch_size} ({len(batch)} users)")
        
        for primary_email in batch:
            try:
                resp = service.users().aliases().list(
                    userKey=primary_email,
                ).execute()
                alias_map[primary_email] = [a['alias'].lower() for a in resp.get('aliases', [])]
            except HttpError as e:
                print(f"[WARN] Unable to fetch aliases for {primary_email}: {e}")
                alias_map[primary_email] = []
    
    return alias_map


def generate_temp_password(length=12):
    """
    Return a random temporary password that meets Google Workspace requirements.
    Guarantees at least one uppercase, one lowercase, one digit, and one $ sign.
    The $ sign makes it easy for admins to visually verify password validity.
    The $ is always placed in a middle position (never first or last character).
    """
    if length < 8:
        length = 8  # Google Workspace minimum

    password_chars = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
    ]

    remaining_length = length - len(password_chars) - 1  # -1 for the $
    all_chars = string.ascii_letters + string.digits
    password_chars.extend(secrets.choice(all_chars) for _ in range(remaining_length))

    _sysrand.shuffle(password_chars)

    # Place $ somewhere in the middle (not first/last)
    dollar_position = 1 + secrets.randbelow(length - 2)
    password_chars.insert(dollar_position, '$')

    return ''.join(password_chars)


def create_workspace_user(given_name, family_name, email, capid, secondary_email=None, user_data=None):
    """
    Create a new Google Workspace user, return the temporary password or None.
    user_data: dict containing:
        - NameFirst: Legal first name (ONLY if nickname used, otherwise None)
        - Email: Contact email
        - Rank: Member rank
        - Charter: Unit charter (e.g., "NER-PA-185")
    """
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_error, log_provisioning_success, log_google_api_call
    from datetime import datetime
    
    debug_logger = get_debug_logger()
    
    debug_logger.info(f"=== CREATE WORKSPACE USER STARTED ===")
    debug_logger.info(f"given_name: {given_name}")
    debug_logger.info(f"family_name: {family_name}")
    debug_logger.info(f"email: {email}")
    debug_logger.info(f"capid: {capid}")
    debug_logger.info(f"secondary_email: {secondary_email}")
    debug_logger.info(f"user_data: {user_data}")
    
    service = get_directory_service()
    password = generate_temp_password()
    
    debug_logger.info(f"Generated password: {'[SET]' if password else '[NOT SET]'}")

    # Clean family name for Google Workspace (remove spaces and special chars)
    clean_family_name = ''.join(c for c in family_name if c.isalpha() or c == '-').title()
    
    debug_logger.info(f"Clean family name: {clean_family_name}")
    
    # Build CAP custom schema
    cap_schema = {
        "CAPID": str(capid)
        # TODO: Uncomment once LastUpdated field is added to Google Workspace custom schema
        # "LastUpdated": datetime.utcnow().isoformat() + "Z"
    }
    
    # Add other fields if user_data is provided
    if user_data:
        # First_Name: ONLY if nickname was used (legal first name stored here)
        if user_data.get("NameFirst"):
            cap_schema["First_Name"] = user_data["NameFirst"]
        
        # Email: Contact email
        if user_data.get("Email"):
            cap_schema["Email"] = user_data["Email"]
        
        # Rank: Member rank
        if user_data.get("Rank"):
            cap_schema["Rank"] = user_data["Rank"]
        
        # Charter: Unit charter (e.g. NER-PA-XXX)
        if user_data.get("Charter"):
            cap_schema["Charter"] = user_data["Charter"]
    
    debug_logger.info(f"CAP schema to set: {cap_schema}")
    
    user_body = {
        "name": {
            "givenName": given_name,
            "familyName": clean_family_name
        },
        "password": password,
        "primaryEmail": email,
        "changePasswordAtNextLogin": True,
        "orgUnitPath": get_new_user_ou_path(),
        "customSchemas": {
            "CAP": cap_schema
        }
    }
    
    # Add secondary email if provided
    if secondary_email:
        user_body["emails"] = [
            {"address": secondary_email, "type": "work"}
        ]

    debug_logger.info(f"User body for Google API: {user_body}")
    
    try:
        log_google_api_call("users().insert", params=user_body)
        debug_logger.info("Calling Google API: users().insert")
        
        result = service.users().insert(body=user_body).execute()
        
        log_google_api_call("users().insert", params=user_body, result="SUCCESS")
        debug_logger.info(f"Google API returned: {result}")
        
        log_provisioning_success("Workspace user created", capid, email=email, password_set=bool(password))
        debug_logger.info(f"User {email} created successfully with password")
        invalidate_workspace_users_cache()  # new account - flush stale cache
        return password
    except Exception as e:
        log_google_api_call("users().insert", params=user_body, error=str(e))
        log_provisioning_error("Workspace user creation", capid, e, email=email)
        debug_logger.error(f"Failed to create user {email}: {e}")
        print(f"[ERROR] Failed to create user {email}: {e}")
        return None


def set_user_capid(primary_email, capid, contact_email=None, user_data=None):
    """
    Set the CAP.CAPID custom schema and secondary email for a user.
    """
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_error, log_provisioning_success, log_google_api_call
    
    debug_logger = get_debug_logger()
    
    debug_logger.info(f"=== SET_USER_CAPID STARTED ===")
    debug_logger.info(f"primary_email: {primary_email}")
    debug_logger.info(f"capid: {capid}")
    debug_logger.info(f"contact_email: {contact_email}")
    debug_logger.info(f"user_data: {user_data}")
    
    service = get_directory_service()

    # Get current user data
    log_provisioning_step("Getting current user data", capid=capid, primary_email=primary_email)
    try:
        user = service.users().get(
            userKey=primary_email,
            projection='full'
        ).execute()
        
        log_google_api_call("users().get", params={"userKey": primary_email, "projection": "full"}, result="SUCCESS")
        debug_logger.info(f"Current user data retrieved: {user}")
        
    except Exception as e:
        log_google_api_call("users().get", params={"userKey": primary_email, "projection": "full"}, error=str(e))
        log_provisioning_error("Getting user data", capid, e, primary_email=primary_email)
        return None

    # Check if CAPID is already set
    existing_capid = user.get('customSchemas', {}).get('CAP', {}).get('CAPID')
    debug_logger.info(f"Existing CAPID: {existing_capid}")
    
    if existing_capid and existing_capid != str(capid):
        log_provisioning_error("CAPID conflict", capid, f"Account already has different CAPID: {existing_capid}", primary_email=primary_email)
        return None

    # Prepare update body
    update_body = {}
    
    # Set CAP custom schema
    if not existing_capid:
        from datetime import datetime
        
        log_provisioning_step("Setting CAP custom schema", capid=capid, primary_email=primary_email)
        
        cap_schema = {
            "CAPID": str(capid)
            # TODO: Uncomment once LastUpdated field is added to Google Workspace custom schema
            # "LastUpdated": datetime.utcnow().isoformat() + "Z"
        }
        
        # Add other fields if user_data is provided
        if user_data:
            # First_Name: Only if nickname used (legal first name stored here)
            if user_data.get("NameFirst"):
                cap_schema["First_Name"] = user_data["NameFirst"]
            
            # Email: Contact email
            if user_data.get("Email"):
                cap_schema["Email"] = user_data["Email"]
            
            # Rank: Member rank
            if user_data.get("Rank"):
                cap_schema["Rank"] = user_data["Rank"]
            
            # Charter: Unit charter
            if user_data.get("Charter"):
                cap_schema["Charter"] = user_data["Charter"]
        
        update_body["customSchemas"] = {"CAP": cap_schema}
        debug_logger.info(f"CAP schema to set: {cap_schema}")

    # Set secondary email if contact_email is provided and not already set
    if contact_email:
        existing_emails = user.get('emails', [])
        has_contact_email = any(email.get('address') == contact_email for email in existing_emails)
        
        debug_logger.info(f"Existing emails: {existing_emails}")
        debug_logger.info(f"Has contact email: {has_contact_email}")
        
        if not has_contact_email:
            log_provisioning_step("Setting secondary email", capid=capid, contact_email=contact_email)
            
            # Add contact email as secondary email
            new_emails = existing_emails + [{"address": contact_email, "type": "work"}]
            update_body["emails"] = new_emails
            debug_logger.info(f"New emails list: {new_emails}")

    # Only update if there are changes
    if not update_body:
        log_provisioning_success("No updates needed", capid, primary_email=primary_email)
        return user

    debug_logger.info(f"Update body: {update_body}")
    
    try:
        log_google_api_call("users().update", params={"userKey": primary_email, "body": update_body})
        debug_logger.info("Calling Google API: users().update")
        
        result = service.users().update(
            userKey=primary_email,
            body=update_body
        ).execute()
        
        log_google_api_call("users().update", params={"userKey": primary_email, "body": update_body}, result="SUCCESS")
        debug_logger.info(f"Google API returned: {result}")
        
        log_provisioning_success("User updated successfully", capid, primary_email=primary_email, contact_email=contact_email)
        debug_logger.info("=== SET_USER_CAPID COMPLETED ===")
        
        return result
        
    except Exception as e:
        log_google_api_call("users().update", params={"userKey": primary_email, "body": update_body}, error=str(e))
        log_provisioning_error("Updating user", capid, e, primary_email=primary_email, contact_email=contact_email)
        debug_logger.error(f"Failed to update user {primary_email}: {e}")
        print(f"[WARN] Unable to set CAPID for {primary_email}: {e}")
        return None


def create_user_alias(primary_email, alias_email):
    """
    Create an alias for a user account.
    
    Args:
        primary_email: Primary email address of the user
        alias_email: Alias email to create
    
    Returns:
        bool: True if alias created successfully, False otherwise
    """
    from utils.debug_logger import get_debug_logger
    
    debug_logger = get_debug_logger()
    
    try:
        service = get_directory_service()
        
        alias_body = {
            "alias": alias_email
        }
        
        service.users().aliases().insert(
            userKey=primary_email,
            body=alias_body
        ).execute()
        
        debug_logger.info(f"[create_user_alias] Created alias {alias_email} for {primary_email}")
        return True
        
    except HttpError as e:
        if e.resp.status == 409:
            # Alias already exists
            debug_logger.info(f"[create_user_alias] Alias {alias_email} already exists")
            return True
        else:
            debug_logger.error(f"[create_user_alias] Failed to create alias {alias_email} for {primary_email}: {e}")
            return False
    except Exception as e:
        debug_logger.error(f"[create_user_alias] Unexpected error creating alias {alias_email}: {e}")
        return False


def set_default_send_as(primary_email, send_as_email, retries=3, retry_delay_seconds=2):
    """
    Set a user's default Gmail From address to an existing alias.

    Returns True on success, False on failure.
    """
    from utils.debug_logger import get_debug_logger

    debug_logger = get_debug_logger()
    service_file = os.getenv("SERVICE_ACCOUNT_FILE")

    if not service_file:
        debug_logger.warning("[set_default_send_as] SERVICE_ACCOUNT_FILE is not set")
        return False

    for attempt in range(1, retries + 1):
        try:
            creds = service_account.Credentials.from_service_account_file(
                service_file,
                scopes=_GMAIL_SENDAS_SCOPES,
            )
            delegated = creds.with_subject(primary_email)
            gmail = build("gmail", "v1", credentials=delegated)

            gmail.users().settings().sendAs().patch(
                userId="me",
                sendAsEmail=send_as_email,
                body={
                    "isDefault": True,
                    "treatAsAlias": True,
                },
            ).execute()

            debug_logger.info(
                f"[set_default_send_as] Set default send-as for {primary_email} to {send_as_email}"
            )
            return True

        except HttpError as e:
            debug_logger.warning(
                f"[set_default_send_as] Attempt {attempt}/{retries} failed for {primary_email} -> {send_as_email}: {e}"
            )
            if attempt < retries:
                _time.sleep(retry_delay_seconds)
        except Exception as e:
            debug_logger.warning(
                f"[set_default_send_as] Attempt {attempt}/{retries} unexpected error for {primary_email} -> {send_as_email}: {e}"
            )
            if attempt < retries:
                _time.sleep(retry_delay_seconds)

    return False


def reset_user_password(email_address):
    """
    Reset a user's password in Google Workspace and return the new password.
    """
    service = get_directory_service()
    if not service:
        return None
    
    # Generate new temporary password
    new_password = generate_temp_password()
    
    body = {
        "password": new_password,
        "changePasswordAtNextLogin": True
    }
    
    try:
        service.users().update(
            userKey=email_address,
            body=body
        ).execute()
        print(f"[reset_user_password] Successfully reset password for {email_address}")
        return new_password
    except HttpError as e:
        print(f"[ERROR] Failed to reset password for {email_address}: {e}")
        return None


def move_user_to_ou(email_address, org_unit_path):
    """
    Move a user to a different organizational unit in Google Workspace.
    
    Args:
        email_address: The primary email address of the user
        org_unit_path: The full OU path (e.g., "/PRIM Managed/{Wing} Members/SeniorMembers/Inactive")
    
    Returns:
        True if successful, False otherwise
    """
    from utils.debug_logger import get_debug_logger, log_google_api_call
    
    debug_logger = get_debug_logger()
    service = get_directory_service()
    
    debug_logger.info(f"=== MOVE_USER_TO_OU STARTED ===")
    debug_logger.info(f"email_address: {email_address}")
    debug_logger.info(f"org_unit_path: {org_unit_path}")
    
    try:
        # Get current user data to verify they exist
        user = service.users().get(
            userKey=email_address,
            projection='full'
        ).execute()
        
        current_ou = user.get('orgUnitPath', '/')
        debug_logger.info(f"Current OU: {current_ou}")
        
        # If already in the target OU, no need to move
        if current_ou == org_unit_path:
            debug_logger.info(f"User {email_address} already in target OU {org_unit_path}")
            return True
        
        # Update the user's orgUnitPath
        update_body = {
            "orgUnitPath": org_unit_path
        }
        
        # Update Charter field in custom schema during OU moves
        from datetime import datetime
        
        cap_schema = user.get("customSchemas", {}).get("CAP", {})
        capid = cap_schema.get("CAPID", "")
        current_charter = cap_schema.get("Charter", "")
        
        if capid:
            # TODO: Uncomment once LastUpdated field is added to Google Workspace custom schema
            # schema_updates = {
            #     "LastUpdated": datetime.utcnow().isoformat() + "Z"
            # }
            schema_updates = {}
            
            # Determine if moving to or from Inactive
            is_moving_to_inactive = "Inactive" in org_unit_path and "Inactive" not in current_ou
            is_moving_from_inactive = "Inactive" in current_ou and "Inactive" not in org_unit_path
            
            # When moving TO Inactive: preserve Charter (shows where they were before)
            if is_moving_to_inactive and current_charter:
                schema_updates["Charter"] = current_charter
                debug_logger.info(f"Preserving Charter '{current_charter}' when moving to Inactive")
            
            # When moving FROM Inactive: update Charter from CAPWATCH
            elif is_moving_from_inactive:
                try:
                    from data.sync import load_capwatch_data
                    import os as import_os
                    
                    cap_dir = import_os.getenv("CAPWATCH_DIR", import_os.getcwd())
                    members, _ = load_capwatch_data(cap_dir)
                    
                    for member in members:
                        if str(member.get("CAPID")) == str(capid):
                            new_charter = member.get("Unit", "").strip()
                            if new_charter and new_charter != "000":
                                schema_updates["Charter"] = new_charter
                                debug_logger.info(f"Updating Charter to '{new_charter}' from CAPWATCH")
                            break
                except Exception as charter_error:
                    debug_logger.warning(f"Could not update Charter from CAPWATCH: {charter_error}")
            
            # Apply schema updates
            if schema_updates:
                if "customSchemas" not in update_body:
                    update_body["customSchemas"] = {}
                update_body["customSchemas"]["CAP"] = {**cap_schema, **schema_updates}
        
        log_google_api_call("users().update", params={"userKey": email_address, "body": update_body})
        debug_logger.info(f"Calling Google API: users().update to move to {org_unit_path}")
        
        result = service.users().update(
            userKey=email_address,
            body=update_body
        ).execute()
        
        log_google_api_call("users().update", params={"userKey": email_address, "body": update_body}, result="SUCCESS")
        debug_logger.info(f"User {email_address} successfully moved from {current_ou} to {org_unit_path}")
        print(f"[move_user_to_ou] Successfully moved {email_address} from {current_ou} to {org_unit_path}")
        
        return True
        
    except HttpError as e:
        log_google_api_call("users().update", params={"userKey": email_address, "org_unit_path": org_unit_path}, error=str(e))
        debug_logger.error(f"Failed to move user {email_address} to {org_unit_path}: {e}")
        print(f"[ERROR] Failed to move user {email_address} to {org_unit_path}: {e}")
        return False
    except Exception as e:
        debug_logger.error(f"Unexpected error moving user {email_address}: {e}")
        print(f"[ERROR] Unexpected error moving user {email_address}: {e}")
        return False

def clear_user_capid(email_address, reason=""):
    """
    Clear the CAPID from a user's custom schema.
    Used when suspending accounts for name changes to avoid confusion.
    
    Args:
        email_address: The user's workspace email
        reason: Reason for clearing CAPID (for logging)
    
    Returns:
        bool: True if successful, False otherwise
    """
    from utils.debug_logger import get_debug_logger, log_google_api_call
    debug_logger = get_debug_logger()
    
    try:
        service = get_directory_service()
        
        # Update user to remove CAPID from custom schema
        update_body = {
            "customSchemas": {
                "CAP": {
                    "CAPID": None  # This removes the CAPID field
                }
            }
        }
        
        log_google_api_call("users().update", params={"userKey": email_address, "action": "clear_capid"})
        debug_logger.info(f"Clearing CAPID for {email_address}. Reason: {reason}")
        
        service.users().update(
            userKey=email_address,
            body=update_body
        ).execute()
        
        log_google_api_call("users().update", params={"userKey": email_address, "action": "clear_capid"}, result="SUCCESS")
        debug_logger.info(f"Successfully cleared CAPID for {email_address}")
        print(f"[clear_user_capid] Successfully cleared CAPID for {email_address}")
        
        return True
        
    except Exception as e:
        log_google_api_call("users().update", params={"userKey": email_address, "action": "clear_capid"}, error=str(e))
        debug_logger.error(f"Failed to clear CAPID for {email_address}: {e}")
        print(f"[ERROR] Failed to clear CAPID for {email_address}: {e}")
        return False

def suspend_user(email_address, reason=""):
    """
    Suspend a Google Workspace user account.
    Used for name change scenarios to preserve data while account is being reprovisioned.
    
    Args:
        email_address: The user's workspace email
        reason: Reason for suspension (for logging)
    
    Returns:
        bool: True if successful, False otherwise
    """
    from utils.debug_logger import get_debug_logger, log_google_api_call
    debug_logger = get_debug_logger()
    
    try:
        service = get_directory_service()
        
        # First check if user is already suspended
        user = service.users().get(userKey=email_address).execute()
        if user.get('suspended', False):
            debug_logger.info(f"User {email_address} is already suspended")
            print(f"[suspend_user] User {email_address} is already suspended")
            return True
        
        # Suspend the user
        update_body = {
            "suspended": True
        }
        
        log_google_api_call("users().update", params={"userKey": email_address, "action": "suspend"})
        debug_logger.info(f"Suspending {email_address}. Reason: {reason}")
        
        service.users().update(
            userKey=email_address,
            body=update_body
        ).execute()
        
        log_google_api_call("users().update", params={"userKey": email_address, "action": "suspend"}, result="SUCCESS")
        debug_logger.info(f"Successfully suspended {email_address}")
        print(f"[suspend_user] Successfully suspended {email_address}")
        
        return True
        
    except Exception as e:
        log_google_api_call("users().update", params={"userKey": email_address, "action": "suspend"}, error=str(e))
        debug_logger.error(f"Failed to suspend {email_address}: {e}")
        print(f"[ERROR] Failed to suspend {email_address}: {e}")
        return False

def unsuspend_user(email_address, reason=""):
    """
    Unsuspend a Google Workspace user account.
    Used when reverting moves from Deceased/Retired OUs.
    
    Args:
        email_address: The user's workspace email
        reason: Reason for unsuspension (for logging)
    
    Returns:
        bool: True if successful, False otherwise
    """
    from utils.debug_logger import get_debug_logger, log_google_api_call
    debug_logger = get_debug_logger()
    
    try:
        service = get_directory_service()
        
        # First check if user is already active (not suspended)
        user = service.users().get(userKey=email_address).execute()
        if not user.get('suspended', False):
            debug_logger.info(f"User {email_address} is already active (not suspended)")
            print(f"[unsuspend_user] User {email_address} is already active")
            return True
        
        # Unsuspend the user
        update_body = {
            "suspended": False
        }
        
        log_google_api_call("users().update", params={"userKey": email_address, "action": "unsuspend"})
        debug_logger.info(f"Unsuspending {email_address}. Reason: {reason}")
        
        service.users().update(
            userKey=email_address,
            body=update_body
        ).execute()
        
        log_google_api_call("users().update", params={"userKey": email_address, "action": "unsuspend"}, result="SUCCESS")
        debug_logger.info(f"Successfully unsuspended {email_address}")
        print(f"[unsuspend_user] Successfully unsuspended {email_address}")
        
        return True
        
    except Exception as e:
        log_google_api_call("users().update", params={"userKey": email_address, "action": "unsuspend"}, error=str(e))
        debug_logger.error(f"Failed to unsuspend {email_address}: {e}")
        print(f"[ERROR] Failed to unsuspend {email_address}: {e}")
        return False

def get_user_ou_path(email_address):
    """
    Get the current organizational unit path for a user.
    
    Args:
        email_address: The user's workspace email
    
    Returns:
        str: The full OU path (e.g., "/PRIM Managed/{Wing} Members/SeniorMembers/Inactive/Deceased")
             Returns "/" if user is in root OU or on error
    """
    from utils.debug_logger import get_debug_logger
    debug_logger = get_debug_logger()
    
    try:
        service = get_directory_service()
        user = service.users().get(userKey=email_address, projection='basic').execute()
        ou_path = user.get('orgUnitPath', '/')
        debug_logger.info(f"[get_user_ou_path] {email_address} is in OU: {ou_path}")
        return ou_path
    except Exception as e:
        debug_logger.error(f"Failed to get OU path for {email_address}: {e}")
        print(f"[ERROR] Failed to get OU path for {email_address}: {e}")
        return "/"

def get_ou_leaf_name(ou_path):
    """
    Extract the leaf (last segment) name from an OU path.
    
    Args:
        ou_path: Full OU path (e.g., "/PRIM Managed/{Wing} Members/SeniorMembers/Inactive/Deceased")
    
    Returns:
        str: The leaf name (e.g., "Deceased") or "Root" if path is "/"
    
    Examples:
        ".../SeniorMembers/Inactive" -> "Inactive"
        ".../SeniorMembers/Inactive/Deceased" -> "Deceased"
        "/" -> "Root"
    """
    if not ou_path or ou_path == "/":
        return "Root"
    
    # Remove trailing slash if present
    ou_path = ou_path.rstrip('/')
    
    # Split and get last segment
    parts = ou_path.split('/')
    return parts[-1] if parts else "Root"

def create_alias_for_name_change(primary_email, new_last_name, nickname=None, rank=None):
    """
    Handle name change for a logged-in user by creating alias and updating names.
    
    This function:
    1. Creates new alias based on new last name (e.g., jdoe@capwatch.cap.gov)
    2. Handles conflicts by incrementing (jdoe2, jdoe3, etc.)
    3. Sets new alias as primary send-as address
    4. Updates familyName in Google Workspace
    5. Preserves givenName with nickname if provided
    6. Keeps old email as alias (so old emails still work)
    
    Args:
        primary_email: Current primary email (e.g., jsmith@capwatch.cap.gov)
        new_last_name: New last name from CAPWATCH
        nickname: User's nickname (if any) to preserve in givenName
        rank: User's rank to include in givenName
    
    Returns:
        dict: Result with success status, new_alias, and details
    """
    from utils.debug_logger import get_debug_logger, log_google_api_call
    import re
    debug_logger = get_debug_logger()
    
    try:
        service = get_directory_service()
        from utils.env_config import get_workspace_domain
        domain = get_workspace_domain()
        
        # Get current user data
        user = service.users().get(userKey=primary_email, projection='full').execute()
        current_given_name = user.get('name', {}).get('givenName', '')
        current_family_name = user.get('name', {}).get('familyName', '')
        
        # Extract first initial from primary email
        username = primary_email.split('@')[0]
        first_initial = username[0].lower()
        
        # Normalize new last name
        new_last_normalized = re.sub(r'[^a-z]', '', new_last_name.lower())
        
        # Generate new alias (check for conflicts)
        base_alias = f"{first_initial}{new_last_normalized}"
        new_alias = f"{base_alias}@{domain}"
        counter = 2
        
        # Get all existing users to check for conflicts
        all_users = get_workspace_users()
        existing_emails = {u.get('primaryEmail', '').lower() for u in all_users}
        
        # Also check existing aliases
        for u in all_users:
            aliases = u.get('aliases', [])
            for alias in aliases:
                existing_emails.add(alias.lower())
        
        while new_alias.lower() in existing_emails:
            new_alias = f"{base_alias}{counter}@{domain}"
            counter += 1
        
        debug_logger.info(f"Creating alias {new_alias} for {primary_email}")
        print(f"[create_alias_for_name_change] Creating alias: {new_alias}")
        
        # Step 1: Add new alias
        try:
            service.users().aliases().insert(
                userKey=primary_email,
                body={'alias': new_alias}
            ).execute()
            debug_logger.info(f"Successfully created alias {new_alias}")
            print(f"[create_alias_for_name_change] ✓ Alias created: {new_alias}")
        except Exception as alias_error:
            debug_logger.error(f"Failed to create alias: {alias_error}")
            return {
                "success": False,
                "error": f"Failed to create alias: {str(alias_error)}"
            }
        
        # Step 2: Update familyName (and givenName with nickname if provided)
        update_body = {
            "name": {
                "familyName": new_last_name
            }
        }
        
        # Preserve givenName with nickname/rank if provided
        if nickname and rank:
            update_body["name"]["givenName"] = f"{rank} {nickname}".strip()
        elif nickname:
            update_body["name"]["givenName"] = nickname
        elif rank:
            # Extract first name from current givenName (remove rank prefix if exists)
            first_name_only = current_given_name
            for r in ["Capt", "Lt", "Maj", "Col", "2d Lt", "1st Lt", "Gen", "SM"]:
                if current_given_name.startswith(r):
                    first_name_only = current_given_name[len(r):].strip()
                    break
            update_body["name"]["givenName"] = f"{rank} {first_name_only}".strip()
        # else: keep current givenName
        
        try:
            service.users().update(
                userKey=primary_email,
                body=update_body
            ).execute()
            debug_logger.info(f"Successfully updated name for {primary_email}")
            print(f"[create_alias_for_name_change] ✓ Updated familyName to: {new_last_name}")
        except Exception as update_error:
            debug_logger.error(f"Failed to update name: {update_error}")
            return {
                "success": False,
                "error": f"Failed to update name: {str(update_error)}",
                "new_alias": new_alias,
                "alias_created": True
            }
        
        # Step 3: Set new alias as primary send-as
        try:
            service.users().settings().sendAs().update(
                userId=primary_email,
                sendAsEmail=new_alias,
                body={
                    'sendAsEmail': new_alias,
                    'displayName': user.get('name', {}).get('fullName', ''),
                    'replyToAddress': new_alias,
                    'isPrimary': True
                }
            ).execute()
            debug_logger.info(f"Successfully set {new_alias} as primary send-as")
            print(f"[create_alias_for_name_change] ✓ Set {new_alias} as primary send-as")
        except Exception as sendas_error:
            # This might fail if sendAs doesn't exist yet, try creating it
            try:
                service.users().settings().sendAs().create(
                    userId=primary_email,
                    body={
                        'sendAsEmail': new_alias,
                        'displayName': user.get('name', {}).get('fullName', ''),
                        'replyToAddress': new_alias
                    }
                ).execute()
                debug_logger.info(f"Created send-as for {new_alias}")
            except Exception as create_sendas_error:
                debug_logger.warning(f"Could not set send-as: {create_sendas_error}")
        
        return {
            "success": True,
            "new_alias": new_alias,
            "old_email": primary_email,
            "new_family_name": new_last_name,
            "alias_created": True,
            "name_updated": True,
            "sendas_updated": True
        }
        
    except Exception as e:
        debug_logger.error(f"Error in create_alias_for_name_change: {e}")
        print(f"[ERROR] create_alias_for_name_change failed: {e}")
        return {
            "success": False,
            "error": str(e)
        }
