"""
Sync cooldown management to prevent excessive sync operations.
"""

from datetime import datetime, timedelta
from utils.db import get_db

def can_perform_sync():
    """
    Check if a sync operation can be performed (12-hour cooldown).
    Returns (can_sync: bool, last_sync: datetime or None, next_allowed: datetime or None)
    """
    db = get_db()
    
    # Check for the most recent sync operation in admin logs
    last_sync_log = db.admin_logs.find_one(
        {"action": "sync_operation"},
        sort=[("timestamp", -1)]
    )
    
    if not last_sync_log:
        # No previous sync found, allow sync
        return True, None, None
    
    last_sync_time = last_sync_log.get("timestamp")
    if not last_sync_time:
        # Invalid timestamp, allow sync
        return True, None, None
    
    # Calculate if 12 hours have passed
    cooldown_period = timedelta(hours=12)
    next_allowed = last_sync_time + cooldown_period
    now = datetime.utcnow()
    
    can_sync = now >= next_allowed
    
    return can_sync, last_sync_time, next_allowed

def get_sync_status_message():
    """
    Get a user-friendly message about sync availability.
    """
    can_sync, last_sync, next_allowed = can_perform_sync()
    
    if can_sync:
        if last_sync:
            return f"✅ Sync available (last sync: {last_sync.strftime('%Y-%m-%d %H:%M')} UTC)"
        else:
            return "✅ Sync available (no previous sync found)"
    else:
        time_remaining = next_allowed - datetime.utcnow()
        hours = int(time_remaining.total_seconds() // 3600)
        minutes = int((time_remaining.total_seconds() % 3600) // 60)
        
        return f"⏳ Sync cooldown active. Try again in {hours}h {minutes}m (next available: {next_allowed.strftime('%H:%M')} UTC)"
