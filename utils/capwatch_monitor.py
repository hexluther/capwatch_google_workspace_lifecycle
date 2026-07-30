# utils/capwatch_monitor.py

import os
import smtplib
from email.message import EmailMessage
from datetime import datetime
from utils.db import get_db


def get_download_date_from_file():
    """
    Read the DownLoadDate.txt file from CAPWATCH directory and parse the timestamp.
    Returns datetime object or None if file not found/invalid.
    
    Expected file format:
    DownLoadDate
    "10/15/2025 8:00:05 PM"
    """
    cap_dir = os.getenv("CAPWATCH_DIR", os.getcwd())
    download_file = os.path.join(cap_dir, "DownLoadDate.txt")
    
    if not os.path.exists(download_file):
        print(f"[CapwatchMonitor] DownLoadDate.txt not found at {download_file}")
        return None
    
    try:
        with open(download_file, 'r') as f:
            lines = f.readlines()
        
        # Skip header line, get second line with date
        if len(lines) < 2:
            print(f"[CapwatchMonitor] DownLoadDate.txt has insufficient lines")
            return None
        
        # Remove quotes and strip whitespace
        date_str = lines[1].strip().strip('"')
        
        # Parse the date string: "10/15/2025 8:00:05 PM"
        download_date = datetime.strptime(date_str, "%m/%d/%Y %I:%M:%S %p")
        
        print(f"[CapwatchMonitor] Found DownLoadDate: {download_date}")
        return download_date
        
    except Exception as e:
        print(f"[CapwatchMonitor] Error parsing DownLoadDate.txt: {e}")
        return None


def get_last_seen_download_date():
    """
    Get the last download date we saw from the database.
    Returns datetime object or None if never set.
    """
    db = get_db()
    settings = db.auto_provision_settings.find_one({"_id": "capwatch_monitor"})
    
    if settings and "last_download_date" in settings:
        return settings["last_download_date"]
    
    return None


def update_last_seen_download_date(download_date):
    """
    Update the last seen download date in the database.
    """
    db = get_db()
    db.auto_provision_settings.update_one(
        {"_id": "capwatch_monitor"},
        {
            "$set": {
                "last_download_date": download_date,
                "last_checked_at": datetime.utcnow()
            }
        },
        upsert=True
    )
    print(f"[CapwatchMonitor] Updated last seen download date to {download_date}")


def is_auto_provision_enabled():
    """
    Check if automatic provisioning is enabled.
    Returns True if enabled, False otherwise.
    """
    db = get_db()
    settings = db.auto_provision_settings.find_one({"_id": "capwatch_monitor"})
    
    if settings and "auto_provision_enabled" in settings:
        return settings["auto_provision_enabled"]
    
    # Default to False (disabled) for safety
    return False


def set_auto_provision_enabled(enabled):
    """
    Enable or disable automatic provisioning.
    """
    db = get_db()
    db.auto_provision_settings.update_one(
        {"_id": "capwatch_monitor"},
        {
            "$set": {
                "auto_provision_enabled": enabled,
                "updated_at": datetime.utcnow()
            }
        },
        upsert=True
    )
    print(f"[CapwatchMonitor] Auto-provision {'enabled' if enabled else 'disabled'}")


def is_auto_nudging_enabled():
    """
    Check if automatic TOS nudging is enabled.
    Returns True if enabled, False otherwise.
    """
    db = get_db()
    settings = db.auto_provision_settings.find_one({"_id": "tos_nudging"})
    
    if settings and "auto_nudging_enabled" in settings:
        return settings["auto_nudging_enabled"]
    
    # Default to False (disabled) for safety
    return False


def set_auto_nudging_enabled(enabled):
    """
    Enable or disable automatic TOS nudging.
    """
    db = get_db()
    db.auto_provision_settings.update_one(
        {"_id": "tos_nudging"},
        {
            "$set": {
                "auto_nudging_enabled": enabled,
                "updated_at": datetime.utcnow()
            }
        },
        upsert=True
    )
    print(f"[CapwatchMonitor] Auto-nudging {'enabled' if enabled else 'disabled'}")


def is_graduated_nudging_enabled():
    """
    Use 7/14/30-day style TOS and login reminders when True; fixed hourly interval when False.

    Stored on the same document as auto-nudging (_id tos_nudging). If the field is absent,
    fall back to env GRADUATED_NUDGES so existing deployments keep current behavior.
    """
    db = get_db()
    settings = db.auto_provision_settings.find_one({"_id": "tos_nudging"})
    if settings and "graduated_nudges_enabled" in settings:
        return bool(settings["graduated_nudges_enabled"])
    return os.getenv("GRADUATED_NUDGES", "False").lower() == "true"


def set_graduated_nudging_enabled(enabled):
    """Persist graduated vs fixed-interval reminder mode (see is_graduated_nudging_enabled)."""
    db = get_db()
    db.auto_provision_settings.update_one(
        {"_id": "tos_nudging"},
        {
            "$set": {
                "graduated_nudges_enabled": bool(enabled),
                "updated_at": datetime.utcnow(),
            }
        },
        upsert=True,
    )
    print(f"[CapwatchMonitor] Graduated nudges {'enabled' if enabled else 'disabled'}")


def has_new_capwatch_data():
    """
    Check if there's new CAPWATCH data available.
    Returns True if new data detected, False otherwise.
    """
    current_download_date = get_download_date_from_file()
    
    if current_download_date is None:
        print("[CapwatchMonitor] Could not read current download date")
        return False
    
    last_seen_date = get_last_seen_download_date()
    
    if last_seen_date is None:
        print("[CapwatchMonitor] First run - recording current download date")
        update_last_seen_download_date(current_download_date)
        return False  # Don't trigger on first run
    
    # Check if download date has changed
    if current_download_date != last_seen_date:
        print(f"[CapwatchMonitor] NEW DATA DETECTED!")
        print(f"  Last seen: {last_seen_date}")
        print(f"  Current:   {current_download_date}")
        return True
    
    print(f"[CapwatchMonitor] No new data (still {current_download_date})")
    return False


def is_auto_ou_move_enabled():
    """
    Check if automatic OU movement is enabled.
    Returns True if enabled, False otherwise.
    """
    db = get_db()
    settings = db.auto_provision_settings.find_one({"_id": "auto_ou_move"})
    
    if settings and "auto_ou_move_enabled" in settings:
        return settings["auto_ou_move_enabled"]
    
    # Default to False (disabled) for safety
    return False


def set_auto_ou_move_enabled(enabled):
    """
    Enable or disable automatic OU movement.
    """
    db = get_db()
    db.auto_provision_settings.update_one(
        {"_id": "auto_ou_move"},
        {
            "$set": {
                "auto_ou_move_enabled": enabled,
                "updated_at": datetime.utcnow()
            }
        },
        upsert=True
    )
    print(f"[CapwatchMonitor] Auto-OU Move {'enabled' if enabled else 'disabled'}")

