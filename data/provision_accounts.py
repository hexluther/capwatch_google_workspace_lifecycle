# data/provision_accounts.py

import os
from datetime import datetime
from flask import current_app

from googleapiclient.errors import HttpError

from utils.db import get_db
from utils.google_workspace import get_directory_service, create_workspace_user
from utils.capwatch import RANK_MAP, load_capwatch_data
from collections import defaultdict


def _get_existing_credentials(capid):
    """Get existing workspace credentials from MongoDB"""
    from utils.secrets_crypto import decrypt_secret
    db = get_db()
    user = db.pending_members.find_one(
        {"CAPID": capid, "workspace_email": {"$exists": True}}, 
        {"workspace_email": 1, "workspace_password": 1, "contact_email": 1}
    )
    if user:
        return {
            "email": user.get("workspace_email"),
            "Password": decrypt_secret(user.get("workspace_password", "")),
            "contact_email": user.get("contact_email")
        }
    return None

def _save_credentials(capid, email, password, contact_email, user_data):
    """Save workspace credentials to MongoDB"""
    from utils.secrets_crypto import encrypt_secret
    db = get_db()
    update_data = {
        "workspace_email": email,
        "workspace_password": encrypt_secret(password),
        "contact_email": contact_email,
        "workspace_created_at": datetime.utcnow(),
        "status": "PENDING_LOGIN",
        "provisioned_at": datetime.utcnow()
    }
    
    # Add user data if provided
    if user_data:
        if user_data.get("NameFirst"):
            update_data["NameFirst"] = user_data["NameFirst"]
        if user_data.get("NameLast"):
            update_data["NameLast"] = user_data["NameLast"]
        if user_data.get("Rank"):
            update_data["Rank"] = user_data["Rank"]
        if user_data.get("Unit"):
            update_data["Unit"] = user_data["Unit"]
    
    db.pending_members.update_one(
        {"CAPID": capid},
        {"$set": update_data}
    )
    
    return {
        "CAPID": capid,
        "Email": email,
        "Password": password,
        "contact_email": contact_email,
        **user_data
    }


def _user_exists_for_capid(email, capid):
    """Check if a user exists in Google Workspace for this specific CAPID."""
    try:
        service = get_directory_service()
        user = service.users().get(userKey=email, projection="full").execute()
        
        # Check if this user has the same CAPID in custom schema
        existing_capid = (
            user.get("customSchemas", {})
                .get("CAP", {})
                .get("CAPID")
        )
        
        # If same CAPID, it's the same person (duplicate)
        # If different/no CAPID, it's a different person (name collision)
        return existing_capid == str(capid)
        
    except HttpError as e:
        if e.resp.status == 404:
            return False  # Email doesn't exist
        raise  # Re-raise other errors


def _build_email_lookup():
    """Build email lookup from CAPWATCH data."""
    cap_dir = os.getenv("CAPWATCH_DIR", os.getcwd())
    _, contacts = load_capwatch_data(cap_dir)
    
    email_map = defaultdict(list)
    for c in contacts:
        if c.get("Type", "").upper() == "EMAIL" and c.get("Priority", "").upper() in ("PRIMARY", "SECONDARY"):
            cid = c.get("CAPID")
            addr = c.get("Contact", "").strip().lower()
            email_map[cid].append(addr)
    
    return email_map


def provision_accounts(target_capids=None):
    """
    Provision users in MongoDB with status 'TOS_ACCEPTED'.
    If target_capids is provided, only those CAPIDs are attempted.
    Returns list of newly provisioned user dicts.
    """
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_error, log_provisioning_success, log_database_operation, log_google_api_call
    from utils.admin_logging import log_failed_operation
    from utils.email_generation import get_username_method
    
    debug_logger = get_debug_logger()
    
    debug_logger.info(f"=== PROVISION_ACCOUNTS STARTED ===")
    debug_logger.info(f"TARGET_CAPIDS: {target_capids}")
    
    current_app.logger.info(f"[provision_accounts] ENTER (target_capids={target_capids})")
    db = get_db()
    
    log_provisioning_step("Getting Google Directory Service", total_capids=len(target_capids) if target_capids else "ALL")
    try:
        service = get_directory_service()
        debug_logger.info("Google Directory Service obtained successfully")
    except Exception as e:
        log_provisioning_error("Google Directory Service", "ALL", e)
        raise

    # Load our audit of already provisioned users
    # No need to load JSON - using MongoDB only
    current_app.logger.debug(f"[provision_accounts] Using MongoDB for credential storage")

    # Track local-parts already taken from MongoDB
    existing_users = list(db.pending_members.find(
        {"workspace_email": {"$exists": True}}, 
        {"workspace_email": 1}
    ))
    taken = {user["workspace_email"].split("@")[0] for user in existing_users if user.get("workspace_email")}
    current_app.logger.debug(f"[provision_accounts] Taken locals from MongoDB: {taken}")
    
    # Build email lookup for contact emails
    email_lookup = _build_email_lookup()

    new_provisioned = []

    # Fetch all PROVISIONING_IN_PROGRESS users (they were TOS_ACCEPTED but claimed for provisioning)
    debug_logger.info("=== SEARCHING FOR PROVISIONING_IN_PROGRESS USERS ===")
    debug_logger.info(f"Database: {db.name}")
    debug_logger.info(f"Collection: pending_members")
    
    query = {"status": "PROVISIONING_IN_PROGRESS"}
    debug_logger.info(f"Query: {query}")
    
    tos_users = list(db.pending_members.find(query, {"_id": 0}))
    
    debug_logger.info(f"Found {len(tos_users)} PROVISIONING_IN_PROGRESS users")
    if len(tos_users) > 0:
        debug_logger.info(f"Users found: {[u['CAPID'] for u in tos_users]}")
        for user in tos_users:
            debug_logger.info(f"User {user['CAPID']} details: {user}")
    else:
        debug_logger.warning("NO PROVISIONING_IN_PROGRESS USERS FOUND!")
        debug_logger.info("Checking what users DO exist in pending_members...")
        
        # Check what statuses actually exist
        all_users = list(db.pending_members.find({}, {"CAPID": 1, "status": 1}))
        debug_logger.info(f"Total users in pending_members: {len(all_users)}")
        
        status_counts = {}
        for user in all_users:
            status = user.get("status", "NO_STATUS")
            status_counts[status] = status_counts.get(status, 0) + 1
        
        debug_logger.info(f"Status distribution: {status_counts}")
        
        # Show a few examples of each status
        for status, count in status_counts.items():
            examples = list(db.pending_members.find({"status": status}, {"CAPID": 1, "status": 1}).limit(3))
            debug_logger.info(f"Examples of {status}: {examples}")
    
    current_app.logger.info(f"[provision_accounts] Found {len(tos_users)} PROVISIONING_IN_PROGRESS users")

    debug_logger.info(f"=== STARTING USER PROCESSING LOOP ===")
    debug_logger.info(f"Total users to process: {len(tos_users)}")
    debug_logger.info(f"Target CAPIDs filter: {target_capids}")
    
    for i, u in enumerate(tos_users):
        capid = u["CAPID"]
        debug_logger.info(f"=== PROCESSING USER {i+1}/{len(tos_users)}: CAPID {capid} ===")
        debug_logger.info(f"Full user data: {u}")
        
        if target_capids is not None:
            debug_logger.info(f"Checking target_capids filter: {capid} in {target_capids} = {capid in target_capids}")
            if capid not in target_capids:
                debug_logger.info(f"Skipping {capid}: not in target_capids")
                current_app.logger.debug(f"[provision_accounts] Skipping {capid}: not in target_capids")
                continue
        else:
            debug_logger.info(f"No target_capids filter - processing all users")

        debug_logger.info(f"Processing CAPID={capid}")
        current_app.logger.info(f"[provision_accounts] Processing CAPID={capid}")
        
        first = u.get("NameFirst", "").strip()
        last  = u.get("NameLast", "").strip()
        
        debug_logger.info(f"Name data - First: '{first}', Last: '{last}'")
        
        if not first or not last:
            log_provisioning_error("Name validation", capid, "Missing first or last name", first=first, last=last)
            current_app.logger.warning(f"[provision_accounts] Skipping {capid}: missing first or last name")
            continue

        # Get middle name
        middle = u.get("NameMiddle", "").strip()
        
        # Generate primary email using dual-mode system
        from utils.email_generation import generate_primary_email, generate_aliases
        
        log_provisioning_step("Generating primary email", capid=capid, first=first, last=last, middle=middle)
        debug_logger.info(f"Using email generation system for CAPID {capid}")
        
        try:
            # Cadets provisioned via WGCC Add Cadet may have a specific domain stored
            domain_override = u.get("selected_domain") or None
            email_addr, local = generate_primary_email(capid, first, middle, last, taken, domain_override=domain_override)
            taken.add(local)
            debug_logger.info(f"Generated primary email: {email_addr}")
            current_app.logger.debug(f"[provision_accounts] Chosen email_addr={email_addr}")
        except Exception as email_gen_error:
            log_provisioning_error("Email generation", capid, email_gen_error, first=first, last=last)
            current_app.logger.error(f"[provision_accounts] Failed to generate email for CAPID {capid}: {email_gen_error}")
            continue

        # Prepare display name - use nickname if provided, otherwise first name
        from utils.nickname_validation import get_display_name

        rank        = RANK_MAP.get(u.get("Rank", ""), u.get("Rank", ""))
        nickname    = u.get("Nickname", "").strip() or None  # Convert empty string to None
        is_chaplain = bool(u.get("is_chaplain", False))

        # Get display name and determine if we need to store legal first name
        given_name, legal_first_for_schema = get_display_name(first, nickname, rank, is_chaplain=is_chaplain)
        family_name = last
        
        # Determine charter from Unit
        unit = u.get("Unit", "").strip()
        charter = unit if unit else None
        
        # Get contact email for secondary email
        contact_email = u.get("Email") or u.get("email")
        if not contact_email:
            candidates = email_lookup.get(capid, [])
            if candidates:
                contact_email = candidates[0]

        # Check if account already exists for this CAPID
        password = None
        log_provisioning_step("Checking if account exists", capid=capid, email_addr=email_addr)
        
        debug_logger.info(f"=== GOOGLE API ACCOUNT CHECK STARTED ===")
        debug_logger.info(f"Email to check: {email_addr}")
        debug_logger.info(f"Google Directory Service: {service}")
        
        try:
            debug_logger.info(f"Calling Google API: users().get(userKey={email_addr}, projection='full')")
            debug_logger.info(f"API call parameters: userKey={email_addr}, projection=full")
            
            user = service.users().get(userKey=email_addr, projection="full").execute()
            
            log_google_api_call("users().get", params={"userKey": email_addr, "projection": "full"}, result="SUCCESS")
            debug_logger.info(f"Google API returned user data: {user}")
            debug_logger.info(f"User ID: {user.get('id')}")
            debug_logger.info(f"Primary Email: {user.get('primaryEmail')}")
            debug_logger.info(f"Name: {user.get('name')}")
            debug_logger.info(f"Custom Schemas: {user.get('customSchemas')}")
            debug_logger.info(f"Emails: {user.get('emails')}")
            debug_logger.info(f"Creation Time: {user.get('creationTime')}")
            debug_logger.info(f"Last Login: {user.get('lastLoginTime')}")
            
            # Account exists - check if it's for the same CAPID
            debug_logger.info(f"=== CAPID EXTRACTION STARTED ===")
            debug_logger.info(f"Current user CAPID: {capid} (type: {type(capid)})")
            
            custom_schemas = user.get("customSchemas", {})
            debug_logger.info(f"Custom Schemas: {custom_schemas}")
            
            cap_schema = custom_schemas.get("CAP", {})
            debug_logger.info(f"CAP Schema: {cap_schema}")
            
            existing_capid = cap_schema.get("CAPID")
            debug_logger.info(f"Existing account CAPID: {existing_capid} (type: {type(existing_capid)})")
            
            debug_logger.info(f"=== CAPID COMPARISON ===")
            debug_logger.info(f"Current CAPID: {capid}")
            debug_logger.info(f"Existing CAPID: {existing_capid}")
            debug_logger.info(f"Are they equal? {str(capid) == str(existing_capid)}")
            debug_logger.info(f"Is existing CAPID None? {existing_capid is None}")
            
            if existing_capid == str(capid):
                # Same person - reuse existing password from MongoDB
                current_app.logger.info(f"[provision_accounts] Account {email_addr} already exists for CAPID {capid}")
                existing_creds = _get_existing_credentials(capid)
                password = existing_creds.get("Password") if existing_creds else None
                if not password:
                    current_app.logger.warning(f"[provision_accounts] No stored password for existing account {capid}")
                    continue
            elif existing_capid is None:
                # Account exists but has no CAPID - set the CAPID on the existing account
                user_name = user.get("name", {})
                existing_given = user_name.get("givenName", "")
                existing_family = user_name.get("familyName", "")
                
                log_provisioning_step("Setting CAPID on existing account", capid=capid, email_addr=email_addr, existing_user=f"{existing_given} {existing_family}")
                current_app.logger.info(f"[provision_accounts] Account {email_addr} exists without CAPID - setting CAPID {capid}")
                current_app.logger.info(f"[provision_accounts] Existing account: {existing_given} {existing_family}")
                current_app.logger.info(f"[provision_accounts] Current member: {given_name} {family_name} (CAPID {capid})")
                
                try:
                    # Set the CAPID and contact email on the existing account
                    from utils.google_workspace import set_user_capid
                    
                    # Get contact email
                    contact_email = u.get("Email") or u.get("email")
                    if not contact_email:
                        candidates = email_lookup.get(capid, [])
                        if candidates:
                            contact_email = candidates[0]
                    
                    # Prepare user data for CAP schema
                    user_data_for_schema = {
                        "NameFirst": legal_first_for_schema,  # Only if nickname used
                        "Email": contact_email,
                        "Rank": rank,
                        "Charter": charter
                    }
                    
                    set_user_capid(email_addr, capid, contact_email, user_data_for_schema)
                    
                    log_provisioning_success("CAPID and contact email set on existing account", capid, email_addr=email_addr, contact_email=contact_email)
                    current_app.logger.info(f"[provision_accounts] Successfully set CAPID {capid} and contact email on existing account {email_addr}")
                    
                    # Get existing credentials from MongoDB
                    existing_creds = _get_existing_credentials(capid)
                    password = existing_creds.get("Password") if existing_creds else None
                    
                    if not password:
                        # Account exists but no stored password - reset password via Google Workspace API
                        log_provisioning_step("Resetting password for existing account", capid=capid, email_addr=email_addr)
                        current_app.logger.info(f"[provision_accounts] No stored password for existing account {capid} - resetting password via Google Workspace")
                        
                        try:
                            from utils.google_workspace import reset_user_password
                            password = reset_user_password(email_addr)
                            
                            if password:
                                log_provisioning_success("Password reset for existing account", capid, email_addr=email_addr)
                                current_app.logger.info(f"[provision_accounts] Successfully reset password for existing account {email_addr}")
                            else:
                                log_provisioning_error("Password reset", capid, "Google API returned no password", email_addr=email_addr)
                                current_app.logger.error(f"[provision_accounts] Failed to reset password for existing account {email_addr} - API returned no password")
                                error_msg = f"Step 4 (Password Reset): Failed to reset password for existing account {email_addr} (CAPID {capid}) - Google API returned no password"
                                log_failed_operation("system", "provision_account", error_msg)
                                db.pending_members.update_one(
                                    {"CAPID": capid},
                                    {"$set": {
                                        "status": "PROVISION_FAILED",
                                        "last_error": "Failed to reset password for existing account"
                                    }}
                                )
                                continue
                        except Exception as reset_error:
                            log_provisioning_error("Password reset", capid, reset_error, email_addr=email_addr)
                            current_app.logger.error(f"[provision_accounts] Failed to reset password for existing account {email_addr}: {reset_error}", exc_info=reset_error)
                            error_msg = f"Step 4 (Password Reset): Failed to reset password for existing account {email_addr} (CAPID {capid}) - {str(reset_error)}"
                            log_failed_operation("system", "provision_account", error_msg)
                            db.pending_members.update_one(
                                {"CAPID": capid},
                                {"$set": {
                                    "status": "PROVISION_FAILED",
                                    "last_error": f"Failed to reset password: {str(reset_error)}"
                                }}
                            )
                            continue
                        
                except Exception as e:
                    log_provisioning_error("Setting CAPID on existing account", capid, e, email_addr=email_addr)
                    current_app.logger.error(f"[provision_accounts] Failed to set CAPID {capid} on account {email_addr}: {e}")
                    error_msg = f"Step 3 (Set CAPID on Existing Account): Failed to set CAPID {capid} on existing account {email_addr} - {str(e)}"
                    log_failed_operation("system", "provision_account", error_msg)
                    
                    # Set status to require manual admin review
                    db.pending_members.update_one(
                        {"CAPID": capid},
                        {"$set": {
                            "status": "MANUAL_REVIEW_NEEDED",
                            "last_error": f"Failed to set CAPID on existing account {email_addr}: {str(e)}"
                        }}
                    )
                    log_database_operation(
                        "update_one", "pending_members",
                        query={"CAPID": capid},
                        update={"$set": {"status": "MANUAL_REVIEW_NEEDED"}}
                    )
                    current_app.logger.info(f"[provision_accounts] Updated CAPID {capid} status to MANUAL_REVIEW_NEEDED due to CAPID setting failure")
                    continue
            else:
                # Different CAPID - collision with another member
                current_app.logger.error(f"[provision_accounts] Email {email_addr} exists but for different CAPID {existing_capid}")
                error_msg = f"Step 2 (Account Check): Email collision - {email_addr} already exists for CAPID {existing_capid} (attempted to provision for CAPID {capid})"
                log_failed_operation("system", "provision_account", error_msg)
                # Update status to PROVISION_FAILED
                db.pending_members.update_one(
                    {"CAPID": capid},
                    {"$set": {
                        "status": "PROVISION_FAILED",
                        "last_error": f"Email collision: {email_addr} already exists for CAPID {existing_capid}"
                    }}
                )
                current_app.logger.info(f"[provision_accounts] Updated CAPID {capid} status to PROVISION_FAILED due to CAPID collision")
                continue
                
        except HttpError as e:
            debug_logger.info(f"Google API HttpError: status={e.resp.status}, reason={e.reason}")
            
            if e.resp.status == 404:  # user not found - create new account
                log_provisioning_step("Creating new user account", capid=capid, email_addr=email_addr, given_name=given_name, family_name=family_name)
                current_app.logger.info(f"[provision_accounts] Creating new user {email_addr}")
                
                try:
                    # Prepare user data for CAP schema
                    user_data_for_schema = {
                        "NameFirst": legal_first_for_schema,  # Only if nickname used, otherwise None
                        "Email": contact_email,
                        "Rank": rank,
                        "Charter": charter
                    }
                    
                    debug_logger.info(f"Calling create_workspace_user with params: given_name={given_name}, family_name={family_name}, email={email_addr}, capid={capid}, secondary_email={contact_email}, user_data={user_data_for_schema}")
                    
                    password = create_workspace_user(
                        given_name=given_name,
                        family_name=family_name,
                        email=email_addr,
                        capid=capid,
                        secondary_email=contact_email,
                        user_data=user_data_for_schema
                    )
                    
                    debug_logger.info(f"create_workspace_user returned password: {'[SET]' if password else '[NOT SET]'}")
                    log_provisioning_success("User account created", capid, email_addr=email_addr, password_set=bool(password))
                    
                    # Create aliases for the account
                    if password:  # Only if account creation succeeded
                        log_provisioning_step("Creating aliases", capid=capid, email_addr=email_addr)
                        
                        from utils.email_generation import generate_aliases
                        from utils.google_workspace import create_user_alias, set_default_send_as
                        
                        aliases_to_create = generate_aliases(capid, first, middle, last, email_addr)
                        debug_logger.info(f"Aliases to create for {email_addr}: {aliases_to_create}")
                        
                        for alias in aliases_to_create:
                            if create_user_alias(email_addr, alias):
                                debug_logger.info(f"Created alias {alias} for {email_addr}")
                            else:
                                debug_logger.warning(f"Failed to create alias {alias} for {email_addr}")
                        
                        if aliases_to_create:
                            log_provisioning_success("Aliases created", capid, aliases=aliases_to_create)

                        # CAPID mode: keep CAPID primary for identity, but default sender should be name alias.
                        if aliases_to_create and get_username_method() == "CAPID":
                            preferred_alias = aliases_to_create[0]
                            if set_default_send_as(email_addr, preferred_alias):
                                debug_logger.info(
                                    f"Default send-as set to {preferred_alias} for {email_addr}"
                                )
                            else:
                                debug_logger.warning(
                                    f"Could not set default send-as to {preferred_alias} for {email_addr}"
                                )
                    
                    current_app.logger.info(f"[provision_accounts] Created {email_addr}, password={'*'*8 if password else None}")
                except Exception as ce:
                    log_provisioning_error("User account creation", capid, ce, email_addr=email_addr)
                    current_app.logger.error(f"[provision_accounts] Creation failed for {capid}: {ce}", exc_info=ce)
                    error_msg = f"Step 5 (Create User Account): Failed to create Google Workspace account {email_addr} for CAPID {capid} - {str(ce)}"
                    log_failed_operation("system", "provision_account", error_msg)
                    
                    # Update status to PROVISION_FAILED
                    error_update = {
                        "status": "PROVISION_FAILED",
                        "last_error": f"Account creation failed: {str(ce)}"
                    }
                    
                    db.pending_members.update_one(
                        {"CAPID": capid},
                        {"$set": error_update}
                    )
                    
                    log_database_operation(
                        "update_one", "pending_members",
                        query={"CAPID": capid},
                        update={"$set": error_update}
                    )
                    
                    current_app.logger.info(f"[provision_accounts] Updated CAPID {capid} status to PROVISION_FAILED due to creation error")
                    continue
            else:
                current_app.logger.error(f"[provision_accounts] Error checking {email_addr}: {e}", exc_info=e)
                error_msg = f"Step 2 (Account Check): Google Workspace API error checking if account {email_addr} exists for CAPID {capid} - {str(e)}"
                log_failed_operation("system", "provision_account", error_msg)
                # Update status to PROVISION_FAILED for API errors
                db.pending_members.update_one(
                    {"CAPID": capid},
                    {"$set": {
                        "status": "PROVISION_FAILED",
                        "last_error": f"Google Workspace API error: {str(e)}"
                    }}
                )
                current_app.logger.info(f"[provision_accounts] Updated CAPID {capid} status to PROVISION_FAILED due to API error")
                continue

        # If still no password, skip
        if not password:
            current_app.logger.error(f"[provision_accounts] No password for {capid}, skipping")
            error_msg = f"Step 6 (Password Generation): No password available for CAPID {capid} (email: {email_addr}) - account may not have been created successfully"
            log_failed_operation("system", "provision_account", error_msg)
            # Update status to PROVISION_FAILED
            db.pending_members.update_one(
                {"CAPID": capid},
                {"$set": {
                    "status": "PROVISION_FAILED",
                    "last_error": "No password available for account"
                }}
            )
            current_app.logger.info(f"[provision_accounts] Updated CAPID {capid} status to PROVISION_FAILED due to missing password")
            continue

        # Save credentials to MongoDB and prepare return data
        user_data = {
            "NameFirst": first,
            "NameLast": last,
            "Rank": u.get("Rank", ""),
            "Unit": u.get("Unit", "")
        }
        
        provisioned_record = _save_credentials(capid, email_addr, password, contact_email, user_data)
        new_provisioned.append(provisioned_record)
        current_app.logger.debug(f"[provision_accounts] Saved to MongoDB: {provisioned_record}")
        current_app.logger.info(f"[provision_accounts] Updated MongoDB for CAPID={capid} to PENDING_LOGIN")
        
        # Log account creation to activity log
        try:
            from utils.admin_logging import log_activity
            from datetime import datetime
            log_activity(
                "system",
                "provision_account_created",
                f"Workspace account created: {email_addr} (CAPID: {capid})",
                {
                    "capid": capid,
                    "workspace_email": email_addr,
                    "created_at": datetime.utcnow().isoformat()
                }
            )
        except Exception as log_error:
            current_app.logger.error(f"[provision_accounts] Error logging activity for {capid}: {log_error}")

    current_app.logger.info(f"[provision_accounts] EXIT (provisioned {len(new_provisioned)} accounts)")
    
    debug_logger.info(f"=== PROVISION_ACCOUNTS COMPLETED ===")
    debug_logger.info(f"Newly provisioned users count: {len(new_provisioned)}")
    debug_logger.info(f"Newly provisioned users: {new_provisioned}")
    
    if len(new_provisioned) == 0:
        debug_logger.warning("=== NO USERS WERE PROVISIONED ===")
        debug_logger.warning("This means either:")
        debug_logger.warning("1. No users with PROVISIONING_IN_PROGRESS status were found")
        debug_logger.warning("2. All users were filtered out by target_capids")
        debug_logger.warning("3. All users failed processing for some reason")
        debug_logger.warning("4. All users were skipped due to existing accounts without proper handling")
    
    return new_provisioned
