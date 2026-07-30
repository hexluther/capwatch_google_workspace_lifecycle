# utils/timezone.py

import os
from datetime import datetime
from zoneinfo import ZoneInfo

def get_display_timezone():
    """
    Get the configured display timezone from environment variable.
    Defaults to America/New_York (Eastern Time).
    """
    return os.getenv("TIME_ZONE", "America/New_York")

def _coerce_datetime(utc_datetime):
    """
    Normalize filter input to a datetime, or None if unusable.
    Tolerates Jinja Undefined, empty values, and ISO date strings.
    """
    if utc_datetime is None:
        return None
    if isinstance(utc_datetime, datetime):
        return utc_datetime
    if isinstance(utc_datetime, str):
        text = utc_datetime.strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    # Jinja Undefined and other non-datetime objects
    return None


def utc_to_local(utc_datetime):
    """
    Convert a UTC datetime to the configured local timezone.
    
    Args:
        utc_datetime: datetime object in UTC (naive or aware)
    
    Returns:
        datetime object in local timezone (aware)
    """
    utc_datetime = _coerce_datetime(utc_datetime)
    if utc_datetime is None:
        return None
    
    # If datetime is naive, assume it's UTC
    if utc_datetime.tzinfo is None:
        utc_datetime = utc_datetime.replace(tzinfo=ZoneInfo("UTC"))
    
    # Convert to local timezone
    local_tz = ZoneInfo(get_display_timezone())
    return utc_datetime.astimezone(local_tz)

def format_datetime(utc_datetime, include_timezone=True):
    """
    Convert UTC datetime to local timezone and format for display.
    
    Args:
        utc_datetime: datetime object in UTC
        include_timezone: whether to include timezone abbreviation (e.g., EST/EDT)
    
    Returns:
        Formatted string like "12/29/2025 7:35 PM EST"
    """
    local_dt = utc_to_local(utc_datetime)
    if local_dt is None:
        return "N/A"
    
    # Format: MM/DD/YYYY HH:MM AM/PM
    formatted = local_dt.strftime("%m/%d/%Y %I:%M %p")
    
    if include_timezone:
        # Get timezone abbreviation (EST/EDT, PST/PDT, etc.)
        tz_abbr = local_dt.strftime("%Z")
        formatted = f"{formatted} {tz_abbr}"
    
    return formatted

def format_date(utc_datetime):
    """
    Convert UTC datetime to local timezone and format as date only.
    
    Args:
        utc_datetime: datetime object in UTC
    
    Returns:
        Formatted string like "12/29/2025"
    """
    local_dt = utc_to_local(utc_datetime)
    if local_dt is None:
        return "N/A"
    return local_dt.strftime("%m/%d/%Y")

def format_time(utc_datetime):
    """
    Convert UTC datetime to local timezone and format as time only.
    
    Args:
        utc_datetime: datetime object in UTC
    
    Returns:
        Formatted string like "7:35 PM"
    """
    local_dt = utc_to_local(utc_datetime)
    if local_dt is None:
        return "N/A"
    return local_dt.strftime("%I:%M %p")

def now_local():
    """
    Get current time in the configured local timezone.
    
    Returns:
        datetime object in local timezone
    """
    utc_now = datetime.utcnow().replace(tzinfo=ZoneInfo("UTC"))
    local_tz = ZoneInfo(get_display_timezone())
    return utc_now.astimezone(local_tz)

def format_datetime_short(utc_datetime):
    """
    Convert UTC datetime to local timezone and format in short format.
    
    Args:
        utc_datetime: datetime object in UTC
    
    Returns:
        Formatted string like "12/29 7:35 PM"
    """
    local_dt = utc_to_local(utc_datetime)
    if local_dt is None:
        return "N/A"
    return local_dt.strftime("%m/%d %I:%M %p")


def format_datetime_short_year(utc_datetime):
    """
    Short local datetime with 4-digit year (no timezone suffix). For table columns
    where format_datetime_short is too ambiguous across year boundaries.
    """
    local_dt = utc_to_local(utc_datetime)
    if local_dt is None:
        return "N/A"
    return local_dt.strftime("%m/%d/%Y %I:%M %p")
