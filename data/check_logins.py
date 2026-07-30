# data/check_logins.py

import os
from datetime import datetime, timedelta
from dotenv import load_dotenv
from utils.db import get_db
from utils.google_workspace import get_directory_service
from utils.database import get_credentials_by_capid

# Load environment variables for background thread
load_dotenv()

def check_pending_logins():
    """
    Scan pending_members for status 'PENDING_LOGIN'. If the user has a
    lastLoginTime (i.e., has signed in), promote them into match_results
    with match_code 'ADMIN_MATCH' and remove them from pending_members.
    
    Also check for automated TOS acceptances and trigger auto-provisioning.
    """
    print("[WatchDog] === STARTING AUTOMATED WORKFLOW CYCLE ===")
    db = get_db()
    service = get_directory_service()

    # First, check for automated TOS acceptances that need provisioning
    print("[WatchDog] Step 1: Checking for automated TOS acceptances...")
    check_automated_tos_acceptances(db)

    # Then check for logins - check PENDING_LOGIN, PROVISIONED_NO_LOGIN, and DISCOVERED_ACCOUNT_NO_LOGIN users
    print("[WatchDog] Step 2: Checking login status for PENDING_LOGIN, PROVISIONED_NO_LOGIN, and DISCOVERED_ACCOUNT_NO_LOGIN users...")
    login_users = list(db.pending_members.find({"status": {"$in": ["PENDING_LOGIN", "PROVISIONED_NO_LOGIN", "DISCOVERED_ACCOUNT_NO_LOGIN"]}}))
    print(f"[WatchDog] Found {len(login_users)} users to check for login status")
    
    # Track counts for summary
    successful_logins = 0
    grace_expired = 0
    no_action_needed = 0
    
    for user in login_users:
        capid = user["CAPID"]
        current_status = user.get("status")

        # Get the workspace email - try MongoDB first, then fallback to JSON credentials
        email = user.get("workspace_email")
        if not email:
            # Fallback to JSON credentials file
            creds = get_credentials_by_capid(capid)
            if creds and creds.get("email"):
                email = creds["email"]
        
        if not email:
            continue

        try:
            # Use 'full' projection so lastLoginTime is returned
            info = service.users().get(
                userKey=email,
                projection="full"
            ).execute()
            last_login = info.get("lastLoginTime")
        except Exception as e:
            continue

        # Check if it's a real login (not epoch time which means never logged in)
        if last_login and last_login != "1970-01-01T00:00:00.000Z":
            # User has logged in - promote them to matched regardless of current status
            print(f"[WatchDog] ✅ SUCCESS: User {capid} ({email}) has logged in - promoting to matched")
            db.match_results.update_one(
                {"capid": capid},
                {"$set": {
                    "match_code": "ADMIN_MATCH",
                    "matched_at": datetime.utcnow()
                }},
                upsert=True
            )
            # Remove from pending_members
            db.pending_members.delete_one({"CAPID": capid})
            successful_logins += 1
            
            # Log provisioning completion (user login) to activity log
            try:
                from utils.admin_logging import log_activity
                login_datetime = datetime.utcnow()
                log_activity(
                    "system",
                    "provision_completed",
                    f"User logged in: {email} (CAPID: {capid}) - Provisioning complete",
                    {
                        "capid": capid,
                        "workspace_email": email,
                        "completed_at": login_datetime.isoformat(),
                        "last_login_time": last_login
                    }
                )
            except Exception as log_error:
                print(f"[WatchDog] Error logging activity for {capid}: {log_error}")
        else:
            # No real login yet - handle based on current status
            if current_status == "PENDING_LOGIN":
                # Only demote PENDING_LOGIN users if grace window has elapsed
                GRACE_HOURS = int(os.getenv("PENDING_LOGIN_GRACE_HOURS", "72"))
                sent_at = (
                    user.get("credentials_sent_at")
                    or user.get("provisioned_at")
                )
                if sent_at and isinstance(sent_at, datetime):
                    within_grace = datetime.utcnow() - sent_at < timedelta(hours=GRACE_HOURS)
                else:
                    # If we don't have a timestamp, be conservative and treat as within grace
                    within_grace = True

                if not within_grace:
                    print(f"[WatchDog] ⚠️  GRACE EXPIRED: Demoting {capid} from PENDING_LOGIN to PROVISIONED_NO_LOGIN")
                    db.pending_members.update_one(
                        {"CAPID": capid},
                        {"$set": {"status": "PROVISIONED_NO_LOGIN"}}
                    )
                    grace_expired += 1
                else:
                    no_action_needed += 1
            else:
                no_action_needed += 1
    
    # Print summary instead of individual user spam
    if successful_logins > 0 or grace_expired > 0:
        print(f"[WatchDog] 📊 SUMMARY: {successful_logins} logins promoted, {grace_expired} grace periods expired, {no_action_needed} no action needed")
    else:
        print(f"[WatchDog] 📊 SUMMARY: {len(login_users)} users checked, no status changes")
    
    print("[WatchDog] === AUTOMATED WORKFLOW CYCLE COMPLETED ===")

def check_automated_tos_acceptances(db):
    """
    Check for users in automated workflow who have accepted TOS and trigger provisioning.
    """
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_error, log_provisioning_success
    
    debug_logger = get_debug_logger()
    
    print("[WatchDog] === CHECKING AUTOMATED TOS ACCEPTANCES ===")
    debug_logger.info("=== CHECKING AUTOMATED TOS ACCEPTANCES ===")
    
    # Find users in automated workflow who have accepted TOS
    # BUT exclude users already being processed or completed
    users_to_provision = list(db.pending_members.find({
        "status": "TOS_ACCEPTED",
        "automated_provisioning": True
    }))
    
    print(f"[WatchDog] Found {len(users_to_provision)} users with TOS_ACCEPTED status")
    debug_logger.info(f"Found {len(users_to_provision)} users with TOS_ACCEPTED status")
    
    if not users_to_provision:
        print("[WatchDog] No users ready for automated provisioning")
        debug_logger.info("No users ready for automated provisioning")
        return
    
    capids = [u['CAPID'] for u in users_to_provision]
    print(f"[WatchDog] Users ready for provisioning: {capids}")
    debug_logger.info(f"Users ready for provisioning: {capids}")
    print(f"[AutoProvision] Found {len(users_to_provision)} users ready for automated provisioning")
    
    for user in users_to_provision:
        capid = user["CAPID"]
        print(f"[WatchDog] 🚀 PROCESSING CAPID {capid} FOR PROVISIONING")
        debug_logger.info(f"=== PROCESSING CAPID {capid} FOR PROVISIONING ===")
        
        # Atomically claim this user for provisioning to prevent race conditions
        # Only update if status is still TOS_ACCEPTED
        print(f"[WatchDog] 🔒 Attempting atomic claim for CAPID {capid}")
        log_provisioning_step("Atomic claim for provisioning", capid=capid)
        
        result = db.pending_members.update_one(
            {"CAPID": capid, "status": "TOS_ACCEPTED"},
            {"$set": {"status": "PROVISIONING_IN_PROGRESS", "provision_started_at": datetime.utcnow()}}
        )
        
        print(f"[WatchDog] 🔒 Atomic claim result: matched={result.matched_count}, modified={result.modified_count}")
        debug_logger.info(f"Atomic claim result: matched={result.matched_count}, modified={result.modified_count}")
        
        if result.modified_count == 0:
            log_provisioning_error("Atomic claim", capid, "Already being processed by another thread")
            print(f"[WatchDog] ⚠️  SKIPPING CAPID {capid} - already being processed by another thread")
            continue
            
        log_provisioning_success("Atomic claim", capid, status="PROVISIONING_IN_PROGRESS")
        print(f"[WatchDog] ✅ CLAIMED CAPID {capid} for provisioning")
        print(f"[AutoProvision] Claimed CAPID {capid} for provisioning")
            
        try:
            # Trigger automated provisioning
            print(f"[WatchDog] 🔄 Triggering automated provisioning for CAPID {capid}")
            success = trigger_automated_provision(capid, user, db)
            if success:
                print(f"[WatchDog] ✅ SUCCESS: Successfully provisioned CAPID {capid}")
                print(f"[AutoProvision] Successfully provisioned CAPID {capid}")
            else:
                print(f"[WatchDog] ❌ FAILED: Failed to provision CAPID {capid}")
                print(f"[AutoProvision] Failed to provision CAPID {capid}")
        except Exception as e:
            print(f"[WatchDog] ❌ ERROR: Error provisioning CAPID {capid}: {e}")
            print(f"[AutoProvision] Error provisioning CAPID {capid}: {e}")
            # Set error status
            db.pending_members.update_one(
                {"CAPID": capid},
                {"$set": {
                    "status": "PROVISION_FAILED",
                    "last_error": str(e)
                }}
            )
    
    print("[WatchDog] === TOS ACCEPTANCE CHECK COMPLETED ===")

def trigger_automated_provision(capid, user_data, db):
    """
    Trigger automated provisioning for a single user.
    Returns True if successful, False otherwise.
    """
    from utils.debug_logger import get_debug_logger, log_provisioning_step, log_provisioning_error, log_provisioning_success, log_database_operation, log_google_api_call, log_email_operation
    
    debug_logger = get_debug_logger()
    
    debug_logger.info(f"=== TRIGGER AUTOMATED PROVISION STARTED ===")
    debug_logger.info(f"CAPID: {capid}")
    debug_logger.info(f"USER_DATA: {user_data}")
    
    try:
        # Import here to avoid circular imports
        from data.provision_accounts import provision_accounts
        from utils.mail import send_provision_email, send_admin_notice
        from utils.tokens import get_or_create_token
        from flask import url_for
        
        log_provisioning_step("Calling provision_accounts", capid=capid)
        
        # Provision the account
        provisioned = provision_accounts([capid])
        
        debug_logger.info(f"provision_accounts returned: {provisioned}")
        
        if not provisioned:
            log_provisioning_error("Account provisioning", capid, "Account provisioning returned empty")
            try:
                from utils.admin_logging import log_failed_operation
                error_msg = f"Step 7 (Provisioning Complete): Account provisioning returned empty for CAPID {capid} - no account was created"
                log_failed_operation("system", "provision_account", error_msg)
            except:
                pass
            
            error_update = {"status": "PROVISION_FAILED", "last_error": "Account provisioning returned empty"}
            db.pending_members.update_one(
                {"CAPID": capid},
                {"$set": error_update}
            )
            
            log_database_operation(
                "update_one", "pending_members",
                query={"CAPID": capid},
                update={"$set": error_update}
            )
            
            return False
        
        user = provisioned[0]
        debug_logger.info(f"Provisioned user data: {user}")
        
        contact_email = user.get("contact_email") or user_data.get("contact_email")
        workspace_email = user.get("Email") or user.get("workspace_email")
        password = user.get("Password", "")
        
        debug_logger.info(f"Contact email: {contact_email}")
        debug_logger.info(f"Workspace email: {workspace_email}")
        debug_logger.info(f"Password: {'[SET]' if password else '[NOT SET]'}")
        
        # Create provision token and send credentials
        log_provisioning_step("Creating provision token", capid=capid)
        try:
            token = get_or_create_token(capid, "PROVISION")
            debug_logger.info(f"Provision token created: {token[:20]}...")
        except Exception as e:
            log_provisioning_error("Token creation", capid, e)
            raise
        
        # Generate provision link manually (no Flask context in background thread)
        import os
        base_url = os.getenv('BASE_URL', 'http://localhost:5000')
        provision_link = f"{base_url}/credentials/{token}"
        debug_logger.info(f"Provision link: {provision_link}")
        
        # Send provision email
        log_provisioning_step("Sending provision email", capid=capid, recipient=contact_email, workspace_email=workspace_email)
        try:
            send_provision_email(
                capid=capid,
                link=provision_link,
                recipient_email=contact_email,
                workspace_email=workspace_email,
                password=password
            )
            log_email_operation("send_provision_email", recipient=contact_email, result="success")
        except Exception as e:
            log_email_operation("send_provision_email", recipient=contact_email, error=str(e))
            log_provisioning_error("Provision email sending", capid, e, recipient=contact_email)
            raise
        
        # Send admin notice
        provisioned_datetime = datetime.utcnow().isoformat()
        send_admin_notice(
            capid=capid,
            first_name=user.get("NameFirst", ""),
            last_name=user.get("NameLast", ""),
            rank=user.get("Rank", ""),
            nick_name=user.get("Nickname", ""),
            provisioned_email=workspace_email,
            members_unit=user.get("Unit", ""),
            provisioned_datetime=provisioned_datetime,
            temp_password=password
        )
        
        # Update status to PENDING_LOGIN
        from utils.secrets_crypto import encrypt_secret
        db.pending_members.update_one(
            {"CAPID": capid},
            {"$set": {
                "status": "PENDING_LOGIN",
                "provisioned_at": datetime.utcnow(),
                "credentials_sent_at": datetime.utcnow(),
                "workspace_email": workspace_email,
                "workspace_password": encrypt_secret(password)
            }}
        )
        
        return True
        
    except Exception as e:
        print(f"[AutoProvision] Exception in trigger_automated_provision for {capid}: {e}")
        import traceback
        traceback.print_exc()
        return False
