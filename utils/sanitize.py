"""
Input sanitization utilities to prevent injection attacks (XSS, NoSQL injection, etc.)
"""

import re
import html
from urllib.parse import quote


def sanitize_string(value, max_length=None, allow_html=False):
    """
    Sanitize a string input to prevent XSS and injection attacks.
    
    Args:
        value: The input string to sanitize
        max_length: Optional maximum length (truncates if longer)
        allow_html: If True, allows HTML but still removes dangerous patterns (for admin template editing). Default False.
    
    Returns:
        Sanitized string
    """
    if not value:
        return ""
    
    # Convert to string and strip whitespace
    value = str(value).strip()
    
    # Truncate if max_length specified
    if max_length and len(value) > max_length:
        value = value[:max_length]
    
    # Remove dangerous patterns even if HTML is allowed
    dangerous_patterns = [
        (r'<script[^>]*>.*?</script>', ''),  # Script tags
        (r'javascript:', ''),                # JavaScript protocol
        (r'on\w+\s*=', ''),                   # Event handlers like onclick=
    ]
    
    for pattern, replacement in dangerous_patterns:
        value = re.sub(pattern, replacement, value, flags=re.IGNORECASE | re.DOTALL)
    
    # If HTML is not allowed, escape HTML entities to prevent XSS
    if not allow_html:
        value = html.escape(value)
    
    return value


def sanitize_numeric(value, min_value=None, max_value=None):
    """
    Sanitize and validate a numeric input.
    
    Args:
        value: The input value (string or number)
        min_value: Optional minimum value
        max_value: Optional maximum value
    
    Returns:
        Integer value if valid, None otherwise
    """
    if not value:
        return None
    
    try:
        # Remove any non-numeric characters except negative sign
        cleaned = re.sub(r'[^\d-]', '', str(value))
        num = int(cleaned)
        
        if min_value is not None and num < min_value:
            return None
        if max_value is not None and num > max_value:
            return None
        
        return num
    except (ValueError, TypeError):
        return None


def sanitize_email(value):
    """
    Sanitize and validate an email address.
    
    Args:
        value: The email input
    
    Returns:
        Sanitized email or None if invalid
    """
    if not value:
        return None
    
    # Strip and lowercase
    email = str(value).strip().lower()
    
    # Basic email validation regex
    email_pattern = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
    
    if not re.match(email_pattern, email):
        return None
    
    # Escape any potential XSS in email (though it shouldn't pass regex if malicious)
    email = html.escape(email)
    
    return email


def sanitize_capid(value):
    """
    Sanitize a CAPID input (must be numeric, positive integer).
    
    Args:
        value: The CAPID input
    
    Returns:
        Sanitized CAPID string or None if invalid
    """
    if not value:
        return None
    
    # Use sanitize_numeric but ensure it's positive
    num = sanitize_numeric(value, min_value=1)
    
    if num is None:
        return None
    
    return str(num)


def sanitize_search_query(value, max_length=200):
    """
    Sanitize a search query input.
    
    Args:
        value: The search query
        max_length: Maximum length for search query
    
    Returns:
        Sanitized search query
    """
    if not value:
        return ""
    
    # Sanitize as string (escapes HTML/XSS)
    sanitized = sanitize_string(value, max_length=max_length, allow_html=False)
    
    # Remove any MongoDB operators that could be used for injection
    # This prevents NoSQL injection in search queries
    dangerous_patterns = [
        r'\$[a-zA-Z]+',  # MongoDB operators like $gt, $ne, etc.
        r'\{',           # Opening brace (potential for injection)
        r'\}',           # Closing brace
        r'\[',           # Opening bracket
        r'\]',           # Closing bracket
    ]
    
    for pattern in dangerous_patterns:
        sanitized = re.sub(pattern, '', sanitized)
    
    return sanitized.strip()


def sanitize_text_input(value, max_length=None):
    """
    Sanitize a general text input (nickname, signature, initials, etc.).
    
    Args:
        value: The text input
        max_length: Optional maximum length
    
    Returns:
        Sanitized text
    """
    if not value:
        return ""
    
    # Sanitize as string (escapes HTML/XSS)
    sanitized = sanitize_string(value, max_length=max_length, allow_html=False)
    
    # Remove any script tags or dangerous patterns
    dangerous_patterns = [
        r'<script[^>]*>.*?</script>',  # Script tags
        r'javascript:',                # JavaScript protocol
        r'on\w+\s*=',                 # Event handlers like onclick=
    ]
    
    for pattern in dangerous_patterns:
        sanitized = re.sub(pattern, '', sanitized, flags=re.IGNORECASE | re.DOTALL)
    
    return sanitized.strip()

