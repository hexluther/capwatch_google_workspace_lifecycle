"""
Automatic Name Change Detection and Alias Creation System

Detects when a member's name has changed in CAPWATCH compared to their
Google Workspace account, and automatically creates aliases for the old name.

This ensures:
1. Email continuity (old name.based@domain still works)
2. No disruption to existing permissions/groups
3. Primary email remains stable (CAPID-based or original name-based)
"""

import os
from datetime import datetime, timezone
from utils.debug_logger import get_debug_logger
from utils.email_generation import create_name_change_alias, normalize_name_part
from utils.google_workspace import create_user_alias


def normalize_for_comparison(name):
    """
    Normalize a name for comparison purposes.
    Remove non-letter characters and convert to lowercase.
    
    Args:
        name: Name string to normalize
    
    Returns:
        str: Normalized lowercase name with only letters
    """
    if not name:
        return ""
    return normalize_name_part(name)


def detect_name_change(workspace_user, capwatch_member, nickname=None):
    """
    Detect if a member's LAST NAME has changed between CAPWATCH and Google Workspace.
    
    IMPORTANT: This function ONLY detects LAST NAME changes. First name changes
    are NOT processed as name changes (they're handled separately by rank/duty position logic).
    
    Compares:
    - familyName (last name) ONLY
    
    Args:
        workspace_user: Google Workspace user dict (from Admin SDK)
        capwatch_member: CAPWATCH member dict
        nickname: User's nickname (if any, from pending_members) - not used for detection, only for return value
    
    Returns:
        tuple: (name_changed, old_first, old_last, new_first, new_last)
            - name_changed: bool - True if LAST NAME has changed
            - old_first: str - Old first name from Google Workspace (for alias creation)
            - old_last: str - Old last name from Google Workspace
            - new_first: str - New first name from CAPWATCH (for alias creation)
            - new_last: str - New last name from CAPWATCH
    """
    logger = get_debug_logger()
    
    # Extract names from Google Workspace
    ws_name = workspace_user.get("name", {})
    ws_given_name = ws_name.get("givenName", "").strip()
    ws_family_name = ws_name.get("familyName", "").strip()
    
    # Extract names from CAPWATCH
    capwatch_first = capwatch_member.get("NameFirst", "").strip()
    capwatch_last = capwatch_member.get("NameLast", "").strip()
    
    # Extract first name from workspace givenName (remove rank prefix for alias creation)
    # Handle "Ch " prefix before ranks (e.g., "Ch Capt Michael", "Ch Maj Mark")
    ws_first_name_only = ws_given_name
    
    # First, check for "Ch " prefix (Chaplain duty position)
    has_ch_prefix = False
    if ws_given_name.startswith("Ch "):
        ws_given_name_no_ch = ws_given_name[3:].strip()  # Remove "Ch "
        has_ch_prefix = True
        logger.debug(f"[detect_name_change] Detected 'Ch ' prefix in givenName: '{ws_given_name}'")
    else:
        ws_given_name_no_ch = ws_given_name
    
    # Then remove rank prefix
    ranks = ["Capt", "Lt Col", "Col", "Maj", "1st Lt", "2nd Lt", "SM", "MSgt", "TSgt", "SSgt", "CMSgt", "Chief"]
    rank_found = None
    for rank in ranks:
        if ws_given_name_no_ch.startswith(f"{rank} "):
            ws_first_name_only = ws_given_name_no_ch[len(rank):].strip()
            rank_found = rank
            logger.debug(f"[detect_name_change] Stripped rank '{rank}' from givenName: '{ws_given_name_no_ch}' -> '{ws_first_name_only}'")
            break
    
    if rank_found is None and ws_given_name_no_ch:
        logger.debug(f"[detect_name_change] No rank prefix found in givenName: '{ws_given_name_no_ch}'")
    
    # Get the expected first name (nickname if present, otherwise legal first name)
    # This is only used for return value, not for detection
    expected_first = nickname if nickname else capwatch_first
    
    # Normalize for comparison
    ws_last_normalized = normalize_for_comparison(ws_family_name)
    capwatch_last_normalized = normalize_for_comparison(capwatch_last)
    
    # Log comparison details for debugging
    logger.debug(f"[detect_name_change] Name comparison:")
    logger.debug(f"  Workspace givenName (full): '{ws_given_name}'")
    logger.debug(f"  Workspace givenName (extracted first): '{ws_first_name_only}'")
    logger.debug(f"  Workspace familyName: '{ws_family_name}' (normalized: '{ws_last_normalized}')")
    logger.debug(f"  CAPWATCH NameFirst: '{capwatch_first}'")
    logger.debug(f"  CAPWATCH NameLast: '{capwatch_last}' (normalized: '{capwatch_last_normalized}')")
    logger.debug(f"  Nickname provided: {nickname if nickname else 'None'}")
    
    # ONLY check if last name changed - first names are NOT checked
    last_name_changed = ws_last_normalized != capwatch_last_normalized
    
    # Name changed ONLY if last name changed
    name_changed = last_name_changed
    
    if name_changed:
        logger.info(f"[detect_name_change] Last name change detected:")
        logger.info(f"  Workspace last name: '{ws_family_name}' (normalized: '{ws_last_normalized}')")
        logger.info(f"  CAPWATCH last name: '{capwatch_last}' (normalized: '{capwatch_last_normalized}')")
        logger.info(f"  First names NOT checked (only last names matter)")
    else:
        logger.debug(f"[detect_name_change] No last name change detected (normalized values match)")
    
    return (name_changed, ws_first_name_only, ws_family_name, expected_first, capwatch_last)


def process_name_change(capid, primary_email, old_first, old_last, new_first, new_last):
    """
    Process a detected name change by creating an alias for the old name.
    
    Args:
        capid: Member CAPID
        primary_email: Primary email address
        old_first: Old first name
        old_last: Old last name
        new_first: New first name
        new_last: New last name
    
    Returns:
        tuple: (success, alias_created, message)
    """
    logger = get_debug_logger()
    
    logger.info(f"[process_name_change] Processing name change for CAPID {capid}")
    logger.info(f"  Old name: {old_first} {old_last}")
    logger.info(f"  New name: {new_first} {new_last}")
    logger.info(f"  Primary email: {primary_email}")
    
    # Create alias for old name using the standard alias format (with period)
    success, alias, error = create_name_change_alias(capid, old_first, old_last, primary_email)
    
    if success and alias:
        logger.info(f"[process_name_change] Successfully created alias {alias} for CAPID {capid}")
        
        # Update display name in Google Workspace to reflect new name
        try:
            from utils.google_workspace import get_directory_service
            from utils.capwatch import RANK_MAP
            
            service = get_directory_service()
            
            # Get current user data to extract rank
            user = service.users().get(
                userKey=primary_email,
                projection='full'
            ).execute()
            
            # For LAST name changes, preserve the entire givenName (including "Ch " prefix and rank)
            # Only update the familyName (last name)
            # This preserves nicknames, ranks, and duty position prefixes
            current_given_name = user.get("name", {}).get("givenName", "").strip()
            current_family_name = user.get("name", {}).get("familyName", "").strip()
            
            logger.debug(f"[process_name_change] Preserving givenName for CAPID {capid}:")
            logger.debug(f"  Current givenName: '{current_given_name}' (will be preserved)")
            logger.debug(f"  Current familyName: '{current_family_name}' -> '{new_last}' (will be updated)")
            
            # Update name in Google Workspace - preserve givenName as-is, only update familyName
            # This preserves rank, "Ch " prefix, and nickname
            update_body = {
                "name": {
                    "givenName": current_given_name,  # Preserve entire givenName (includes rank, "Ch " prefix, nickname)
                    "familyName": new_last
                },
                "customSchemas": {
                    "CAP": {
                        "Last_Updated_Timestamp": datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
                    }
                }
            }
            
            logger.debug(f"[process_name_change] Update body for CAPID {capid}: {update_body}")
            
            service.users().update(
                userKey=primary_email,
                body=update_body
            ).execute()
            
            logger.info(f"[process_name_change] Updated familyName to '{new_last}' (givenName preserved: '{current_given_name}')")
            
            message = f"Created alias {alias} and updated display name"
            return (True, alias, message)
            
        except Exception as e:
            logger.error(f"[process_name_change] Failed to update display name: {e}")
            # Alias was created, so still return success
            message = f"Created alias {alias} but failed to update display name: {str(e)}"
            return (True, alias, message)
    
    elif success and not alias:
        # No alias needed (matches primary or other reason)
        logger.info(f"[process_name_change] No alias needed for CAPID {capid}: {error}")
        return (True, None, error or "No alias needed")
    
    else:
        # Failed to create alias
        logger.error(f"[process_name_change] Failed to create alias for CAPID {capid}: {error}")
        return (False, None, error or "Failed to create alias")


def check_and_process_name_changes_for_user(capid, workspace_user, capwatch_member):
    """
    Check a single user for name changes and process if detected.
    
    This is the main entry point for name change detection during sync.
    
    IMPORTANT: Only processes REAL name changes (last name changes, or legal first name changes).
    Does NOT treat nickname vs legal name differences as name changes.
    
    Args:
        capid: Member CAPID
        workspace_user: Google Workspace user dict
        capwatch_member: CAPWATCH member dict
    
    Returns:
        dict: Result with keys 'name_changed', 'alias_created', 'message'
    """
    logger = get_debug_logger()
    
    # Check custom schema First_Name field - if set, user has a nickname
    cap_schema = workspace_user.get("customSchemas", {}).get("CAP", {})
    legal_first_in_schema = cap_schema.get("First_Name", "").strip()
    has_nickname = bool(legal_first_in_schema)
    
    logger.debug(f"[check_and_process_name_changes_for_user] Checking CAPID {capid} for name changes")
    logger.debug(f"  Custom schema First_Name field: '{legal_first_in_schema}' (has_nickname: {has_nickname})")
    
    # Get nickname from pending_members if exists (fallback if not in schema)
    nickname = None
    nickname_source = None
    if not has_nickname:
        try:
            from utils.db import get_db
            db = get_db()
            pending_member = db.pending_members.find_one({"CAPID": capid})
            if pending_member:
                nickname = pending_member.get("Nickname", "").strip() if pending_member else None
                nickname = nickname if nickname else None  # Convert empty string to None
                if nickname:
                    nickname_source = "pending_members"
                    logger.debug(f"  Found nickname in pending_members: '{nickname}'")
                else:
                    logger.debug(f"  No nickname found in pending_members for CAPID {capid}")
            else:
                logger.debug(f"  No pending_members entry found for CAPID {capid}")
        except Exception as e:
            logger.warning(f"[check_and_process_name_changes_for_user] Could not fetch nickname for CAPID {capid}: {e}")
    else:
        nickname_source = "custom_schema"
        logger.debug(f"  Nickname detected via First_Name in custom schema (legal name: '{legal_first_in_schema}')")
    
    # If user has First_Name in schema, they have a nickname
    # In this case, we should only detect name changes if:
    # 1. Last name changed (real name change)
    # 2. Legal first name changed (First_Name in schema != CAPWATCH NameFirst)
    # We should NOT treat nickname vs legal name as a change
    
    if has_nickname:
        # User has nickname - only check for real name changes
        capwatch_first = capwatch_member.get("NameFirst", "").strip()
        capwatch_last = capwatch_member.get("NameLast", "").strip()
        
        ws_name = workspace_user.get("name", {})
        ws_family_name = ws_name.get("familyName", "").strip()
        
        # Normalize for comparison
        ws_last_normalized = normalize_for_comparison(ws_family_name)
        capwatch_last_normalized = normalize_for_comparison(capwatch_last)
        legal_first_in_schema_normalized = normalize_for_comparison(legal_first_in_schema)
        capwatch_first_normalized = normalize_for_comparison(capwatch_first)
        
        # Check if last name changed (real name change)
        last_name_changed = ws_last_normalized != capwatch_last_normalized
        
        # Check if legal first name changed (First_Name in schema != CAPWATCH NameFirst)
        # NOTE: We only process LAST name changes automatically. First name changes
        # require manual review since they might be nickname vs legal name confusion.
        legal_first_name_changed = legal_first_in_schema_normalized != capwatch_first_normalized
        
        # Only process if LAST name changed (real name change)
        # First name changes are logged but require manual review
        name_changed = last_name_changed
        
        if legal_first_name_changed and not last_name_changed:
            # Legal first name changed but last name didn't - log but don't auto-process
            logger.info(f"[check_and_process_name_changes_for_user] Legal first name change detected for CAPID {capid} (user has nickname):")
            logger.info(f"  Schema First_Name (legal): '{legal_first_in_schema}' (normalized: '{legal_first_in_schema_normalized}')")
            logger.info(f"  CAPWATCH NameFirst (legal): '{capwatch_first}' (normalized: '{capwatch_first_normalized}')")
            logger.info(f"  Last name unchanged: '{ws_family_name}' == '{capwatch_last}'")
            logger.info(f"  This requires manual review - skipping auto-processing")
            return {
                'name_changed': False,
                'alias_created': None,
                'message': 'Legal first name change detected but requires manual review (user has nickname)'
            }
        
        if name_changed:
            # Extract displayed first name from workspace (nickname)
            ws_given_name = ws_name.get("givenName", "").strip()
            
            # Handle "Ch " prefix before ranks (e.g., "Ch Capt Michael", "Ch Maj Mark")
            ws_given_name_no_ch = ws_given_name
            has_ch_prefix = False
            if ws_given_name.startswith("Ch "):
                ws_given_name_no_ch = ws_given_name[3:].strip()  # Remove "Ch "
                has_ch_prefix = True
                logger.debug(f"[check_and_process_name_changes_for_user] Detected 'Ch ' prefix in givenName: '{ws_given_name}'")
            
            # Remove rank prefix
            ranks = ["Capt", "Lt Col", "Col", "Maj", "1st Lt", "2nd Lt", "SM", "MSgt", "TSgt", "SSgt", "CMSgt", "Chief"]
            ws_first_name_only = ws_given_name_no_ch
            rank_found = None
            for rank in ranks:
                if ws_given_name_no_ch.startswith(f"{rank} "):
                    ws_first_name_only = ws_given_name_no_ch[len(rank):].strip()
                    rank_found = rank
                    logger.debug(f"[check_and_process_name_changes_for_user] Stripped rank '{rank}' from givenName: '{ws_given_name_no_ch}' -> '{ws_first_name_only}'")
                    break
            
            if rank_found is None and ws_given_name_no_ch:
                logger.debug(f"[check_and_process_name_changes_for_user] No rank prefix found in givenName: '{ws_given_name_no_ch}'")
            
            # For last name changes, use displayed name (nickname) for alias creation
            # The legal name doesn't change for last name changes
            old_first = ws_first_name_only  # Use displayed nickname (without rank/Ch prefix)
            new_first = ws_first_name_only  # Keep same nickname
            old_last = ws_family_name
            new_last = capwatch_last
            
            logger.info(f"[check_and_process_name_changes_for_user] Last name change detected (user has nickname from {nickname_source}):")
            logger.info(f"  Workspace displayed name: '{ws_first_name_only} {ws_family_name}'")
            logger.info(f"  Workspace full givenName: '{ws_given_name}'")
            logger.info(f"  CAPWATCH: '{ws_first_name_only} {capwatch_last}'")
            logger.info(f"  Legal names (unchanged): '{legal_first_in_schema} {capwatch_first}'")
            logger.info(f"  Will create alias using displayed name: '{old_first}.{old_last}@domain'")
        else:
            # No real name change - nickname vs legal name is not a change
            logger.debug(f"[check_and_process_name_changes_for_user] No real name change for CAPID {capid}:")
            logger.debug(f"  Last name unchanged: '{ws_family_name}' == '{capwatch_last}'")
            logger.debug(f"  Nickname differences ignored (displayed vs legal name is not a change)")
            return {
                'name_changed': False,
                'alias_created': None,
                'message': 'No real name change detected (nickname differences ignored)'
            }
    else:
        # User doesn't have nickname - use standard detection
        logger.debug(f"[check_and_process_name_changes_for_user] User has no nickname - using standard detection")
        name_changed, old_first, old_last, new_first, new_last = detect_name_change(
            workspace_user, capwatch_member, nickname
        )
    
    if not name_changed:
        logger.debug(f"[check_and_process_name_changes_for_user] No name change detected for CAPID {capid}")
        return {
            'name_changed': False,
            'alias_created': None,
            'message': 'No name change detected'
        }
    
    # Process the name change
    primary_email = workspace_user.get("primaryEmail", "")
    success, alias, message = process_name_change(
        capid, primary_email, old_first, old_last, new_first, new_last
    )
    
    # Log the name change to database
    if success:
        try:
            from utils.db import get_db
            db = get_db()
            
            name_change_record = {
                "CAPID": capid,
                "primary_email": primary_email,
                "old_first_name": old_first,
                "old_last_name": old_last,
                "new_first_name": new_first,
                "new_last_name": new_last,
                "alias_created": alias,
                "detected_at": datetime.utcnow(),
                "processed": True,
                "success": success
            }
            
            db.name_changes.insert_one(name_change_record)
            logger.info(f"Logged name change for CAPID {capid} to database")
            
        except Exception as e:
            logger.error(f"Failed to log name change for CAPID {capid}: {e}")
    
    return {
        'name_changed': True,
        'alias_created': alias,
        'message': message,
        'success': success
    }


# Test function
if __name__ == "__main__":
    print("=== Name Change Detection Tests ===\n")
    
    # Test name normalization
    print("Test 1: Name normalization")
    test_names = [
        ("O'Brien", "obrien"),
        ("Mary-Ann", "maryann"),
        ("Smith Jr.", "smithjr"),
    ]
    for name, expected in test_names:
        result = normalize_for_comparison(name)
        status = "✓" if result == expected else "✗"
        print(f"  {status} '{name}' → '{result}' (expected: '{expected}')")
    
    print("\n=== Tests Complete ===")
