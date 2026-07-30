# utils/admin_logging.py

from datetime import datetime, timedelta
from flask import request, session
from utils.db import get_db
import os

LOGFILE_LIFESPAN_DAYS = int(os.getenv("LOGFILE_LIFESPAN_DAYS", "14"))

def get_client_ip():
    """Get the client's IP address, accounting for proxies."""
    if request.environ.get('HTTP_X_FORWARDED_FOR') is None:
        return request.environ['REMOTE_ADDR']
    else:
        return request.environ['HTTP_X_FORWARDED_FOR']

def log_admin_session(admin_email, action, details=None):
    """Log admin session activities (login, logout, access)."""
    try:
        db = get_db()
        log_entry = {
            "timestamp": datetime.utcnow(),
            "admin_email": admin_email,
            "action": action,  # "login", "logout", "access"
            "ip_address": get_client_ip(),
            "user_agent": request.headers.get('User-Agent', ''),
            "details": details or {}
        }
        db.admin_sessions.insert_one(log_entry)
        # Only print login/logout, not access (to reduce terminal noise)
        if action in ["login", "logout"]:
            print(f"[AdminLog] Session: {admin_email} - {action}")
    except Exception as e:
        print(f"[AdminLog] Error logging session: {e}")

def log_bulk_operation(admin_email, operation, capids, details=None):
    """Log bulk operations like mass provisioning, credential resets."""
    try:
        db = get_db()
        log_entry = {
            "timestamp": datetime.utcnow(),
            "admin_email": admin_email,
            "operation": operation,  # "bulk_provision", "bulk_reset_credentials", "automated_provision"
            "capid_count": len(capids) if capids else 0,
            "capids": capids or [],
            "ip_address": get_client_ip(),
            "details": details or {}
        }
        db.bulk_operations_log.insert_one(log_entry)
        print(f"[AdminLog] Bulk Operation: {admin_email} - {operation} ({len(capids) if capids else 0} users)")
    except Exception as e:
        print(f"[AdminLog] Error logging bulk operation: {e}")

def log_system_change(admin_email, change_type, details=None):
    """Log system changes like template edits, sync operations."""
    try:
        db = get_db()
        log_entry = {
            "timestamp": datetime.utcnow(),
            "admin_email": admin_email,
            "change_type": change_type,  # "template_edit", "sync_operation", "status_change"
            "ip_address": get_client_ip(),
            "details": details or {}
        }
        db.system_changes_log.insert_one(log_entry)
        print(f"[AdminLog] System Change: {admin_email} - {change_type}")
    except Exception as e:
        print(f"[AdminLog] Error logging system change: {e}")

def log_failed_operation(admin_email, operation, error_details):
    """Log failed operations for debugging."""
    try:
        db = get_db()
        log_entry = {
            "timestamp": datetime.utcnow(),
            "admin_email": admin_email,
            "operation": operation,
            "ip_address": get_client_ip(),
            "error_details": error_details,
            "severity": "error"
        }
        db.failed_operations_log.insert_one(log_entry)
        print(f"[AdminLog] Failed Operation: {admin_email} - {operation}")
    except Exception as e:
        print(f"[AdminLog] Error logging failed operation: {e}")

def log_activity(admin_email, activity_type, description, details=None):
    """Log general admin activities for the activity feed."""
    try:
        db = get_db()
        # Try to get IP address, but handle cases where there's no request context (system activities)
        try:
            ip_address = get_client_ip()
        except (RuntimeError, AttributeError):
            # No request context available (system/automated activities)
            ip_address = None
        
        log_entry = {
            "timestamp": datetime.utcnow(),
            "admin_email": admin_email,
            "activity_type": activity_type,  # "credential_reset", "provision", "sync", etc.
            "description": description,  # Human-readable description
            "details": details or {},
            "ip_address": ip_address
        }
        db.activity_log.insert_one(log_entry)
        
        # Auto-purge old entries (keep last 500)
        total_count = db.activity_log.count_documents({})
        if total_count > 500:
            oldest_entries = db.activity_log.find().sort("timestamp", 1).limit(total_count - 500)
            oldest_ids = [entry["_id"] for entry in oldest_entries]
            db.activity_log.delete_many({"_id": {"$in": oldest_ids}})
            
    except Exception as e:
        print(f"[AdminLog] Error logging activity: {e}")

def get_active_admin_sessions():
    """Get currently active admin sessions based on recent activity."""
    try:
        db = get_db()
        
        # Find recent activity (last 30 minutes) - login or access
        cutoff_time = datetime.utcnow() - timedelta(minutes=30)
        
        pipeline = [
            {
                "$match": {
                    "timestamp": {"$gte": cutoff_time},
                    "action": {"$in": ["login", "access"]}
                }
            },
            {
                "$sort": {"timestamp": -1}
            },
            {
                "$group": {
                    "_id": "$admin_email",
                    "last_activity": {"$first": "$timestamp"},
                    "ip_address": {"$first": "$ip_address"},
                    "user_agent": {"$first": "$user_agent"},
                    "latest_action": {"$first": "$action"}
                }
            }
        ]
        
        active_sessions = []
        for session in db.admin_sessions.aggregate(pipeline):
            admin_email = session["_id"]
            last_activity = session["last_activity"]
            
            # Check if there's a logout after this activity
            logout = db.admin_sessions.find_one({
                "admin_email": admin_email,
                "action": "logout",
                "timestamp": {"$gt": last_activity}
            })
            
            # If no recent logout, consider session active
            if not logout:
                active_sessions.append({
                    "_id": admin_email,  # Template expects _id for admin email
                    "admin_email": admin_email,
                    "last_activity": last_activity,
                    "ip_address": session.get("ip_address", ""),
                    "user_agent": session.get("user_agent", "")
                })
        
        return active_sessions
    except Exception as e:
        print(f"[AdminLog] Error getting active sessions: {e}")
        return []


def purge_old_log_entries():
    """
    Delete MongoDB log documents older than LOGFILE_LIFESPAN_DAYS from all log collections.
    Called by the scheduler on each hourly tick.
    """
    cutoff = datetime.utcnow() - timedelta(days=LOGFILE_LIFESPAN_DAYS)
    log_collections = [
        "admin_sessions",
        "bulk_operations_log",
        "system_changes_log",
        "failed_operations_log",
    ]
    try:
        db = get_db()
        for col_name in log_collections:
            result = db[col_name].delete_many({"timestamp": {"$lt": cutoff}})
            if result.deleted_count:
                print(f"[AdminLog] purge_old_log_entries: removed {result.deleted_count} "
                      f"docs older than {LOGFILE_LIFESPAN_DAYS}d from {col_name}")
    except Exception as e:
        print(f"[AdminLog] purge_old_log_entries error: {e}")
