"""
Permission decorators for role-based access control.
"""

from functools import wraps
from flask import current_app, abort
from flask_login import current_user

def require_superadmin(f):
    """Decorator to require superadmin privileges for a route."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401, "Authentication required")
        
        email = current_user.email.lower() if current_user.email else ""
        superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
        
        if email not in superadmin_emails:
            abort(403, "Superadmin privileges required")
        
        return f(*args, **kwargs)
    return decorated_function

def require_admin_or_superadmin(f):
    """Decorator to require admin or superadmin privileges (blocks Admin Helpers)."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401, "Authentication required")
        
        email = current_user.email.lower() if current_user.email else ""
        admin_helper_emails = current_app.config.get("ADMIN_HELPER_EMAILS", [])
        
        if email in admin_helper_emails:
            abort(403, "Admin or Superadmin privileges required")
        
        return f(*args, **kwargs)
    return decorated_function

def require_admin_or_helper(f):
    """Decorator to require admin or admin helper privileges (verifies user is in admin list)."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401, "Authentication required")
        
        email = current_user.email.lower() if current_user.email else ""
        
        # Get admin lists from config
        admin_emails = current_app.config.get("ADMIN_EMAILS", [])
        admin_helper_emails = current_app.config.get("ADMIN_HELPER_EMAILS", [])
        superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
        
        # Normalize all email lists to lowercase
        admin_emails_lower = [e.strip().lower() for e in admin_emails if e.strip()]
        admin_helper_emails_lower = [e.strip().lower() for e in admin_helper_emails if e.strip()]
        superadmin_emails_lower = [e.strip().lower() for e in superadmin_emails if e.strip()]
        
        # Check if user's email is directly in any admin list
        if email in admin_emails_lower or email in admin_helper_emails_lower or email in superadmin_emails_lower:
            return f(*args, **kwargs)
        
        # Check if user is a member of any Google Group in the admin lists
        from utils.google_workspace import is_user_in_group
        all_admin_entries = admin_emails_lower + admin_helper_emails_lower + superadmin_emails_lower
        for admin_entry in all_admin_entries:
            if is_user_in_group(email, admin_entry):
                return f(*args, **kwargs)
        
        # User is not in any admin list
        abort(403, "Admin access required")
    return decorated_function

def require_full_admin(f):
    """Decorator to block Admin Helpers from bulk operations (only Super Admin and Admin allowed)."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401, "Authentication required")
        
        email = current_user.email.lower() if current_user.email else ""
        admin_helper_emails = current_app.config.get("ADMIN_HELPER_EMAILS", [])
        
        if email in admin_helper_emails:
            abort(403, "Admin Helper users cannot perform bulk operations")
        
        return f(*args, **kwargs)
    return decorated_function


def require_wgcc_or_superadmin(f):
    """Decorator: Super Admin, Wing Commander, or Wing Director of IT (primary) may use WGCC Add Cadet."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401, "Authentication required")
        email = current_user.email.lower() if current_user.email else ""
        superadmin_emails = current_app.config.get("SUPERADMIN_EMAILS", [])
        if email in superadmin_emails:
            return f(*args, **kwargs)
        from utils.wing_commander import get_wgcc_add_cadet_authorized_emails
        if email in get_wgcc_add_cadet_authorized_emails():
            return f(*args, **kwargs)
        abort(403, "Wing Commander, Wing Director of IT, or Super Admin access required")
    return decorated_function
