# scheduler.py

import time
import threading
from utils.token_cleanup import cleanup_expired_tokens
from utils.requeue_expired import requeue_expired_users
from data.check_logins import check_pending_logins  # new login‐watcher job
from data.sync import sync_all

INTERVAL_SECONDS = 3600      # Run token cleanup & TOS requeue every hour
LOGIN_CHECK_SECONDS = 120    # Run login check every 2 minutes
CAPWATCH_MONITOR_SECONDS = 1800  # Check for new CAPWATCH data every 30 minutes

# Global variables to track running threads and prevent duplicates
_scheduler_thread = None
_login_watcher_thread = None
_capwatch_monitor_thread = None
_threads_started = False
_shutdown_flag = threading.Event()


def send_tos_reminders(app):
    """
    Send TOS reminders to users who need them.
    This function can be called immediately when auto-nudging is enabled,
    or periodically by the scheduler.
    Supports both graduated nudges (7 days, 14 days, then 30 days) and
    fixed interval nudges (every X hours).
    """
    from utils.db import get_db
    from utils.tokens import get_or_create_token
    from utils.mail import send_tos_reminder
    from datetime import datetime, timedelta
    from os import getenv
    from flask import current_app
    from utils.capwatch_monitor import is_auto_nudging_enabled, is_graduated_nudging_enabled
    from utils.debug_logger import get_debug_logger
    
    debug_logger = get_debug_logger()
    
    print("=" * 80)
    print("[TOS Reminders] === TOS REMINDER PROCESS STARTED ===")
    print(f"[TOS Reminders] Timestamp: {datetime.utcnow().isoformat()}")
    debug_logger.info("=" * 80)
    debug_logger.info("[TOS Reminders] === TOS REMINDER PROCESS STARTED ===")
    debug_logger.info(f"[TOS Reminders] Timestamp: {datetime.utcnow().isoformat()}")
    
    if not is_auto_nudging_enabled():
        print("[TOS Reminders] Auto-nudging is disabled - skipping TOS reminders")
        debug_logger.info("[TOS Reminders] Auto-nudging is disabled - skipping TOS reminders")
        return
    
    print("[TOS Reminders] Auto-nudging is ENABLED - proceeding with reminder check")
    debug_logger.info("[TOS Reminders] Auto-nudging is ENABLED - proceeding with reminder check")
    
    # Check if graduated nudges are enabled
    graduated_nudges = is_graduated_nudging_enabled()
    print(f"[TOS Reminders] Graduated nudges: {'ENABLED' if graduated_nudges else 'DISABLED'}")
    debug_logger.info(f"[TOS Reminders] Graduated nudges: {'ENABLED' if graduated_nudges else 'DISABLED'}")
    
    db = get_db()
    
    # First, check how many TOS_SENT/PENDING_TOS users exist in total
    total_tos_users = db.pending_members.count_documents({
        "status": {"$in": ["TOS_SENT", "PENDING_TOS"]}
    })
    print(f"[TOS Reminders] Total users with TOS_SENT/PENDING_TOS status: {total_tos_users}")
    debug_logger.info(f"[TOS Reminders] Total users with TOS_SENT/PENDING_TOS status: {total_tos_users}")
    
    current_time = datetime.utcnow()
    
    if graduated_nudges:
        # Graduated nudge schedule
        first_nudge_days = int(getenv('FIRST_NUDGE_DAYS', '7'))
        second_nudge_days = int(getenv('SECOND_NUDGE_DAYS', '14'))
        third_nudge_days = int(getenv('THIRD_AND_SUBSEQUENT_NUDGE_DAYS', '30'))
        
        print(f"[TOS Reminders] Graduated schedule: First={first_nudge_days}d, Second={second_nudge_days}d, Subsequent={third_nudge_days}d")
        debug_logger.info(f"[TOS Reminders] Graduated schedule: First={first_nudge_days}d, Second={second_nudge_days}d, Subsequent={third_nudge_days}d")
        
        # Fetch all TOS_SENT/PENDING_TOS users and filter in Python
        all_tos_users = list(db.pending_members.find({
            "status": {"$in": ["TOS_SENT", "PENDING_TOS"]}
        }))
        
        users_needing_reminder = []
        
        for user in all_tos_users:
            reminder_count = user.get("tos_reminder_count", 0)
            tos_sent_at = user.get("tos_sent_at")
            last_reminder_sent_at = user.get("last_reminder_sent_at")
            
            # Determine reference time (when we check against)
            if reminder_count == 0:
                # First reminder - check against initial TOS send
                reference_time = tos_sent_at
                days_to_wait = first_nudge_days
            elif reminder_count == 1:
                # Second reminder - check against first reminder
                reference_time = last_reminder_sent_at
                days_to_wait = second_nudge_days
            else:
                # Third+ reminder - check against last reminder
                reference_time = last_reminder_sent_at
                days_to_wait = third_nudge_days
            
            # Skip if no reference time (legacy data without timestamps)
            if not reference_time:
                # For legacy data, assume it's old enough
                users_needing_reminder.append(user)
                continue
            
            # Calculate cutoff
            cutoff = current_time - timedelta(days=days_to_wait)
            
            # Check if enough time has passed
            if reference_time < cutoff:
                users_needing_reminder.append(user)
    else:
        # Fixed interval nudges (old behavior)
        hours_before_nudge = int(getenv('HOURS_BEFORE_NUDGE', '12'))
        print(f"[TOS Reminders] Fixed interval: every {hours_before_nudge} hours")
        debug_logger.info(f"[TOS Reminders] Fixed interval: every {hours_before_nudge} hours")
        
        cutoff_time = current_time - timedelta(hours=hours_before_nudge)
        print(f"[TOS Reminders] Cutoff time (UTC): {cutoff_time.isoformat()}")
        debug_logger.info(f"[TOS Reminders] Cutoff time (UTC): {cutoff_time.isoformat()}")
        
        # Build the query
        query = {
            "status": {"$in": ["TOS_SENT", "PENDING_TOS"]},
            "$and": [
                {
                    "$or": [
                        {"tos_sent_at": {"$lt": cutoff_time}},
                        {"tos_sent_at": {"$exists": False}}
                    ]
                },
                {
                    "$or": [
                        {"last_reminder_sent_at": {"$exists": False}},
                        {"last_reminder_sent_at": {"$lt": cutoff_time}}
                    ]
                }
            ]
        }
        
        print(f"[TOS Reminders] Query: {query}")
        debug_logger.info(f"[TOS Reminders] Query: {query}")
        
        users_needing_reminder = list(db.pending_members.find(query))
    
    print(f"[TOS Reminders] Found {len(users_needing_reminder)} users needing reminders")
    debug_logger.info(f"[TOS Reminders] Found {len(users_needing_reminder)} users needing reminders")
    
    if users_needing_reminder:
        print(f"[TOS Reminders] Sample users needing reminders (first 5):")
        debug_logger.info(f"[TOS Reminders] Sample users needing reminders (first 5):")
        for i, user in enumerate(users_needing_reminder[:5]):
            capid = user.get("CAPID")
            email = user.get("contact_email") or user.get("Email") or user.get("email")
            tos_sent_at = user.get("tos_sent_at")
            last_reminder = user.get("last_reminder_sent_at")
            status = user.get("status")
            print(f"  [{i+1}] CAPID: {capid}, Email: {email}, Status: {status}, TOS_Sent_At: {tos_sent_at}, Last_Reminder: {last_reminder}")
            debug_logger.info(f"  [{i+1}] CAPID: {capid}, Email: {email}, Status: {status}, TOS_Sent_At: {tos_sent_at}, Last_Reminder: {last_reminder}")
    
    if not users_needing_reminder:
        print("[TOS Reminders] No users need reminders at this time")
        print("=" * 80)
        debug_logger.info("[TOS Reminders] No users need reminders at this time")
        debug_logger.info("=" * 80)
        return
    
    print(f"[TOS Reminders] Sending TOS reminders to {len(users_needing_reminder)} users...")
    current_app.logger.info(f"[TOS Reminders] Sending TOS reminders to {len(users_needing_reminder)} users")
    debug_logger.info(f"[TOS Reminders] Sending TOS reminders to {len(users_needing_reminder)} users")
    
    sent_count = 0
    failed_count = 0
    skipped_no_email = 0
    
    for idx, user in enumerate(users_needing_reminder, 1):
        capid = user.get("CAPID")
        email = user.get("contact_email") or user.get("Email") or user.get("email")
        first_name = user.get("NameFirst", "")
        last_name = user.get("NameLast", "")
        
        debug_logger.info(f"[TOS Reminders] [{idx}/{len(users_needing_reminder)}] Processing CAPID {capid} ({first_name} {last_name})")
        
        if not email:
            skipped_no_email += 1
            # Only log warnings for no email - don't spam console
            current_app.logger.warning(f"[TOS Reminders] No email for CAPID {capid}, skipping reminder")
            debug_logger.warning(f"[TOS Reminders] No email for CAPID {capid}, skipping reminder")
            continue
        
        debug_logger.info(f"[TOS Reminders]   Email: {email}")
        
        try:
            debug_logger.info(f"[TOS Reminders]   Getting/creating token for CAPID {capid}")
            token = get_or_create_token(capid, "TOS")
            if not token:
                print(f"[TOS Reminders] ✗ Failed to get/create token for CAPID {capid}")
                current_app.logger.error(f"[TOS Reminders] Failed to get/create token for CAPID {capid}")
                debug_logger.error(f"[TOS Reminders] Failed to get/create token for CAPID {capid}")
                failed_count += 1
                continue
            
            debug_logger.info(f"[TOS Reminders]   Token obtained for CAPID {capid}")
            
            # Send reminder email
            debug_logger.info(f"[TOS Reminders]   Sending reminder email to {email} for CAPID {capid}")
            send_tos_reminder(
                capid=capid,
                first_name=first_name,
                last_name=last_name,
                token=token,
                email=email
            )
            debug_logger.info(f"[TOS Reminders]   ✓ Email sent successfully to {email} for CAPID {capid}")
            
            # Update reminder tracking
            reminder_count = user.get("tos_reminder_count", 0) + 1
            debug_logger.info(f"[TOS Reminders]   Updating reminder tracking for CAPID {capid} (count: {reminder_count})")
            db.pending_members.update_one(
                {"CAPID": capid},
                {"$set": {
                    "last_reminder_sent_at": datetime.utcnow(),
                    "tos_reminder_count": reminder_count
                }}
            )
            debug_logger.info(f"[TOS Reminders]   ✓ Database updated for CAPID {capid}")
            
            sent_count += 1
            current_app.logger.info(f"[TOS Reminders] Sent TOS reminder to CAPID {capid} (reminder #{reminder_count})")
            debug_logger.info(f"[TOS Reminders] Sent TOS reminder to CAPID {capid} (reminder #{reminder_count})")
            
        except Exception as e:
            failed_count += 1
            print(f"[TOS Reminders] ✗ ERROR: CAPID {capid} - {e}")
            current_app.logger.error(f"[TOS Reminders] Failed to send reminder to CAPID {capid}: {e}", exc_info=True)
            debug_logger.error(f"[TOS Reminders] Failed to send reminder to CAPID {capid}: {e}", exc_info=True)
            try:
                from utils.admin_logging import log_failed_operation
                log_failed_operation("system", "send_tos_reminder", f"Failed to send TOS reminder for CAPID {capid} to {email}: {e}")
            except:
                pass
    
    eligible_count = len(users_needing_reminder)
    summary = (
        f"eligible={eligible_count}, skipped_no_email={skipped_no_email}, "
        f"sent={sent_count}, failed={failed_count}"
    )
    print("=" * 80)
    print(f"[TOS Reminders] === TOS REMINDER PROCESS COMPLETED ===")
    print(f"[TOS Reminders] Results: {summary}")
    print("=" * 80)
    debug_logger.info("=" * 80)
    debug_logger.info(f"[TOS Reminders] === TOS REMINDER PROCESS COMPLETED ===")
    debug_logger.info(f"[TOS Reminders] Results: {summary}")
    debug_logger.info("=" * 80)
    
    if sent_count > 0:
        print(f"[TOS Reminders] ✓ Sent {sent_count} TOS reminders")
    if failed_count > 0:
        print(f"[TOS Reminders] ✗ Failed to send {failed_count} TOS reminders")


def send_login_reminders(app):
    """
    Send login reminders to users who have been provisioned but haven't logged in yet.
    Supports both graduated nudges (7 days, 14 days, then 30 days) and
    fixed interval nudges (every X hours).
    """
    from utils.db import get_db
    from utils.tokens import get_or_create_token
    from utils.mail import send_login_reminder
    from datetime import datetime, timedelta
    from os import getenv
    from flask import current_app, url_for
    from utils.capwatch_monitor import is_auto_nudging_enabled, is_graduated_nudging_enabled
    from utils.debug_logger import get_debug_logger
    
    debug_logger = get_debug_logger()
    
    print("=" * 80)
    print("[Login Reminders] === LOGIN REMINDER PROCESS STARTED ===")
    print(f"[Login Reminders] Timestamp: {datetime.utcnow().isoformat()}")
    debug_logger.info("=" * 80)
    debug_logger.info("[Login Reminders] === LOGIN REMINDER PROCESS STARTED ===")
    debug_logger.info(f"[Login Reminders] Timestamp: {datetime.utcnow().isoformat()}")
    
    if not is_auto_nudging_enabled():
        print("[Login Reminders] Auto-nudging is disabled - skipping login reminders")
        debug_logger.info("[Login Reminders] Auto-nudging is disabled - skipping login reminders")
        return
    
    print("[Login Reminders] Auto-nudging is ENABLED - proceeding with reminder check")
    debug_logger.info("[Login Reminders] Auto-nudging is ENABLED - proceeding with reminder check")
    
    # Check if graduated nudges are enabled
    graduated_nudges = is_graduated_nudging_enabled()
    print(f"[Login Reminders] Graduated nudges: {'ENABLED' if graduated_nudges else 'DISABLED'}")
    debug_logger.info(f"[Login Reminders] Graduated nudges: {'ENABLED' if graduated_nudges else 'DISABLED'}")
    
    with app.app_context():
        db = get_db()
        
        current_time = datetime.utcnow()
        print(f"[Login Reminders] Current time (UTC): {current_time.isoformat()}")
        debug_logger.info(f"[Login Reminders] Current time (UTC): {current_time.isoformat()}")
        
        if graduated_nudges:
            # Graduated nudge schedule
            first_nudge_days = int(getenv('FIRST_NUDGE_DAYS', '7'))
            second_nudge_days = int(getenv('SECOND_NUDGE_DAYS', '14'))
            third_nudge_days = int(getenv('THIRD_AND_SUBSEQUENT_NUDGE_DAYS', '30'))
            
            print(f"[Login Reminders] Graduated schedule: First={first_nudge_days}d, Second={second_nudge_days}d, Subsequent={third_nudge_days}d")
            debug_logger.info(f"[Login Reminders] Graduated schedule: First={first_nudge_days}d, Second={second_nudge_days}d, Subsequent={third_nudge_days}d")
            
            # Fetch all PENDING_LOGIN/PROVISIONED_NO_LOGIN users and filter in Python
            all_login_users = list(db.pending_members.find({
                "status": {"$in": ["PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]}
            }))
            
            users_needing_reminder = []
            
            for user in all_login_users:
                reminder_count = user.get("login_reminder_count", 0)
                credentials_sent_at = user.get("credentials_sent_at")
                provisioned_at = user.get("provisioned_at")
                last_login_reminder_sent_at = user.get("last_login_reminder_sent_at")
                
                # Determine reference time (when we check against)
                if reminder_count == 0:
                    # First reminder - check against credentials send or provision time
                    reference_time = credentials_sent_at or provisioned_at
                    days_to_wait = first_nudge_days
                elif reminder_count == 1:
                    # Second reminder - check against first reminder
                    reference_time = last_login_reminder_sent_at
                    days_to_wait = second_nudge_days
                else:
                    # Third+ reminder - check against last reminder
                    reference_time = last_login_reminder_sent_at
                    days_to_wait = third_nudge_days
                
                # Skip if no reference time (legacy data without timestamps)
                if not reference_time:
                    # For legacy data, assume it's old enough
                    users_needing_reminder.append(user)
                    continue
                
                # Calculate cutoff
                cutoff = current_time - timedelta(days=days_to_wait)
                
                # Check if enough time has passed
                if reference_time < cutoff:
                    users_needing_reminder.append(user)
        else:
            # Fixed interval nudges (old behavior)
            hours_before_nudge = int(getenv('HOURS_BEFORE_NUDGE', '12'))
            print(f"[Login Reminders] Fixed interval: every {hours_before_nudge} hours")
            debug_logger.info(f"[Login Reminders] Fixed interval: every {hours_before_nudge} hours")
            
            cutoff_time = current_time - timedelta(hours=hours_before_nudge)
            
            print(f"[Login Reminders] Cutoff time: {cutoff_time.isoformat()}")
            debug_logger.info(f"[Login Reminders] Cutoff time: {cutoff_time.isoformat()}")
            
            # Find users with PENDING_LOGIN or PROVISIONED_NO_LOGIN status who need reminders
            query = {
                "status": {"$in": ["PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]},
                "$and": [
                    {
                        "$or": [
                            {"credentials_sent_at": {"$lt": cutoff_time}},
                            {"provisioned_at": {"$lt": cutoff_time}},
                            {"credentials_sent_at": {"$exists": False}, "provisioned_at": {"$lt": cutoff_time}}
                        ]
                    },
                    {
                        "$or": [
                            {"last_login_reminder_sent_at": {"$exists": False}},
                            {"last_login_reminder_sent_at": {"$lt": cutoff_time}}
                        ]
                    }
                ]
            }
            
            print(f"[Login Reminders] Query: {query}")
            debug_logger.info(f"[Login Reminders] Query: {query}")
            
            users_needing_reminder = list(db.pending_members.find(query))
        
        print(f"[Login Reminders] Found {len(users_needing_reminder)} users needing login reminders")
        debug_logger.info(f"[Login Reminders] Found {len(users_needing_reminder)} users needing login reminders")
        
        if users_needing_reminder:
            print(f"[Login Reminders] Sample users needing reminders (first 5):")
            debug_logger.info(f"[Login Reminders] Sample users needing reminders (first 5):")
            for i, user in enumerate(users_needing_reminder[:5]):
                capid = user.get("CAPID")
                email = user.get("contact_email") or user.get("Email") or user.get("email")
                credentials_sent = user.get("credentials_sent_at")
                provisioned = user.get("provisioned_at")
                last_reminder = user.get("last_login_reminder_sent_at")
                status = user.get("status")
                print(f"  [{i+1}] CAPID: {capid}, Email: {email}, Status: {status}, Credentials_Sent: {credentials_sent}, Provisioned: {provisioned}, Last_Reminder: {last_reminder}")
                debug_logger.info(f"  [{i+1}] CAPID: {capid}, Email: {email}, Status: {status}, Credentials_Sent: {credentials_sent}, Provisioned: {provisioned}, Last_Reminder: {last_reminder}")
        
        if not users_needing_reminder:
            print("[Login Reminders] No users need login reminders at this time")
            debug_logger.info("[Login Reminders] No users need login reminders at this time")
            return
        
        # Send reminders
        success_count = 0
        failed_count = 0
        
        for user in users_needing_reminder:
            capid = user.get("CAPID")
            workspace_email = user.get("workspace_email")
            from utils.secrets_crypto import decrypt_secret
            password = decrypt_secret(user.get("workspace_password") or "")
            contact_email = user.get("contact_email") or user.get("Email") or user.get("email")
            
            if not workspace_email or not password or not contact_email:
                # Only log to debug logger, don't spam console
                debug_logger.warning(f"[Login Reminders] Skipping CAPID {capid} - missing required data")
                continue
            
            debug_logger.info(f"[Login Reminders] Processing CAPID {capid}...")
            
            try:
                # Generate credentials link token
                token = get_or_create_token(capid, "PROVISION")
                # Build URL manually since we're in a background thread
                base_url = getenv("BASE_URL", "http://127.0.0.1:5000")
                provision_link = f"{base_url}/credentials/{token}"
                
                debug_logger.info(f"[Login Reminders]   Sending login reminder to {contact_email}")
                
                send_login_reminder(
                    capid=capid,
                    workspace_email=workspace_email,
                    password=password,
                    recipient_email=contact_email,
                    provision_link=provision_link
                )
                debug_logger.info(f"[Login Reminders]   ✓ Email sent successfully to {contact_email} for CAPID {capid}")
                
                # Update reminder tracking
                db.pending_members.update_one(
                    {"CAPID": capid},
                    {
                        "$set": {"last_login_reminder_sent_at": datetime.utcnow()},
                        "$inc": {"login_reminder_count": 1}
                    }
                )
                
                success_count += 1
                
            except Exception as e:
                print(f"[Login Reminders] ✗ ERROR: CAPID {capid} - {e}")
                debug_logger.error(f"[Login Reminders] Failed to send reminder to CAPID {capid}: {e}", exc_info=True)
                try:
                    from utils.admin_logging import log_failed_operation
                    log_failed_operation("system", "send_login_reminder", f"Failed to send login reminder for CAPID {capid} to {contact_email}: {e}")
                except:
                    pass
                failed_count += 1
        
        print(f"[Login Reminders] Summary: {success_count} sent successfully, {failed_count} failed")
        debug_logger.info(f"[Login Reminders] Summary: {success_count} sent successfully, {failed_count} failed")
        print("=" * 80)
        debug_logger.info("=" * 80)
    
    if failed_count > 0:
        print(f"[Login Reminders] ✗ Failed to send {failed_count} login reminders")


def scheduler_loop(app):
    """
    Hourly loop: cleanup tokens, requeue expired TOS users, send TOS reminders,
    send login reminders, and purge old log entries.
    NOTE: Sync is now handled by capwatch_monitor_loop (triggered by new CAPWATCH data).
    """
    from flask import current_app

    while not _shutdown_flag.is_set():
        print("[Scheduler] Running background tasks...")
        try:
            with app.app_context():
                cleanup_expired_tokens()
                requeue_expired_users()

                # Send TOS reminders (only if auto-nudging is enabled)
                send_tos_reminders(app)

                # Send login reminders (only if auto-nudging is enabled)
                send_login_reminders(app)

                # Purge log entries (MongoDB collections + audit.log) older than LOGFILE_LIFESPAN_DAYS
                try:
                    from utils.admin_logging import purge_old_log_entries
                    from utils.audit_log import trim_audit_log
                    purge_old_log_entries()
                    trim_audit_log()
                except Exception as log_purge_err:
                    print(f"[Scheduler] Log purge error: {log_purge_err}")

        except Exception as e:
            print(f"[Scheduler] Error: {e}")
            current_app.logger.error(f"[Scheduler] Error in scheduler loop: {e}", exc_info=True)
        print(f"[Scheduler] Sleeping {INTERVAL_SECONDS} seconds...")
        
        # Sleep in small chunks to allow for quick shutdown
        for _ in range(INTERVAL_SECONDS // 10):
            if _shutdown_flag.is_set():
                break
            time.sleep(10)
    
    print("[Scheduler] Scheduler thread shutting down...")


def login_watcher_loop(app):
    """
    Every 2 minutes: check TOS acceptances, promote users who've logged in,
    manage grace periods, and handle automated provisioning workflow.
    """
    cycle_count = 0
    while not _shutdown_flag.is_set():
        cycle_count += 1
        print(f"[WatchDog] Cycle {cycle_count} - Starting automated workflow cycle...")
        print(f"[WatchDog] Cycle {cycle_count} - Checking TOS acceptances, logins, and grace periods...")
        
        try:
            with app.app_context():
                check_pending_logins()
        except Exception as e:
            print(f"[WatchDog] Cycle {cycle_count} - ERROR: {e}")
        
        print(f"[WatchDog] Cycle {cycle_count} - Automated workflow cycle completed")
        print(f"[WatchDog] Cycle {cycle_count} - Sleeping {LOGIN_CHECK_SECONDS} seconds until next cycle...")
        
        # Sleep in small chunks to allow for quick shutdown
        for _ in range(LOGIN_CHECK_SECONDS // 10):
            if _shutdown_flag.is_set():
                break
            time.sleep(10)
    
    print("[WatchDog] WatchDog thread shutting down...")


def process_ou_moves(app, db):
    """
    Process automatic OU moves for users who are in Unit "000" or no longer in CAPWATCH.
    Always identifies inactive users, but only moves them if Auto OU-Move toggle is enabled.
    Always moves users back to root OU if they reappear in CAPWATCH and are not in Unit "000" (regardless of toggle).
    """
    from utils.google_workspace import get_workspace_users, move_user_to_ou
    from utils.debug_logger import get_debug_logger
    from utils.admin_logging import log_activity
    from utils.capwatch_monitor import is_auto_ou_move_enabled
    from utils.mail import send_inactive_notice, send_reactivate_notice
    from data.sync import load_capwatch_data
    from datetime import datetime
    import os
    
    debug_logger = get_debug_logger()
    debug_logger.info("=== PROCESS_OU_MOVES STARTED ===")
    
    # Check if Auto OU-Move is enabled
    auto_move_enabled = is_auto_ou_move_enabled()
    debug_logger.info(f"Auto OU-Move toggle: {'ENABLED' if auto_move_enabled else 'DISABLED'}")
    print(f"[Auto-OU Move] Auto OU-Move toggle: {'ENABLED' if auto_move_enabled else 'DISABLED'}")
    
    # Target OUs (override in .env if your Workspace tree differs)
    from utils.env_config import get_inactive_ou, get_deceased_ou, get_retired_ou
    INACTIVE_OU = get_inactive_ou()
    DECEASED_OU = get_deceased_ou()
    RETIRED_OU = get_retired_ou()
    ROOT_OU = "/"
    
    # Load CAPWATCH data to check current member status
    cap_dir = os.getenv("CAPWATCH_DIR", os.getcwd())
    members, _ = load_capwatch_data(cap_dir)
    
    # Build a map of all members by CAPID (for type checking)
    all_members_by_capid = {
        str(m["CAPID"]): m
        for m in members
    }
    
    # Build a set of CAPIDs currently in CAPWATCH (excluding Unit "000")
    # Only include SENIOR and FIFTY YEAR types (exclude CADET)
    capwatch_capids = {
        str(m["CAPID"]): m.get("Unit", "")
        for m in members
        if m.get("Type") in ("SENIOR", "FIFTY YEAR")
        and m.get("MbrStatus") == "ACTIVE"
        and m.get("Unit") != "000"
    }
    
    # Build a set of CAPIDs in Unit "000"
    # Only include SENIOR and FIFTY YEAR types (exclude CADET)
    unit_000_capids = {
        str(m["CAPID"])
        for m in members
        if m.get("Type") in ("SENIOR", "FIFTY YEAR")
        and m.get("MbrStatus") == "ACTIVE"
        and m.get("Unit") == "000"
    }
    
    debug_logger.info(f"CAPWATCH data: {len(capwatch_capids)} active members (not Unit 000), {len(unit_000_capids)} in Unit 000")
    
    # Get all matched/provisioned users from match_results
    matched_users = list(db.match_results.find({}))
    debug_logger.info(f"Found {len(matched_users)} matched users in match_results")
    
    # Get workspace users to find their emails
    workspace_users = get_workspace_users()
    capid_to_email = {}
    capid_to_workspace_user = {}
    for user in workspace_users:
        primary_email = user.get("primaryEmail", "")
        if not primary_email:
            continue
        capid = (
            user.get("customSchemas", {})
            .get("CAP", {})
            .get("CAPID")
        )
        if capid:
            capid_to_email[str(capid)] = primary_email
            capid_to_workspace_user[str(capid)] = user
    
    moved_to_inactive = []
    moved_back_to_root = []
    
    # Check each matched user
    for match in matched_users:
        capid = str(match.get("capid", ""))
        if not capid:
            continue
        
        workspace_email = capid_to_email.get(capid)
        if not workspace_email:
            # User doesn't have a workspace account yet, skip
            continue
        
        workspace_user = capid_to_workspace_user.get(capid)
        if not workspace_user:
            continue
        
        # Only process users that have CAPID in custom schema (skip manually provisioned users)
        user_capid = (
            workspace_user.get("customSchemas", {})
            .get("CAP", {})
            .get("CAPID")
        )
        if not user_capid or str(user_capid) != capid:
            # User doesn't have CAPID in custom schema or it doesn't match, skip
            debug_logger.info(f"Skipping {workspace_email} - no CAPID in custom schema or mismatch (schema: {user_capid}, expected: {capid})")
            continue
        
        # Check if this member is a CADET - skip CADETs as they're not managed by this system
        member_data = all_members_by_capid.get(capid)
        if member_data:
            member_type = member_data.get("Type", "")
            if member_type == "CADET":
                debug_logger.info(f"Skipping {workspace_email} (CAPID {capid}) - CADET type members are not managed by this system")
                continue
        
        current_ou = workspace_user.get("orgUnitPath", "/")
        
        # Skip users in Deceased or Retired OUs - these are permanent statuses set by admins
        # and should not be touched by automatic OU management
        if current_ou in [DECEASED_OU, RETIRED_OU]:
            debug_logger.info(f"Skipping CAPID {capid} ({workspace_email}) - in permanent status OU: {current_ou}")
            continue
        
        # Check if user should be moved back to root OU FIRST
        # (they are currently in Inactive OU but are now back in CAPWATCH and not in Unit 000)
        # NOTE: Moving back from inactive always happens automatically, regardless of toggle
        # This check must come BEFORE the check to move TO inactive
        is_in_capwatch = capid in capwatch_capids
        is_in_inactive_ou = current_ou == INACTIVE_OU
        
        # Only log if action needed (not for every member check)
        
        if is_in_capwatch and is_in_inactive_ou:
            # Move back to root OU (always automatic, regardless of Auto OU-Move toggle)
            member_unit = capwatch_capids.get(capid, "UNKNOWN")
            debug_logger.info(f"ATTEMPTING REACTIVATION: CAPID {capid} ({workspace_email}) - Currently in Inactive OU, now in CAPWATCH with Unit {member_unit}, moving back to root OU")
            print(f"[Auto-OU Move] Moving {workspace_email} (CAPID {capid}) back to root OU - User reappeared in CAPWATCH")
            
            reactivation_result = move_user_to_ou(workspace_email, ROOT_OU)
            if reactivation_result:
                debug_logger.info(f"SUCCESS: Reactivated CAPID {capid} ({workspace_email}) - moved from {current_ou} to root OU")
            else:
                debug_logger.error(f"FAILED: Could not reactivate CAPID {capid} ({workspace_email}) - move from {current_ou} to root OU failed")
            
            if reactivation_result:
                moved_back_to_root.append({
                    "capid": capid,
                    "email": workspace_email,
                    "moved_at": datetime.utcnow(),
                    "from_ou": INACTIVE_OU,
                    "to_ou": ROOT_OU
                })
                
                # Record in MongoDB
                db.ou_moves.insert_one({
                    "capid": capid,
                    "email": workspace_email,
                    "reason": "Reappeared in CAPWATCH (not in Unit 000)",
                    "moved_at": datetime.utcnow(),
                    "from_ou": INACTIVE_OU,
                    "to_ou": ROOT_OU,
                    "direction": "to_root",
                    "moved": True
                })
                
                # Send reactivate notice email
                try:
                    member_data = all_members_by_capid.get(capid, {})
                    first_name = member_data.get("NameFirst", "")
                    last_name = member_data.get("NameLast", "")
                    rank = member_data.get("Rank", "")
                    
                    # Get contact email from multiple sources (CAPWATCH is source of truth)
                    contact_email = ""
                    
                    # 1. Try current CAPWATCH data first (source of truth)
                    contact_email = member_data.get("Email", "")
                    
                    # 2. If not in CAPWATCH, try workspace user's secondary email (set during provisioning)
                    if not contact_email:
                        workspace_emails = workspace_user.get("emails", [])
                        for email_obj in workspace_emails:
                            if email_obj.get("type") == "work" and email_obj.get("address"):
                                contact_email = email_obj["address"]
                                break
                    
                    # 3. If still no contact email, look up stored email from previous ou_moves
                    if not contact_email:
                        previous_move = db.ou_moves.find_one(
                            {"capid": capid, "member_info.contact_email": {"$exists": True, "$ne": ""}},
                            sort=[("moved_at", -1)]
                        )
                        if previous_move and previous_move.get("member_info", {}).get("contact_email"):
                            contact_email = previous_move["member_info"]["contact_email"]
                    
                    # Send reactivate notice (one email to member with workspace BCC'd, one to IT)
                    send_reactivate_notice(
                        capid=capid,
                        first_name=first_name,
                        last_name=last_name,
                        rank=rank,
                        workspace_email=workspace_email,
                        contact_email=contact_email
                    )
                    
                    # Log reactivation (emails sent automatically by send_reactivate_notice)
                    debug_logger.info(f"Reactivated CAPID {capid} ({workspace_email}) - reactivate notice sent")
                except Exception as email_error:
                    debug_logger.error(f"Error sending reactivate notice email for CAPID {capid}: {email_error}")
                    try:
                        from utils.admin_logging import log_failed_operation
                        log_failed_operation("system", "send_reactivate_notice", f"Failed to send reactivate notice email for CAPID {capid}: {email_error}")
                    except:
                        pass
                
                # Log activity
                try:
                    log_activity(
                        "system",
                        "ou_move",
                        f"Moved {workspace_email} (CAPID {capid}) back to root OU - User reappeared in CAPWATCH",
                        {"capid": capid, "email": workspace_email, "to_ou": ROOT_OU}
                    )
                except Exception as log_error:
                    debug_logger.error(f"Error logging OU move activity: {log_error}")
                
                # Skip the rest of the logic for this user (already handled)
                continue
            else:
                # Failed to move user back to root OU
                debug_logger.error(f"Failed to move {workspace_email} (CAPID {capid}) back to root OU")
                print(f"[Auto-OU Move] ✗ Failed to move {workspace_email} (CAPID {capid}) back to root OU")
                try:
                    from utils.admin_logging import log_failed_operation
                    log_failed_operation("system", "move_user_to_root_ou", f"Failed to move {workspace_email} (CAPID {capid}) back to root OU - User reappeared in CAPWATCH")
                except:
                    pass
        
        # Check if user should be moved to Inactive OU
        should_move_to_inactive = False
        reason = ""
        
        if capid in unit_000_capids:
            should_move_to_inactive = True
            reason = "Unit 000"
        elif capid not in capwatch_capids:
            # User is not in CAPWATCH at all (or not in active members)
            should_move_to_inactive = True
            reason = "Not in CAPWATCH"
        
        if should_move_to_inactive and current_ou != INACTIVE_OU:
            # Always identify inactive users (record them)
            # Check if we already have a pending record for this user
            existing_pending = db.ou_moves.find_one({
                "capid": capid,
                "direction": "to_inactive",
                "to_ou": INACTIVE_OU,
                "moved_at": {"$exists": True}
            }, sort=[("moved_at", -1)])
            
            # Only record if this is a new identification or if we're about to move
            if not existing_pending or auto_move_enabled:
                # Store member info at time of move (in case they disappear from CAPWATCH later)
                member_info_at_move = {}
                if member_data:
                    member_info_at_move = {
                        "first_name": member_data.get("NameFirst", ""),
                        "last_name": member_data.get("NameLast", ""),
                        "rank": member_data.get("Rank", ""),
                        "unit": member_data.get("Unit", ""),
                        "contact_email": member_data.get("Email", "")
                    }
                else:
                    # Try to get from workspace user name as fallback
                    user_name = workspace_user.get("name", {})
                    member_info_at_move = {
                        "first_name": user_name.get("givenName", "").split()[-1] if user_name.get("givenName") else "",
                        "last_name": user_name.get("familyName", ""),
                        "rank": "",
                        "unit": ""
                    }
                
                # Record identification/move in MongoDB
                move_record = {
                    "capid": capid,
                    "email": workspace_email,
                    "reason": reason,
                    "moved_at": datetime.utcnow(),
                    "from_ou": current_ou,
                    "to_ou": INACTIVE_OU,
                    "direction": "to_inactive",
                    "auto_move_enabled": auto_move_enabled,
                    "member_info": member_info_at_move
                }
                
                if auto_move_enabled:
                    # Actually move the user
                    debug_logger.info(f"ATTEMPTING MOVE: CAPID {capid} ({workspace_email}) to Inactive OU - Reason: {reason}, From OU: {current_ou}")
                    print(f"[Auto-OU Move] Moving {workspace_email} (CAPID {capid}) to Inactive OU - Reason: {reason}")
                    
                    move_result = move_user_to_ou(workspace_email, INACTIVE_OU)
                    if move_result:
                        debug_logger.info(f"SUCCESS: Moved CAPID {capid} ({workspace_email}) to Inactive OU")
                    else:
                        debug_logger.error(f"FAILED: Could not move CAPID {capid} ({workspace_email}) to Inactive OU")
                    
                    if move_result:
                        move_record["moved"] = True
                        moved_to_inactive.append({
                            "capid": capid,
                            "email": workspace_email,
                            "reason": reason,
                            "moved_at": datetime.utcnow(),
                            "from_ou": current_ou,
                            "to_ou": INACTIVE_OU
                        })
                        
                        # Send inactive notice email
                        try:
                            # Get name and rank - prioritize based on reason
                            member_data = all_members_by_capid.get(capid, {})
                            first_name = ""
                            last_name = ""
                            rank = ""
                            contact_email = ""
                            
                            if reason == "Not in CAPWATCH":
                                # Member is NOT in CAPWATCH - workspace user is the PRIMARY source
                                # (They have a workspace account but aren't in CAPWATCH anymore)
                                ws_name = workspace_user.get("name", {})
                                ws_given_name = ws_name.get("givenName", "").strip()
                                ws_family_name = ws_name.get("familyName", "").strip()
                                
                                # Extract last name from familyName
                                if ws_family_name:
                                    last_name = ws_family_name
                                
                                # Extract first name and rank from givenName
                                if ws_given_name:
                                    ws_given_name_clean = ws_given_name
                                    
                                    # Check for "Ch " prefix first (Chaplain duty position)
                                    has_ch_prefix = False
                                    if ws_given_name_clean.startswith("Ch "):
                                        has_ch_prefix = True
                                        ws_given_name_clean = ws_given_name_clean[3:].strip()  # Remove "Ch " to check for rank
                                    
                                    # Extract rank prefix
                                    ranks_list = ["Capt", "Lt Col", "Col", "Maj", "1st Lt", "2nd Lt", "SM", "MSgt", "TSgt", "SSgt", "CMSgt", "Chief"]
                                    rank_found = None
                                    for r in ranks_list:
                                        if ws_given_name_clean.startswith(f"{r} "):
                                            rank_found = r
                                            ws_given_name_clean = ws_given_name_clean[len(r):].strip()
                                            break
                                    
                                    # Build rank string (include "Ch " prefix if present)
                                    if rank_found:
                                        if has_ch_prefix:
                                            rank = f"Ch {rank_found}"  # Include "Ch " prefix in rank (e.g., "Ch Maj")
                                        else:
                                            rank = rank_found  # Just the rank (e.g., "Maj")
                                    
                                    # What's left is the first name (could be nickname)
                                    first_name = ws_given_name_clean if ws_given_name_clean else ""
                                
                                # Try previous move records as fallback if workspace extraction didn't work
                                if not first_name or not last_name:
                                    previous_move = db.ou_moves.find_one(
                                        {"capid": capid, "member_info.first_name": {"$exists": True, "$ne": ""}},
                                        sort=[("moved_at", -1)]
                                    )
                                    if previous_move and previous_move.get("member_info"):
                                        if not first_name:
                                            first_name = previous_move["member_info"].get("first_name", "")
                                        if not last_name:
                                            last_name = previous_move["member_info"].get("last_name", "")
                                        if not rank:
                                            rank = previous_move["member_info"].get("rank", "")
                                
                                # Get contact email - try workspace secondary email first
                                workspace_emails = workspace_user.get("emails", [])
                                for email_obj in workspace_emails:
                                    if email_obj.get("type") == "work" and email_obj.get("address"):
                                        contact_email = email_obj["address"]
                                        break
                                
                                # Fallback to previous move records for contact email
                                if not contact_email:
                                    previous_move = db.ou_moves.find_one(
                                        {"capid": capid, "member_info.contact_email": {"$exists": True, "$ne": ""}},
                                        sort=[("moved_at", -1)]
                                    )
                                    if previous_move and previous_move.get("member_info", {}).get("contact_email"):
                                        contact_email = previous_move["member_info"]["contact_email"]
                            
                            else:
                                # Reason is "Unit 000" - member IS in CAPWATCH, so CAPWATCH is primary source
                                first_name = member_data.get("NameFirst", "")
                                last_name = member_data.get("NameLast", "")
                                rank = member_data.get("Rank", "")
                                contact_email = member_data.get("Email", "")
                                
                                # If missing from CAPWATCH, try previous move records
                                if not first_name or not last_name or not rank:
                                    previous_move = db.ou_moves.find_one(
                                        {"capid": capid, "member_info.first_name": {"$exists": True, "$ne": ""}},
                                        sort=[("moved_at", -1)]
                                    )
                                    if previous_move and previous_move.get("member_info"):
                                        if not first_name:
                                            first_name = previous_move["member_info"].get("first_name", "")
                                        if not last_name:
                                            last_name = previous_move["member_info"].get("last_name", "")
                                        if not rank:
                                            rank = previous_move["member_info"].get("rank", "")
                                
                                # If still missing, extract from workspace user as fallback
                                if not first_name or not last_name or not rank:
                                    ws_name = workspace_user.get("name", {})
                                    ws_given_name = ws_name.get("givenName", "").strip()
                                    ws_family_name = ws_name.get("familyName", "").strip()
                                    
                                    if ws_family_name and not last_name:
                                        last_name = ws_family_name
                                    
                                    if ws_given_name:
                                        ws_given_name_clean = ws_given_name
                                        
                                        # Check for "Ch " prefix first
                                        has_ch_prefix = False
                                        if ws_given_name_clean.startswith("Ch "):
                                            has_ch_prefix = True
                                            ws_given_name_clean = ws_given_name_clean[3:].strip()
                                        
                                        # Extract rank prefix
                                        if not rank:
                                            ranks_list = ["Capt", "Lt Col", "Col", "Maj", "1st Lt", "2nd Lt", "SM", "MSgt", "TSgt", "SSgt", "CMSgt", "Chief"]
                                            rank_found = None
                                            for r in ranks_list:
                                                if ws_given_name_clean.startswith(f"{r} "):
                                                    rank_found = r
                                                    break
                                            
                                            if rank_found:
                                                if has_ch_prefix:
                                                    rank = f"Ch {rank_found}"
                                                else:
                                                    rank = rank_found
                                        
                                        # Extract first name if missing
                                        if not first_name:
                                            ranks_list = ["Capt", "Lt Col", "Col", "Maj", "1st Lt", "2nd Lt", "SM", "MSgt", "TSgt", "SSgt", "CMSgt", "Chief"]
                                            for r in ranks_list:
                                                if ws_given_name_clean.startswith(f"{r} "):
                                                    ws_given_name_clean = ws_given_name_clean[len(r):].strip()
                                                    break
                                            
                                            first_name = ws_given_name_clean if ws_given_name_clean else first_name
                                
                                # Get contact email - try workspace secondary email if missing
                                if not contact_email:
                                    workspace_emails = workspace_user.get("emails", [])
                                    for email_obj in workspace_emails:
                                        if email_obj.get("type") == "work" and email_obj.get("address"):
                                            contact_email = email_obj["address"]
                                            break
                                
                                # Fallback to previous move records for contact email
                                if not contact_email:
                                    previous_move = db.ou_moves.find_one(
                                        {"capid": capid, "member_info.contact_email": {"$exists": True, "$ne": ""}},
                                        sort=[("moved_at", -1)]
                                    )
                                    if previous_move and previous_move.get("member_info", {}).get("contact_email"):
                                        contact_email = previous_move["member_info"]["contact_email"]
                            ws_name = workspace_user.get("name", {})
                            ws_given_name = ws_name.get("givenName", "").strip()
                            ws_family_name = ws_name.get("familyName", "").strip()
                            
                            # Extract last name from familyName if missing
                            if ws_family_name and not last_name:
                                last_name = ws_family_name
                            
                            # Extract first name and rank from givenName if missing
                            if ws_given_name:
                                ws_given_name_clean = ws_given_name
                                
                                # Check for "Ch " prefix first (Chaplain duty position)
                                has_ch_prefix = False
                                if ws_given_name_clean.startswith("Ch "):
                                    has_ch_prefix = True
                                    ws_given_name_clean = ws_given_name_clean[3:].strip()  # Remove "Ch " to check for rank
                                
                                # Extract rank prefix (even if first_name already exists, extract rank if missing)
                                if not rank:
                                    ranks_list = ["Capt", "Lt Col", "Col", "Maj", "1st Lt", "2nd Lt", "SM", "MSgt", "TSgt", "SSgt", "CMSgt", "Chief"]
                                    rank_found = None
                                    for r in ranks_list:
                                        if ws_given_name_clean.startswith(f"{r} "):
                                            rank_found = r
                                            break
                                    
                                    # Build rank string (include "Ch " prefix if present)
                                    if rank_found:
                                        if has_ch_prefix:
                                            rank = f"Ch {rank_found}"  # Include "Ch " prefix in rank (e.g., "Ch Maj")
                                        else:
                                            rank = rank_found  # Just the rank (e.g., "Maj")
                                
                                # Extract first name if missing (after removing "Ch " and rank)
                                if not first_name:
                                    # Remove rank prefix from givenName to get first name
                                    ranks_list = ["Capt", "Lt Col", "Col", "Maj", "1st Lt", "2nd Lt", "SM", "MSgt", "TSgt", "SSgt", "CMSgt", "Chief"]
                                    for r in ranks_list:
                                        if ws_given_name_clean.startswith(f"{r} "):
                                            ws_given_name_clean = ws_given_name_clean[len(r):].strip()
                                            break
                                    
                                    # What's left is the first name (could be nickname)
                                    first_name = ws_given_name_clean if ws_given_name_clean else first_name
                            
                            # Send inactive notice (one email to member with workspace BCC'd, one to IT)
                            send_inactive_notice(
                                capid=capid,
                                first_name=first_name,
                                last_name=last_name,
                                rank=rank,
                                workspace_email=workspace_email,
                                contact_email=contact_email,
                                reason=reason
                            )
                            
                            # Log move (emails sent automatically by send_inactive_notice)
                            debug_logger.info(f"Moved CAPID {capid} ({workspace_email}) to Inactive OU - inactive notice sent")
                        except Exception as email_error:
                            debug_logger.error(f"Error sending inactive notice email for CAPID {capid}: {email_error}")
                            try:
                                from utils.admin_logging import log_failed_operation
                                log_failed_operation("system", "send_inactive_notice", f"Failed to send inactive notice email for CAPID {capid}: {email_error}")
                            except:
                                pass
                    else:
                        move_record["moved"] = False
                        debug_logger.error(f"Failed to move {workspace_email} (CAPID {capid}) to Inactive OU")
                        try:
                            from utils.admin_logging import log_failed_operation
                            log_failed_operation("system", "move_user_to_inactive_ou", f"Failed to move {workspace_email} (CAPID {capid}) to Inactive OU")
                        except:
                            pass
                else:
                    # Just identify, don't move
                    move_record["moved"] = False
                    debug_logger.info(f"Identified CAPID {capid} ({workspace_email}) for Inactive OU - Reason: {reason} (Auto-Move disabled)")
                    print(f"[Auto-OU Move] Identified {workspace_email} (CAPID {capid}) for Inactive OU - Reason: {reason} (Auto-Move disabled)")
                
                # Record in MongoDB
                db.ou_moves.insert_one(move_record)
                
                # Log activity
                try:
                    action = "Moved" if auto_move_enabled and move_record.get("moved") else "Identified"
                    log_activity(
                        "system",
                        "ou_move" if move_record.get("moved") else "ou_identification",
                        f"{action} {workspace_email} (CAPID {capid}) for Inactive OU - Reason: {reason}",
                        {"capid": capid, "email": workspace_email, "reason": reason, "to_ou": INACTIVE_OU, "moved": move_record.get("moved", False)}
                    )
                except Exception as log_error:
                    debug_logger.error(f"Error logging OU move activity: {log_error}")
    
    debug_logger.info(f"=== PROCESS_OU_MOVES COMPLETED ===")
    debug_logger.info(f"Moved {len(moved_to_inactive)} users to Inactive OU")
    debug_logger.info(f"Moved {len(moved_back_to_root)} users back to root OU")
    print(f"[Auto-OU Move] Completed: {len(moved_to_inactive)} moved to Inactive, {len(moved_back_to_root)} moved back to root")


def capwatch_monitor_loop(app):
    """
    Every 30 minutes:
    1. Check for new CAPWATCH data and sync if found
    2. If auto-provisioning is enabled, auto-provision up to 10 unmatched members (highest CAPIDs)
    """
    from utils.capwatch_monitor import (
        has_new_capwatch_data,
        is_auto_provision_enabled,
        update_last_seen_download_date,
        get_download_date_from_file
    )
    from utils.db import get_db
    from data.sync import sync_all, _build_email_lookup
    from utils.tokens import get_or_create_token
    from utils.mail import send_token_link
    from utils.debug_logger import (
        get_debug_logger,
        log_provisioning_step,
        log_provisioning_error,
        log_provisioning_success,
        log_database_operation,
    )
    from datetime import datetime
    
    # Skip first cycle on startup to avoid unnecessary API calls during development
    first_run = True
    
    cycle_count = 0
    while not _shutdown_flag.is_set():
        cycle_count += 1
        
        # Skip first cycle
        if first_run:
            print(f"\n[CapwatchMonitor] Skipping Cycle 1 (startup - avoiding unnecessary API calls)")
            print(f"[CapwatchMonitor] Will begin monitoring on Cycle 2 in {CAPWATCH_MONITOR_SECONDS} seconds\n")
            first_run = False
            
            # Sleep before continuing
            for _ in range(CAPWATCH_MONITOR_SECONDS // 10):
                if _shutdown_flag.is_set():
                    break
                time.sleep(10)
            continue
        
        print(f"\n[CapwatchMonitor] ====== Cycle {cycle_count} START ======")
        debug = get_debug_logger()
        debug.info(f"====== CAPWATCH MONITOR CYCLE {cycle_count} START =====")
        
        try:
            with app.app_context():
                db = get_db()
                synced_this_cycle = False
                
                # STEP 1: Always check for new CAPWATCH data (sync if found)
                print(f"[CapwatchMonitor] Checking for new CAPWATCH data...")
                debug.info("[CapwatchMonitor] Checking for new CAPWATCH data...")
                if has_new_capwatch_data():
                    print(f"[CapwatchMonitor] ✓ NEW CAPWATCH DATA DETECTED!")
                    debug.info("[CapwatchMonitor] ✓ NEW CAPWATCH DATA DETECTED!")
                    print(f"[CapwatchMonitor] Running automatic sync...")
                    debug.info("[CapwatchMonitor] Running automatic sync...")
                    
                    sync_results = sync_all()
                    if sync_results:
                        print(f"[CapwatchMonitor] ✓ Sync completed successfully")
                        debug.info("[CapwatchMonitor] ✓ Sync completed successfully")
                        synced_this_cycle = True
                        
                        # Update last seen download date
                        current_date = get_download_date_from_file()
                        if current_date:
                            update_last_seen_download_date(current_date)
                            debug.info(f"[CapwatchMonitor] Updated last seen download date: {current_date}")
                            
                            # Log CAPWATCH update to activity log
                            try:
                                from utils.admin_logging import log_activity
                                log_activity(
                                    "system",
                                    "capwatch_update",
                                    f"CAPWATCH data updated - Download date: {current_date}",
                                    {"download_date": current_date}
                                )
                            except Exception as log_error:
                                print(f"[CapwatchMonitor] Error logging activity: {log_error}")
                            
                            # STEP 1.6: Detect and fix name changes for never-logged-in users
                            print(f"[CapwatchMonitor] Checking for name changes (never-logged-in accounts)...")
                            debug.info("[CapwatchMonitor] Checking for name changes (never-logged-in accounts)...")
                            try:
                                from utils.name_change_detection import detect_and_fix_name_changes
                                detect_and_fix_name_changes(app, db)
                            except Exception as name_change_error:
                                print(f"[CapwatchMonitor] Error detecting name changes: {name_change_error}")
                                debug.error(f"[CapwatchMonitor] Error detecting name changes: {name_change_error}")

                            # STEP 1.7: Align Workspace givenName ranks / chaplain prefixes with CAPWATCH
                            print(f"[CapwatchMonitor] Starting post-sync rank/chaplain sweep...")
                            debug.info("[CapwatchMonitor] Starting post-sync rank/chaplain sweep...")
                            try:
                                from utils.rank_sweep import run_rank_sweep
                                sweep_stats = run_rank_sweep()
                                print(f"[CapwatchMonitor] Rank/chaplain sweep complete: {sweep_stats}")
                                debug.info(f"[CapwatchMonitor] Rank/chaplain sweep complete: {sweep_stats}")
                            except Exception as rank_sweep_error:
                                print(f"[CapwatchMonitor] Error in rank/chaplain sweep: {rank_sweep_error}")
                                debug.error(f"[CapwatchMonitor] Error in rank/chaplain sweep: {rank_sweep_error}")
                    else:
                        print(f"[CapwatchMonitor] ✗ Sync failed")
                        debug.error("[CapwatchMonitor] ✗ Sync failed")
                else:
                    print(f"[CapwatchMonitor] No new CAPWATCH data (same as before)")
                    debug.info("[CapwatchMonitor] No new CAPWATCH data (same as before)")
                
                # STEP 1.5: ALWAYS process OU moves every cycle (not just when new data is detected)
                # This ensures users who return to CAPWATCH are moved back from Inactive OU
                # even if CAPWATCH file hasn't been updated since they returned
                # This also ensures pending moves (like Unit 000) are processed even when no new CAPWATCH data arrives
                print(f"[CapwatchMonitor] Processing OU moves (checking for reactivations and identifying inactive users)...")
                debug.info("[CapwatchMonitor] Processing OU moves (checking for reactivations and identifying inactive users)...")
                try:
                    process_ou_moves(app, db)
                except Exception as ou_error:
                    print(f"[CapwatchMonitor] Error processing OU moves: {ou_error}")
                    debug.error(f"[CapwatchMonitor] Error processing OU moves: {ou_error}")
                
                # STEP 2: Auto-provision if enabled (always runs every cycle, not just after sync)
                auto_provision_enabled = is_auto_provision_enabled()
                if not auto_provision_enabled:
                    print(f"[CapwatchMonitor] Auto-provisioning toggle is OFF - skipping provisioning")
                    debug.info("[CapwatchMonitor] Auto-provisioning toggle is OFF - skipping provisioning")
                else:
                    print(f"[CapwatchMonitor] Auto-provisioning toggle is ON - processing unmatched members...")
                    debug.info("[CapwatchMonitor] Auto-provisioning toggle is ON - processing unmatched members...")
                    
                    # Find unmatched members (exclude users who have already been sent TOS or are in progress)
                    # Also exclude users who are already provisioned (in match_results)
                    provisioned_capids = set(
                        str(m.get("capid", "")) 
                        for m in db.match_results.find({}, {"capid": 1})
                        if m.get("capid")
                    )
                    
                    # Also check Google Workspace for users who already have accounts
                    # This catches users who were manually provisioned or provisioned outside the normal flow
                    print(f"[CapwatchMonitor] Checking Google Workspace for existing accounts...")
                    debug.info("[CapwatchMonitor] Checking Google Workspace for existing accounts...")
                    try:
                        from utils.google_workspace import get_workspace_users
                        workspace_users = get_workspace_users()
                        workspace_capids = set()
                        for user in workspace_users:
                            capid = (
                                user.get("customSchemas", {})
                                .get("CAP", {})
                                .get("CAPID")
                            )
                            if capid:
                                workspace_capids.add(str(capid))
                        print(f"[CapwatchMonitor] Found {len(workspace_capids)} users with CAPIDs in Google Workspace")
                        debug.info(f"[CapwatchMonitor] Found {len(workspace_capids)} users with CAPIDs in Google Workspace")
                        # Combine both sets
                        all_provisioned_capids = provisioned_capids | workspace_capids
                    except Exception as e:
                        print(f"[CapwatchMonitor] ⚠️  Error checking Google Workspace: {e}")
                        debug.warning(f"[CapwatchMonitor] Error checking Google Workspace: {e}")
                        # Fall back to just match_results if workspace check fails
                        all_provisioned_capids = provisioned_capids
                    
                    unmatched_users = list(db.pending_members.find(
                        {
                            "confirmed": {"$ne": True},
                            "status": {"$nin": ["TOS_SENT", "TOS_ACCEPTED", "PROVISIONING_IN_PROGRESS", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]},  # Exclude users who have been sent TOS, accepted, or are in progress
                            "CAPID": {"$nin": list(all_provisioned_capids)}  # Exclude users who are already provisioned (match_results OR workspace)
                        },
                        {'_id': 0}
                    ))
                    
                    debug.info(f"[CapwatchMonitor] Excluded {len(all_provisioned_capids)} already-provisioned users from auto-provisioning ({len(provisioned_capids)} from match_results, {len(workspace_capids) if 'workspace_capids' in locals() else 0} from workspace)")
                    
                    debug.info(f"[CapwatchMonitor] Found {len(unmatched_users)} total unmatched users")
                    
                    if not unmatched_users:
                        print(f"[CapwatchMonitor] No unmatched users found - nothing to provision")
                        debug.info("[CapwatchMonitor] No unmatched users found - nothing to provision")
                    else:
                        # Sort by CAPID descending (highest first) and take top 10
                        unmatched_users.sort(
                            key=lambda u: int(u["CAPID"]) if str(u.get("CAPID", "")).isdigit() else 0,
                            reverse=True
                        )
                        selected_users = unmatched_users[:10]  # Maximum 10 users
                        
                        print(f"[CapwatchMonitor] Found {len(unmatched_users)} total unmatched users")
                        print(f"[CapwatchMonitor] Auto-provisioning top {len(selected_users)} members (highest CAPIDs)")
                        debug.info(f"[CapwatchMonitor] Auto-provisioning top {len(selected_users)} members (highest CAPIDs) out of {len(unmatched_users)} total")
                        
                        selected_capids = [u["CAPID"] for u in selected_users]
                        print(f"[CapwatchMonitor] Selected CAPIDs: {selected_capids}")
                        debug.info(f"[CapwatchMonitor] Selected CAPIDs: {selected_capids}")
                        
                        # Start automated provisioning for selected users
                        email_lookup = _build_email_lookup()
                        processed_capids = []
                        
                        for user in selected_users:
                            capid = user.get('CAPID')
                            if not capid:
                                continue
                            
                            # Check current status - skip if already TOS_SENT or beyond
                            current_status = user.get("status")
                            if current_status in ["TOS_SENT", "TOS_ACCEPTED", "PROVISIONING_IN_PROGRESS", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]:
                                print(f"[CapwatchMonitor]   CAPID {capid} - ⚠️  Skipping (status: {current_status})")
                                debug.info(f"[CapwatchMonitor] CAPID {capid} - Skipping auto-provision (status: {current_status})")
                                continue
                            
                            try:
                                # Mark as PROVISIONING_INITIATED (only if status allows it - atomic update)
                                result = db.pending_members.update_one(
                                    {
                                        "CAPID": capid,
                                        "status": {"$nin": ["TOS_SENT", "TOS_ACCEPTED", "PROVISIONING_IN_PROGRESS", "PENDING_LOGIN", "PROVISIONED_NO_LOGIN"]}
                                    },
                                    {"$set": {
                                        "status": "PROVISIONING_INITIATED",
                                        "automated_provisioning": True,
                                        "provision_started_at": datetime.utcnow(),
                                        "auto_provision_trigger": "capwatch_monitor"
                                    }}
                                )
                                
                                # If update didn't match, status changed (race condition) - skip
                                if result.matched_count == 0:
                                    print(f"[CapwatchMonitor]   CAPID {capid} - ⚠️  Skipped (status changed during processing)")
                                    debug.warning(f"[CapwatchMonitor] CAPID {capid} - Skipped (status changed during processing)")
                                    continue
                                log_database_operation(
                                    "update_one", "pending_members",
                                    query={"CAPID": capid},
                                    update={"$set": {
                                        "status": "PROVISIONING_INITIATED",
                                        "automated_provisioning": True,
                                        "provision_started_at": "<utc now>",
                                        "auto_provision_trigger": "capwatch_monitor"
                                    }},
                                    result=f"matched={result.matched_count}, modified={result.modified_count}"
                                )
                                
                                # Get contact email
                                candidates = email_lookup.get(capid, [])
                                email = candidates[0] if candidates else None
                                log_provisioning_step("Auto-provision: email lookup", capid=capid, candidates=candidates, selected=email)
                                if not email:
                                    print(f"[CapwatchMonitor]   CAPID {capid} - No email found, marking as failed")
                                    log_provisioning_error("Auto-provision: email lookup", capid, "No contact email found in CAPWATCH data")
                                    db.pending_members.update_one(
                                        {"CAPID": capid},
                                        {"$set": {
                                            "status": "TOS_EMAIL_FAILED",
                                            "last_error": "No contact email found"
                                        }}
                                    )
                                    log_database_operation(
                                        "update_one", "pending_members",
                                        query={"CAPID": capid},
                                        update={"$set": {"status": "TOS_EMAIL_FAILED", "last_error": "No contact email found"}}
                                    )
                                    continue
                                
                                # CRITICAL: Check if user already has a workspace account before sending TOS
                                # This prevents sending TOS to users who were manually provisioned
                                from utils.google_workspace import get_workspace_users
                                try:
                                    workspace_users = get_workspace_users()
                                    has_workspace_account = False
                                    workspace_email = None
                                    for ws_user in workspace_users:
                                        ws_capid = (
                                            ws_user.get("customSchemas", {})
                                            .get("CAP", {})
                                            .get("CAPID")
                                        )
                                        if ws_capid and str(ws_capid) == str(capid):
                                            has_workspace_account = True
                                            workspace_email = ws_user.get("primaryEmail", "")
                                            break
                                    
                                    if has_workspace_account:
                                        print(f"[CapwatchMonitor]   CAPID {capid} - ⚠️  SKIPPING: User already has workspace account ({workspace_email})")
                                        debug.warning(f"[CapwatchMonitor] CAPID {capid} - User already has workspace account ({workspace_email}) - skipping TOS send")
                                        # Update status to reflect they're already provisioned
                                        db.pending_members.update_one(
                                            {"CAPID": capid},
                                            {"$set": {
                                                "status": "PROVISIONED_NO_LOGIN",  # They have an account but may not have logged in
                                                "workspace_email": workspace_email,
                                                "confirmed": True
                                            }}
                                        )
                                        continue
                                except Exception as ws_check_error:
                                    print(f"[CapwatchMonitor]   CAPID {capid} - ⚠️  Error checking workspace: {ws_check_error}")
                                    debug.warning(f"[CapwatchMonitor] CAPID {capid} - Error checking workspace: {ws_check_error}")
                                    # Continue anyway - better to send TOS than skip if check fails
                                
                                # Generate token and send TOS email
                                log_provisioning_step("Auto-provision: generating TOS token", capid=capid)
                                token = get_or_create_token(capid, purpose="TOS")
                                first_name = user.get("NameFirst", "")
                                last_name = user.get("NameLast", "")
                                log_provisioning_step("Auto-provision: sending TOS email", capid=capid, email=email, first_name=first_name, last_name=last_name)
                                try:
                                    send_token_link(capid, first_name, last_name, token, email)
                                    log_provisioning_success("Auto-provision: TOS email sent", capid, email=email)
                                except Exception as email_error:
                                    log_provisioning_error("Auto-provision: TOS email sending", capid, email_error, email=email)
                                    raise
                                
                                # Update status to TOS_SENT (only if still PROVISIONING_INITIATED - atomic update)
                                result = db.pending_members.update_one(
                                    {
                                        "CAPID": capid,
                                        "status": "PROVISIONING_INITIATED"  # Only update if still in this state
                                    },
                                    {"$set": {
                                        "status": "TOS_SENT",
                                        "tos_sent_at": datetime.utcnow()
                                    }}
                                )
                                
                                # If update didn't match, status changed (user may have accepted TOS or status changed)
                                if result.matched_count == 0:
                                    print(f"[CapwatchMonitor]   CAPID {capid} - ⚠️  Skipped status update (status changed - user may have already accepted TOS)")
                                    debug.warning(f"[CapwatchMonitor] CAPID {capid} - Skipped status update (status changed)")
                                    continue
                                log_database_operation(
                                    "update_one", "pending_members",
                                    query={"CAPID": capid},
                                    update={"$set": {"status": "TOS_SENT", "tos_sent_at": "<utc now>"}},
                                    result=f"matched={result.matched_count}, modified={result.modified_count}"
                                )
                                
                                processed_capids.append(capid)
                                print(f"[CapwatchMonitor]   CAPID {capid} - ✓ TOS email sent")
                                
                            except Exception as e:
                                print(f"[CapwatchMonitor]   CAPID {capid} - ✗ Error: {e}")
                                log_provisioning_error("Auto-provision", capid, e, email=email if 'email' in locals() else None)
                                try:
                                    from utils.admin_logging import log_failed_operation
                                    log_failed_operation("system", "auto_provision", f"Failed to auto-provision CAPID {capid}: {e}")
                                except:
                                    pass
                                db.pending_members.update_one(
                                    {"CAPID": capid},
                                    {"$set": {
                                        "status": "PROVISION_FAILED",
                                        "last_error": str(e)
                                    }}
                                )
                        
                        # Send notification email to super admins
                        if processed_capids:
                            print(f"[CapwatchMonitor] ✓ Successfully auto-provisioned {len(processed_capids)} members")
                            debug.info(f"[CapwatchMonitor] ✓ Successfully auto-provisioned {len(processed_capids)} members: {processed_capids}")
                            print(f"[CapwatchMonitor] Sending notification to super admins...")
                            debug.info("[CapwatchMonitor] Sending notification to super admins...")
                            try:
                                send_auto_provision_notification(processed_capids)
                                debug.info("[CapwatchMonitor] Notification email sent successfully")
                            except Exception as notif_error:
                                debug.error(f"[CapwatchMonitor] Failed to send notification email: {notif_error}")
                        else:
                            print(f"[CapwatchMonitor] ✗ No members were successfully auto-provisioned")
                            debug.warning("[CapwatchMonitor] ✗ No members were successfully auto-provisioned this cycle")
                        
        except Exception as e:
            print(f"[CapwatchMonitor] ✗ ERROR in cycle {cycle_count}: {e}")
            debug.error(f"[CapwatchMonitor] ✗ ERROR in cycle {cycle_count}: {e}", exc_info=True)
            import traceback
            traceback.print_exc()
        
        print(f"[CapwatchMonitor] ====== Cycle {cycle_count} END ======")
        debug.info(f"====== CAPWATCH MONITOR CYCLE {cycle_count} END ======\n")
        print(f"[CapwatchMonitor] Sleeping {CAPWATCH_MONITOR_SECONDS} seconds until next cycle...\n")
        
        # Sleep in small chunks to allow for quick shutdown
        for _ in range(CAPWATCH_MONITOR_SECONDS // 10):
            if _shutdown_flag.is_set():
                break
            time.sleep(10)
    
    print("[CapwatchMonitor] CAPWATCH Monitor thread shutting down...")


def send_auto_provision_notification(capids):
    """
    Send email notification to super admins about automatically provisioned members.
    """
    try:
        superadmin_emails = os.getenv("SUPERADMIN_EMAILS", "")
        if not superadmin_emails:
            print("[CapwatchMonitor] No SUPERADMIN_EMAILS configured, skipping notification")
            return
        
        recipients = [email.strip() for email in superadmin_emails.split(",") if email.strip()]
        if not recipients:
            print("[CapwatchMonitor] No valid super admin emails found")
            return
        
        from utils.env_config import get_it_support_email
        support = get_it_support_email()
        sender = os.getenv("EMAIL_SENDER", support)
        
        subject = "CAPWATCH Google Workspace: Automatic Provisioning Started"
        
        # Format CAPIDs one per line
        capid_list = "\n".join(capids)
        
        body = f"""CAPWATCH Google Workspace automatically picked up and began provisioning on these CAPIDs:

{capid_list}

This automated provisioning was triggered by new CAPWATCH data detection.

The members have been sent Terms of Service invitations and will be automatically provisioned upon acceptance.

---
CAPWATCH Google Workspace
"""
        
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = ", ".join(recipients)
        msg.set_content(body)
        
        with smtplib.SMTP("localhost") as s:
            s.send_message(msg)
        
        print(f"[CapwatchMonitor] Notification email sent to: {', '.join(recipients)}")
        
    except Exception as e:
        print(f"[CapwatchMonitor] Error sending notification email: {e}")


def stop_scheduler():
    """
    Gracefully stop any running scheduler threads.
    """
    global _scheduler_thread, _login_watcher_thread, _capwatch_monitor_thread, _threads_started, _shutdown_flag
    
    if _threads_started:
        print("[Scheduler] Stopping existing threads...")
        _shutdown_flag.set()
        
        # Wait for threads to finish (with timeout)
        if _scheduler_thread and _scheduler_thread.is_alive():
            _scheduler_thread.join(timeout=5)
        if _login_watcher_thread and _login_watcher_thread.is_alive():
            _login_watcher_thread.join(timeout=5)
        if _capwatch_monitor_thread and _capwatch_monitor_thread.is_alive():
            _capwatch_monitor_thread.join(timeout=5)
        
        # Reset state
        _shutdown_flag.clear()
        _threads_started = False
        _scheduler_thread = None
        _login_watcher_thread = None
        _capwatch_monitor_thread = None
        print("[Scheduler] Existing threads stopped.")


def start_scheduler(app):
    """
    Starts the hourly scheduler, login watcher, and CAPWATCH monitor threads,
    handing each the Flask app so they can push an app context.
    Uses robust duplicate prevention.
    """
    import os
    
    # Create unique thread names based on process ID to avoid conflicts
    process_id = os.getpid()
    scheduler_name = f"CapwatchScheduler-{process_id}"
    watcher_name = f"CapwatchWatchDog-{process_id}"
    monitor_name = f"CapwatchDataMonitor-{process_id}"
    
    # Check if threads with these names already exist
    existing_threads = [t.name for t in threading.enumerate()]
    if scheduler_name in existing_threads or watcher_name in existing_threads or monitor_name in existing_threads:
        print(f"[Scheduler] Background threads already running for process {process_id}")
        return
    
    # leftover threads from a prior proccess (e.g. nssm restart without clean stop)
    stale_threads = [t for t in threading.enumerate() if "CapwatchScheduler" in t.name or "CapwatchWatchDog" in t.name or "CapwatchLoginWatcher" in t.name or "CapwatchDataMonitor" in t.name]
    if stale_threads:
        print(f"[Scheduler] WARNING: Found {len(stale_threads)} existing scheduler threads from previous processes:")
        for t in stale_threads:
            print(f"  - {t.name} (alive: {t.is_alive()})")
        print("[Scheduler] Stopping old threads before starting new ones...")
        
        # Stop old threads
        for t in stale_threads:
            if t.is_alive():
                print(f"[Scheduler] Stopping old thread: {t.name}")
                # Set shutdown flag for graceful stop
                _shutdown_flag.set()
                t.join(timeout=2)  # Wait up to 2 seconds
                if t.is_alive():
                    print(f"[Scheduler] WARNING: Thread {t.name} did not stop gracefully")
        
        # Clear shutdown flag for new threads
        _shutdown_flag.clear()
        time.sleep(1)  # Brief pause to ensure cleanup
    
    print(f"[Scheduler] Starting background threads for process {process_id}...")
    scheduler_thread = threading.Thread(target=scheduler_loop, args=(app,), daemon=True, name=scheduler_name)
    scheduler_thread.start()
    watcher_thread = threading.Thread(target=login_watcher_loop, args=(app,), daemon=True, name=watcher_name)
    watcher_thread.start()
    monitor_thread = threading.Thread(target=capwatch_monitor_loop, args=(app,), daemon=True, name=monitor_name)
    monitor_thread.start()
    
    # Verify only our threads are running
    time.sleep(0.5)  # Brief pause for threads to start
    final_threads = [t for t in threading.enumerate() if "CapwatchScheduler" in t.name or "CapwatchWatchDog" in t.name or "CapwatchDataMonitor" in t.name]
    if len(final_threads) != 3:
        print(f"[Scheduler] WARNING: Expected 3 CAPWATCH threads, but found {len(final_threads)}")
        for t in final_threads:
            print(f"  - {t.name} (alive: {t.is_alive()})")
    else:
        print("[Scheduler] Background threads started successfully - exactly 3 CAPWATCH threads running.")
