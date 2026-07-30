"""
Dual-Mode Email Generation System

Supports two USERNAME_METHOD modes:
1. "Name" mode: Primary = firstinitiallastname@domain, CAPID alias optional
2. "CAPID" mode: Primary = CAPID@domain, name-based aliases

Universal Features:
- Always use periods in aliases (first.last@domain)
- Name change detection creates aliases automatically
- Comprehensive collision handling
- Charter tracking for all accounts
"""

import os
import re
from googleapiclient.errors import HttpError
from utils.google_workspace import get_directory_service
from utils.debug_logger import get_debug_logger


def _workspace_domain():
    from utils.env_config import get_workspace_domain
    return get_workspace_domain()


def get_username_method():
    """
    Get the USERNAME_METHOD from environment.
    
    Returns:
        str: "Name" or "CAPID" (defaults to "Name" if not set)
    """
    method = os.getenv("USERNAME_METHOD", "Name").strip().lower()
    if method in ["capid", "cap", "id"]:
        return "CAPID"
    return "Name"


def normalize_name_part(name_part):
    """
    Normalize a name part for email generation.
    Removes spaces, hyphens, apostrophes, and special characters.
    Keeps only letters.
    
    Args:
        name_part: Name string to normalize
    
    Returns:
        str: Normalized lowercase string with only letters
    """
    if not name_part:
        return ""
    return ''.join(c for c in name_part if c.isalpha()).lower()


def generate_name_based_local(first_name, middle_name, last_name, use_period=False):
    """
    Generate name-based email local part.
    
    For primary (use_period=False): firstinitialmiddleinitiallastname
    For alias (use_period=True): first.last
    
    Args:
        first_name: First name
        middle_name: Middle name (optional)
        last_name: Last name
        use_period: If True, generate first.last format
    
    Returns:
        str: Email local part (without @domain)
    """
    first_normalized = normalize_name_part(first_name)
    last_normalized = normalize_name_part(last_name)
    
    if not first_normalized or not last_normalized:
        return None
    
    if use_period:
        # Alias format: first.last
        return f"{first_normalized}.{last_normalized}"
    else:
        # Primary format: firstinitialmiddleinitiallastname
        middle_normalized = normalize_name_part(middle_name)
        middle_initial = middle_normalized[0] if middle_normalized else ""
        return f"{first_normalized[0]}{middle_initial}{last_normalized}"


def check_email_exists(email_address):
    """
    Check if an email address exists in Google Workspace.
    
    Args:
        email_address: Full email address to check
    
    Returns:
        tuple: (exists, capid)
            - exists: bool - True if email exists
            - capid: str or None - CAPID from custom schema if exists
    """
    try:
        service = get_directory_service()
        user = service.users().get(userKey=email_address, projection="full").execute()
        
        capid = (
            user.get("customSchemas", {})
            .get("CAP", {})
            .get("CAPID")
        )
        
        return (True, capid)
    except HttpError as e:
        if e.resp.status == 404:
            return (False, None)
        raise


def handle_name_collision(base_local, domain, first_name):
    """
    Handle email collision by appending numbers.
    
    For name-based locals: firstinitiallastname2, firstinitiallastname3, etc.
    
    Args:
        base_local: Base email local part
        domain: Email domain
        first_name: First name (used for collision variants)
    
    Returns:
        str: Available email local part
    """
    counter = 2
    first_normalized = normalize_name_part(first_name)
    
    # Extract lastname from base (remove first initial and middle initial)
    # base_local format: firstinitialmiddleinitiallastname
    # We want: firstinitiallastname2, firstinitiallastname3
    if len(base_local) > 2:
        # Remove middle initial if present
        last_part = base_local[1:] if base_local[1].isalpha() and len(base_local) > 2 else base_local[2:]
    else:
        last_part = base_local
    
    while True:
        test_local = f"{first_normalized[0]}{last_part}{counter}"
        test_email = f"{test_local}@{domain}"
        
        exists, _ = check_email_exists(test_email)
        if not exists:
            return test_local
        
        counter += 1
        if counter > 100:  # Safety break
            raise Exception(f"Could not find available email after 100 attempts for base: {base_local}")


def generate_primary_email(capid, first_name, middle_name, last_name, taken_locals=None, domain_override=None):
    """
    Generate primary email address based on USERNAME_METHOD.

    Args:
        capid: Member CAPID
        first_name: First name
        middle_name: Middle name (optional)
        last_name: Last name
        taken_locals: Set of already-taken local parts (for efficiency)
        domain_override: Optional domain string; uses env GOOGLE_WORKSPACE_DOMAIN when None

    Returns:
        tuple: (primary_email, local_part)
    """
    method = get_username_method()
    active_domain = domain_override if domain_override else _workspace_domain()

    if method == "CAPID":
        # CAPID@domain - no collision possible (CAPIDs are unique)
        local = str(capid)
        primary_email = f"{local}@{active_domain}"
        return (primary_email, local)

    else:  # "Name" mode
        # firstinitialmiddleinitiallastname@domain
        base_local = generate_name_based_local(first_name, middle_name, last_name, use_period=False)

        if not base_local:
            raise Exception(f"Could not generate name-based email for CAPID {capid}")

        # Check for collision
        test_email = f"{base_local}@{active_domain}"
        exists, existing_capid = check_email_exists(test_email)

        # If exists and same CAPID, it's the same person (already provisioned)
        if exists and existing_capid == str(capid):
            return (test_email, base_local)

        # If exists with different CAPID, collision - handle it
        if exists:
            final_local = handle_name_collision(base_local, active_domain, first_name)
            return (f"{final_local}@{active_domain}", final_local)

        # Doesn't exist - use base
        return (test_email, base_local)


def generate_aliases(capid, first_name, middle_name, last_name, primary_email):
    """
    Generate aliases based on USERNAME_METHOD.
    
    Rules:
    - Always use periods: first.last@domain
    - Name mode: Only name-change aliases (if name changes detected)
    - CAPID mode: first.last as initial alias + name-change aliases
    
    Args:
        capid: Member CAPID
        first_name: Current first name
        middle_name: Current middle name
        last_name: Current last name
        primary_email: Primary email address
    
    Returns:
        list: List of alias email addresses to create
    """
    method = get_username_method()
    aliases = []
    
    # Generate first.last alias (with period)
    name_alias_local = generate_name_based_local(first_name, middle_name, last_name, use_period=True)
    
    if name_alias_local:
        name_alias = f"{name_alias_local}@{_workspace_domain()}"
        
        # Don't add alias if it matches primary
        if name_alias != primary_email:
            # Check if alias already exists
            exists, existing_capid = check_email_exists(name_alias)
            
            # Only add if doesn't exist OR belongs to same user
            if not exists or existing_capid == str(capid):
                aliases.append(name_alias)
    
    return aliases


def create_name_change_alias(capid, new_first_name, new_last_name, primary_email):
    """
    Create alias for name change.
    
    Always uses period format: newfirst.newlast@domain
    
    Args:
        capid: Member CAPID
        new_first_name: New first name
        new_last_name: New last name
        primary_email: Primary email address
    
    Returns:
        tuple: (success, alias_created, error_message)
    """
    logger = get_debug_logger()
    
    logger.debug(f"[create_name_change_alias] Generating alias for name change:")
    logger.debug(f"  CAPID: {capid}")
    logger.debug(f"  New first name: '{new_first_name}'")
    logger.debug(f"  New last name: '{new_last_name}'")
    logger.debug(f"  Primary email: {primary_email}")
    
    # Generate alias with period
    alias_local = generate_name_based_local(new_first_name, "", new_last_name, use_period=True)
    
    if not alias_local:
        logger.warning(f"[create_name_change_alias] Could not generate alias from names: '{new_first_name}' '{new_last_name}'")
        return (False, None, "Could not generate alias from new name")
    
    new_alias = f"{alias_local}@{_workspace_domain()}"
    logger.debug(f"[create_name_change_alias] Generated alias local part: '{alias_local}' -> '{new_alias}'")
    
    # Don't create if matches primary
    if new_alias == primary_email:
        logger.info(f"[create_name_change_alias] New name alias matches primary for CAPID {capid}, skipping")
        return (True, None, "Alias matches primary email")
    
    # Check if alias exists
    exists, existing_capid = check_email_exists(new_alias)
    
    # If exists for same user, already good
    if exists and existing_capid == str(capid):
        logger.info(f"[create_name_change_alias] Alias {new_alias} already exists for CAPID {capid}")
        return (True, new_alias, None)
    
    # If exists for different user, collision
    if exists:
        error_msg = f"Alias {new_alias} already belongs to another user (CAPID: {existing_capid})"
        logger.warning(f"[create_name_change_alias] {error_msg}")
        return (False, None, error_msg)
    
    # Create the alias
    try:
        service = get_directory_service()
        
        alias_body = {
            "alias": new_alias
        }
        
        service.users().aliases().insert(
            userKey=primary_email,
            body=alias_body
        ).execute()
        
        logger.info(f"[create_name_change_alias] Created alias {new_alias} for {primary_email} (CAPID {capid})")
        return (True, new_alias, None)
        
    except HttpError as e:
        error_msg = f"Failed to create alias: {str(e)}"
        logger.error(f"[create_name_change_alias] {error_msg}")
        return (False, None, error_msg)


def get_user_aliases(primary_email):
    """
    Get all aliases for a user.
    
    Args:
        primary_email: Primary email address
    
    Returns:
        list: List of alias email addresses (empty if none or error)
    """
    try:
        service = get_directory_service()
        user = service.users().get(userKey=primary_email, projection="full").execute()
        
        # Aliases are in user['aliases'] if they exist
        aliases = user.get('aliases', [])
        
        # Extract just the email addresses
        if isinstance(aliases, list):
            return [alias if isinstance(alias, str) else alias.get('alias', '') for alias in aliases]
        
        return []
    except Exception:
        return []


# Test function
if __name__ == "__main__":
    print("=== Email Generation System Tests ===\n")
    
    # Test normalize_name_part
    print("Test 1: Name normalization")
    test_names = [
        ("O'Brien", "obrien"),
        ("Mary-Ann", "maryann"),
        ("José", "jos"),  # Non-ASCII removed
        ("Smith Jr.", "smithjr"),
    ]
    for name, expected in test_names:
        result = normalize_name_part(name)
        status = "✓" if result == expected else "✗"
        print(f"  {status} '{name}' → '{result}' (expected: '{expected}')")
    
    print("\nTest 2: Name-based local generation")
    print(f"  Primary: {generate_name_based_local('John', 'A', 'Smith', use_period=False)}")
    print(f"  Alias:   {generate_name_based_local('John', 'A', 'Smith', use_period=True)}")
    
    print("\nTest 3: USERNAME_METHOD detection")
    print(f"  Current method: {get_username_method()}")
    
    print("\n=== Tests Complete ===")
