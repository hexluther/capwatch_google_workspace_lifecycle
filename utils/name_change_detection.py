"""
Name Change Detection System

Automatically detects when a member's name in CAPWATCH has changed since their
workspace account was provisioned, BUT they have not logged in yet.

For never-logged-in accounts with name changes:
1. Delete the old workspace account (safe - no data loss)
2. Remove from pending_members
3. Let the sync process re-detect and provision with the correct new name
4. Log everything for transparency
"""

import os
import re
from datetime import datetime
from flask import current_app
from utils.google_workspace import get_directory_service
from utils.admin_logging import log_activity, log_failed_operation
from utils.debug_logger import debug_logger

def extract_username_from_email(email):
    """Extract username portion from email (before @)"""
    if not email:
        return None
    return email.split('@')[0]

def expected_username_from_name(first_name, last_name):
    """
    Generate expected username based on name.
    Format: first_initial + last_name (e.g., jsmith)
    NOTE: Does NOT handle conflicts - just returns the base expected username
    """
    if not first_name or not last_name:
        return None
    
    # Clean names
    first_initial = first_name[0].lower()
    last_name_clean = re.sub(r'[^a-z]', '', last_name.lower())
    
    return f"{first_initial}{last_name_clean}"

def detect_and_fix_name_changes(app, db):
    """
    Detect name changes for ALL users and handle appropriately:
    
    NEVER LOGGED IN:
    - Automatically suspend old account and remove from pending_members
    - System will re-provision with correct name on next sync
    
    LOGGED IN (HAS DATA):
    - Only log the detection to name_change_log
    - Admin must manually trigger alias creation via GUI
    - Preserves all user data
    
    This function:
    1. Checks ALL pending_members for last name changes (logged in or not)
    2. Checks ALL match_results for last name changes (logged in users)
    3. Auto-fixes never-logged-in users
    4. Logs logged-in users for manual admin action
    """
    
    debug_logger.info("[NameChangeDetection] Starting name change detection (all users)...")
    print("[NameChangeDetection] Starting name change detection (all users)...")
    
    try:
        # Import here to avoid circular imports
        from utils.capwatch import load_capwatch_data
        
        # Load current CAPWATCH data
        capwatch_dir = os.getenv("CAPWATCH_DIR")
        if not capwatch_dir:
            debug_logger.warning("[NameChangeDetection] CAPWATCH_DIR not configured")
            return
        
        members, _ = load_capwatch_data(capwatch_dir)
        capwatch_dict = {str(m.get("CAPID")): m for m in members}
        
        # Get all never-logged-in users from pending_members
        never_logged_in = list(db.pending_members.find({
            "status": {"$in": ["PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]},
            "first_login": {"$exists": False}
        }))
        
        # Get all logged-in users from match_results
        matched_users = list(db.match_results.find({}))
        
        debug_logger.info(f"[NameChangeDetection] Checking {len(never_logged_in)} never-logged-in users...")
        debug_logger.info(f"[NameChangeDetection] Checking {len(matched_users)} logged-in (matched) users...")
        print(f"[NameChangeDetection] Checking {len(never_logged_in)} never-logged-in + {len(matched_users)} logged-in users...")
        
        name_changes_detected = 0
        name_changes_auto_fixed = 0
        name_changes_logged_for_manual = 0
        
        # Process never-logged-in users (AUTO-FIX)
        for user in never_logged_in:
            capid = user.get("CAPID")
            workspace_email = user.get("workspace_email", "")
            current_username = extract_username_from_email(workspace_email)
            
            if not current_username or not capid:
                continue
            
            # Get current name from CAPWATCH
            capwatch_data = capwatch_dict.get(capid, {})
            if not capwatch_data:
                # User not in CAPWATCH anymore - different issue, not a name change
                continue
            
            capwatch_first = capwatch_data.get("NameFirst", "")
            capwatch_last = capwatch_data.get("NameLast", "")
            
            # Get name from pending_members (name at time of provisioning)
            pending_first = user.get("NameFirst", "")
            pending_last = user.get("NameLast", "")
            
            # Calculate what username SHOULD be based on current CAPWATCH name
            expected_user_capwatch = expected_username_from_name(capwatch_first, capwatch_last)
            
            # Extract just the base username (remove any number suffix)
            # e.g., "jsmith2" -> "jsmith"
            current_username_base = re.sub(r'\d+$', '', current_username)
            
            # Check if there's a name mismatch
            # We only care if the BASE username doesn't match the expected username
            # (Number suffixes are okay - they're for conflicts)
            if expected_user_capwatch and expected_user_capwatch != current_username_base:
                name_changes_detected += 1
                
                debug_logger.info(f"[NameChangeDetection] NAME CHANGE DETECTED: CAPID {capid}")
                debug_logger.info(f"  Current email: {workspace_email}")
                debug_logger.info(f"  Name in pending_members: {pending_first} {pending_last}")
                debug_logger.info(f"  Name in CAPWATCH: {capwatch_first} {capwatch_last}")
                debug_logger.info(f"  Expected username: {expected_user_capwatch}")
                
                print(f"[NameChangeDetection] NAME CHANGE DETECTED: CAPID {capid}")
                print(f"  Current email: {workspace_email}")
                print(f"  Name changed: {pending_first} {pending_last} -> {capwatch_first} {capwatch_last}")
                
                # AUTO-FIX: Clear CAPID, Suspend workspace account, and remove from pending_members
                try:
                    # Import suspend and clear functions
                    from utils.google_workspace import clear_user_capid, suspend_user
                    
                    # STEP 1: Clear CAPID from custom schema (to avoid confusion)
                    clear_success = clear_user_capid(
                        workspace_email, 
                        reason=f"Name change detected: {pending_last} -> {capwatch_last}"
                    )
                    if not clear_success:
                        debug_logger.warning(f"[NameChangeDetection] Failed to clear CAPID for {workspace_email}, continuing anyway...")
                    
                    # STEP 2: Suspend the workspace account (safeguard - preserves data)
                    try:
                        suspend_success = suspend_user(
                            workspace_email,
                            reason=f"Name change detected: {pending_last} -> {capwatch_last}"
                        )
                        if suspend_success:
                            debug_logger.info(f"[NameChangeDetection] Suspended workspace account: {workspace_email}")
                            print(f"[NameChangeDetection] Suspended workspace account: {workspace_email}")
                        else:
                            debug_logger.warning(f"[NameChangeDetection] Failed to suspend {workspace_email}, continuing anyway...")
                    except Exception as suspend_error:
                        if "404" in str(suspend_error) or "notFound" in str(suspend_error):
                            debug_logger.warning(f"[NameChangeDetection] Account {workspace_email} not found in workspace")
                        else:
                            raise suspend_error
                    
                    # Remove from pending_members
                    db.pending_members.delete_one({"CAPID": capid})
                    debug_logger.info(f"[NameChangeDetection] Removed CAPID {capid} from pending_members")
                    print(f"[NameChangeDetection] Removed CAPID {capid} from pending_members")
                    
                    # Log the automatic fix
                    log_entry = {
                        "timestamp": datetime.utcnow(),
                        "capid": capid,
                        "action": "automatic_name_change_fix",
                        "old_email": workspace_email,
                        "old_first_name": pending_first,
                        "old_last_name": pending_last,
                        "new_first_name": capwatch_first,
                        "new_last_name": capwatch_last,
                        "expected_new_username": expected_user_capwatch,
                        "reason": "Name changed in CAPWATCH before first login",
                        "performed_by": "automatic_system",
                        "never_logged_in": True,
                        "details": {
                            "capid_cleared": clear_success,
                            "workspace_account_suspended": suspend_success,
                            "pending_members_removed": True,
                            "will_reprovision_on_next_sync": True
                        }
                    }
                    db.name_change_log.insert_one(log_entry)
                    
                    # Log to activity log for admin visibility
                    log_activity(
                        admin_email="system",
                        activity_type="automatic_name_change_fix",
                        description=f"Auto-fixed name change for CAPID {capid}: {pending_first} {pending_last} -> {capwatch_first} {capwatch_last}",
                        details={
                            "capid": capid,
                            "old_email": workspace_email,
                            "old_name": f"{pending_first} {pending_last}",
                            "new_name": f"{capwatch_first} {capwatch_last}"
                        }
                    )
                    
                    name_changes_auto_fixed += 1
                    print(f"[NameChangeDetection] Auto-fixed CAPID {capid} - will reprovision on next sync")
                    
                except Exception as fix_error:
                    debug_logger.error(f"[NameChangeDetection] Error fixing CAPID {capid}: {fix_error}")
                    print(f"[NameChangeDetection] Error fixing CAPID {capid}: {fix_error}")
                    
                    # Log the failure
                    log_failed_operation(
                        user_id=capid,
                        operation="automatic_name_change_fix",
                        error_details=f"Failed to auto-fix name change for {workspace_email}: {str(fix_error)}"
                    )
        
        # Process logged-in users (DETECTION ONLY - Manual fix required)
        debug_logger.info(f"[NameChangeDetection] Processing logged-in (matched) users...")
        print(f"[NameChangeDetection] Processing logged-in (matched) users...")
        
        for match in matched_users:
            capid = match.get("CAPID") or match.get("capid")
            if not capid:
                continue
            
            workspace_email = match.get("workspace_email") or match.get("primary_email")
            if not workspace_email:
                continue
            
            # Get stored name from match_results (name at time of match)
            # Note: match_results doesn't store names, so we need to get from pending_members or CAPWATCH history
            # For now, we'll just check against current CAPWATCH
            
            # Get current name from CAPWATCH
            capwatch_data = capwatch_dict.get(str(capid), {})
            if not capwatch_data:
                continue
            
            capwatch_last = capwatch_data.get("NameLast", "")
            
            # Extract last name from workspace email (e.g., jsmith@capwatch.cap.gov → smith)
            current_username = extract_username_from_email(workspace_email)
            if not current_username:
                continue
            
            # Remove any number suffix (e.g., jsmith2 → jsmith)
            current_username_base = re.sub(r'\d+$', '', current_username)
            
            # Extract last name from username (everything after first character)
            # e.g., rsmith → smith
            if len(current_username_base) < 2:
                continue
            
            email_last_name = current_username_base[1:]  # Skip first initial
            capwatch_last_normalized = re.sub(r'[^a-z]', '', capwatch_last.lower())
            
            # Check if last names match
            if email_last_name != capwatch_last_normalized:
                name_changes_detected += 1
                name_changes_logged_for_manual += 1
                
                debug_logger.info(f"[NameChangeDetection] LOGGED-IN USER NAME CHANGE DETECTED: CAPID {capid}")
                debug_logger.info(f"  Current email: {workspace_email}")
                debug_logger.info(f"  Email last name: {email_last_name}")
                debug_logger.info(f"  CAPWATCH last name: {capwatch_last_normalized}")
                
                print(f"[NameChangeDetection] LOGGED-IN USER NAME CHANGE: CAPID {capid}")
                print(f"  Current email: {workspace_email}")
                print(f"  Name changed - requires manual admin action")
                
                # Check if already logged for manual action
                existing_log = db.name_change_log.find_one({
                    "capid": str(capid),
                    "action": "detection_logged_in_user",
                    "old_email": workspace_email
                })
                
                if not existing_log:
                    # Log for manual admin action
                    log_entry = {
                        "timestamp": datetime.utcnow(),
                        "capid": str(capid),
                        "action": "detection_logged_in_user",
                        "old_email": workspace_email,
                        "old_last_name_from_email": email_last_name,
                        "new_last_name": capwatch_last,
                        "expected_new_alias": f"{current_username_base[0]}{capwatch_last_normalized}",
                        "reason": "Name changed in CAPWATCH - user has logged in, requires manual alias creation",
                        "performed_by": "automatic_detection",
                        "never_logged_in": False,
                        "requires_manual_action": True,
                        "details": {
                            "has_logged_in": True,
                            "requires_alias_creation": True,
                            "requires_send_as_update": True,
                            "requires_family_name_update": True
                        }
                    }
                    db.name_change_log.insert_one(log_entry)
                    debug_logger.info(f"[NameChangeDetection] Logged for manual action: CAPID {capid}")
                else:
                    debug_logger.info(f"[NameChangeDetection] Already logged for manual action: CAPID {capid}")
        
        debug_logger.info(f"[NameChangeDetection] Complete: {name_changes_detected} total detected")
        debug_logger.info(f"  - Never logged in (auto-fixed): {name_changes_auto_fixed}")
        debug_logger.info(f"  - Logged in (manual action needed): {name_changes_logged_for_manual}")
        print(f"[NameChangeDetection] Complete: {name_changes_detected} total detected")
        print(f"  - Auto-fixed (never logged in): {name_changes_auto_fixed}")
        print(f"  - Logged for manual action: {name_changes_logged_for_manual}")
        
        if name_changes_auto_fixed > 0:
            print(f"[NameChangeDetection] {name_changes_auto_fixed} never-logged-in users will be re-provisioned with correct names on next sync")
        
        if name_changes_logged_for_manual > 0:
            print(f"[NameChangeDetection] {name_changes_logged_for_manual} logged-in users require manual action - visit /admin/name_changes")
        
    except Exception as e:
        debug_logger.error(f"[NameChangeDetection] Error during name change detection: {e}")
        print(f"[NameChangeDetection] Error during name change detection: {e}")
        log_failed_operation(
            user_id="system",
            operation="name_change_detection",
            error_details=f"Error during name change detection: {str(e)}"
        )

