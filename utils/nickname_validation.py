"""
Enhanced Nickname Validation System

Validates user-provided nicknames during TOS acceptance with comprehensive checks:
- Format validation (letters, spaces, hyphens, apostrophes only)
- Profanity filtering
- Comparison to legal first name (prevent misunderstanding)
- Capitalization normalization
"""

import re
import os
from pathlib import Path


# Profanity word list (simple implementation - can be enhanced with external file)
PROFANITY_LIST = {
    # Common profanity words (keep this list appropriate and minimal)
    # Add more as needed
    'damn', 'hell', 'crap', 'ass', 'bastard', 'bitch', 'fuck', 'shit',
    'asshole', 'dick', 'piss', 'douche', 'jackass', 'prick', 'slut',
    'whore', 'fag', 'nigger', 'nazi', 'terrorist'
}


def load_profanity_list():
    """
    Load profanity list from file if exists, otherwise use default list.
    
    File should be at project root: profanity_filter.txt
    One word per line.
    """
    try:
        profanity_file = Path(__file__).parent.parent / "profanity_filter.txt"
        if profanity_file.exists():
            with open(profanity_file, 'r', encoding='utf-8') as f:
                return {line.strip().lower() for line in f if line.strip()}
    except Exception:
        pass
    
    return PROFANITY_LIST


def contains_profanity(text):
    """
    Check if text contains profanity.
    
    Args:
        text: Text to check
    
    Returns:
        bool: True if profanity detected, False otherwise
    """
    if not text:
        return False
    
    text_lower = text.lower()
    profanity_words = load_profanity_list()
    
    # Check for exact word matches (word boundaries)
    for word in profanity_words:
        # Use word boundaries to avoid false positives
        # e.g., "assumption" shouldn't trigger "ass"
        pattern = r'\b' + re.escape(word) + r'\b'
        if re.search(pattern, text_lower):
            return True
    
    return False


def validate_and_clean_nickname(nickname, legal_first_name):
    """
    Comprehensive nickname validation per CAPWATCH requirements.
    
    Rules:
    1. Empty is OK (means user wants to use legal first name)
    2. Max 20 characters
    3. Only letters, spaces, hyphens, apostrophes allowed
    4. Must contain at least one letter
    5. No profanity
    6. Cannot be same as legal first name (user misunderstood)
    7. Normalize capitalization (lowercase then capitalize first letter)
    
    Args:
        nickname: User-provided nickname (may be empty)
        legal_first_name: User's legal first name from CAPWATCH
    
    Returns:
        tuple: (is_valid, cleaned_nickname, error_message)
            - is_valid: bool - True if valid or empty
            - cleaned_nickname: str or None - Capitalized nickname, or None if empty
            - error_message: str or None - Error description if invalid
    """
    # Empty is perfectly fine - means no nickname requested
    if not nickname or not nickname.strip():
        return (True, None, None)
    
    nickname = nickname.strip()
    
    # 1. Length check
    if len(nickname) > 20:
        return (False, None, "Nickname must be 20 characters or less")
    
    # 2. Format check - only letters, spaces, hyphens, apostrophes
    if not re.match(r"^[a-zA-Z\s\-']+$", nickname):
        return (
            False, 
            None, 
            "Nickname can only contain letters, spaces, hyphens, and apostrophes (no numbers or special characters)"
        )
    
    # 3. Must contain at least one letter
    if not re.search(r'[a-zA-Z]', nickname):
        return (False, None, "Nickname must contain at least one letter")
    
    # 4. Profanity filter
    if contains_profanity(nickname):
        return (False, None, "Please choose an appropriate nickname")
    
    # 5. Normalize: lowercase then capitalize first letter of each word
    # Handle cases like "mary ann" → "Mary Ann" or "o'brien" → "O'Brien"
    words = nickname.lower().split()
    capitalized_words = []
    
    for word in words:
        # Handle apostrophes (O'Brien, D'Angelo, etc.)
        if "'" in word:
            parts = word.split("'")
            capitalized_parts = [part.capitalize() if part else part for part in parts]
            capitalized_words.append("'".join(capitalized_parts))
        else:
            capitalized_words.append(word.capitalize())
    
    nickname_cleaned = ' '.join(capitalized_words)
    
    # 6. Check if same as legal first name (user misunderstood the assignment)
    if nickname_cleaned.lower() == legal_first_name.lower():
        return (
            False, 
            None, 
            f'Your legal first name is already "{legal_first_name}". Leave the nickname field blank if you want to use your legal name.'
        )
    
    # 7. Check for very similar names (catches common mistakes)
    # e.g., "Robert" + "Rob" is GOOD (legitimate nickname)
    # e.g., "Robert" + "Robby" is GOOD
    # e.g., "Robert" + "Robert J" is BAD (adding middle initial isn't a nickname)
    if legal_first_name.lower() in nickname_cleaned.lower() and len(nickname_cleaned) > len(legal_first_name):
        # User added something to their legal name (e.g., "Robert James" for legal "Robert")
        return (
            False,
            None,
            f'Nickname appears to be your legal first name with additions. Please enter just the nickname (e.g., "Bob" for "Robert"), or leave blank to use "{legal_first_name}".'
        )
    
    return (True, nickname_cleaned, None)


def get_display_name(first_name, nickname, rank, is_chaplain: bool = False):
    """
    Generate display name (givenName) for Google Workspace.

    Display name construction order:
        [Ch ] [Rank ] FirstName|Nickname

    Rules:
    - Chaplains always receive the "Ch " prefix (regardless of rank).
    - "SM" rank is treated as no rank (it is a membership category, not a title).
    - If a nickname is provided it replaces the legal first name in the display.

    Args:
        first_name:  Legal first name from CAPWATCH.
        nickname:    User-provided nickname (cleaned, or None).
        rank:        Rank abbreviation from CAPWATCH (or None).
        is_chaplain: True when DutyPosition.txt lists the member as a Chaplain.

    Returns:
        tuple: (display_name, legal_first_for_schema)
            - display_name:         What shows in Google Workspace givenName.
            - legal_first_for_schema: Legal first name stored in CAP.First_Name
                                      (only populated when a nickname is in use).
    """
    display_first = nickname if nickname else first_name

    # Build prefix: chaplain marker + rank (skip "SM")
    prefix_parts = []
    if is_chaplain:
        prefix_parts.append("Ch")
    if rank and rank.upper() != "SM":
        prefix_parts.append(rank)

    if prefix_parts:
        display_name = " ".join(prefix_parts) + " " + display_first
    else:
        display_name = display_first

    legal_first_for_schema = first_name if nickname else None

    return (display_name, legal_first_for_schema)


# Test function for development
if __name__ == "__main__":
    test_cases = [
        ("", "Robert", "Empty nickname"),
        ("Bob", "Robert", "Valid nickname"),
        ("robert", "Robert", "Same as legal name"),
        ("Robert James", "Robert", "Legal name with addition"),
        ("123", "John", "Numbers only"),
        ("Mary Ann", "Mary", "Two-word nickname"),
        ("O'Brien", "Brien", "Apostrophe"),
        ("Test-Name", "Different", "Hyphenated"),
        ("X Æ A-12", "Regular", "Invalid characters"),
        ("Bob", "Bob", "Same as legal (should fail)"),
    ]
    
    print("=== Nickname Validation Tests ===\n")
    for nickname, legal, description in test_cases:
        is_valid, cleaned, error = validate_and_clean_nickname(nickname, legal)
        status = "✓ PASS" if is_valid else "✗ FAIL"
        result = f"'{cleaned}'" if cleaned else "None"
        print(f"{status} | {description}")
        print(f"  Input: '{nickname}' (legal: '{legal}')")
        print(f"  Result: {result}")
        if error:
            print(f"  Error: {error}")
        print()
