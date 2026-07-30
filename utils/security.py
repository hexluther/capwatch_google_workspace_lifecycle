# utils/security.py
"""
Security middleware to protect against common attacks and information disclosure.
Blocks access to sensitive files and directories, adds security headers.
"""

import re
from flask import request, Response, current_app

# Patterns for sensitive paths that should be blocked
SENSITIVE_PATTERNS = [
    r'^/\.git',           # .git directory and files
    r'^/\.env',           # .env files
    r'^/\.gitignore',     # .gitignore
    r'^/\.gitattributes', # .gitattributes
    r'^/\.gitmodules',    # .gitmodules
    r'^/\.htaccess',      # Apache .htaccess
    r'^/\.htpasswd',      # Apache .htpasswd
    r'^/\.ssh',           # SSH keys
    r'^/\.aws',           # AWS credentials
    r'^/\.docker',        # Docker config
    r'^/\.vscode',        # VS Code settings
    r'^/\.idea',          # IntelliJ IDEA settings
    r'^/\.DS_Store',      # macOS metadata
    r'^/\.svn',           # SVN repository
    r'^/\.hg',            # Mercurial repository
    r'^/\.bzr',           # Bazaar repository
    r'^/\.cvs',           # CVS repository
    r'^/\.config',        # Config files
    r'^/\.credentials',   # Credential files
    r'^/\.secrets',       # Secret files
    r'^/\.private',       # Private files
    r'^/\.backup',        # Backup files
    r'^/\.bak$',          # Backup files
    r'^/\.old$',          # Old files
    r'^/\.tmp$',          # Temporary files
    r'^/\.log$',          # Log files
    r'^/\.sql$',          # SQL dump files
    r'^/\.dump$',         # Database dump files
    r'^/\.(key|pem|p12|pfx|jks|keystore|truststore|crt|cer|der|p7b|p7c|p7m|p7s|spc)$',  # Certificate/key files
]

# Compile patterns for performance
COMPILED_PATTERNS = [re.compile(pattern, re.IGNORECASE) for pattern in SENSITIVE_PATTERNS]

# Suspicious patterns that should be logged (but may be legitimate routes)
SUSPICIOUS_PATTERNS = [
    r'\.\./',             # Path traversal attempts
    r'\.\.\\',           # Path traversal attempts (Windows)
    r'%2e%2e',           # URL encoded path traversal
    r'%2f',              # URL encoded slash
    r'%5c',              # URL encoded backslash
]

COMPILED_SUSPICIOUS = [re.compile(pattern, re.IGNORECASE) for pattern in SUSPICIOUS_PATTERNS]


def is_sensitive_path(path):
    """
    Check if a path matches any sensitive pattern.
    Returns True if the path should be blocked.
    """
    for pattern in COMPILED_PATTERNS:
        if pattern.search(path):
            return True
    return False


def is_suspicious_path(path):
    """
    Check if a path contains suspicious patterns.
    Returns True if the path should be logged as suspicious.
    """
    for pattern in COMPILED_SUSPICIOUS:
        if pattern.search(path):
            return True
    return False


def get_client_ip():
    """Get the client IP address from request."""
    if request.environ.get('HTTP_X_FORWARDED_FOR'):
        # Take the first IP if there are multiple
        return request.environ['HTTP_X_FORWARDED_FOR'].split(',')[0].strip()
    return request.environ.get('REMOTE_ADDR', 'unknown')


def security_middleware(app):
    """
    Add security middleware to Flask app.
    Blocks access to sensitive paths and adds security headers.
    """
    
    @app.before_request
    def block_sensitive_paths():
        """Block access to sensitive paths before processing request."""
        path = request.path
        
        # Check if path is sensitive
        if is_sensitive_path(path):
            # Log the attempt
            client_ip = get_client_ip()
            user_agent = request.headers.get('User-Agent', 'Unknown')
            current_app.logger.warning(
                f"[SECURITY] Blocked access to sensitive path: {path} from IP: {client_ip} "
                f"(User-Agent: {user_agent})"
            )
            
            # Return generic 404 - don't reveal that the path exists
            return Response("Not Found", status=404, mimetype='text/plain')
        
        # Log suspicious requests (but don't block them if they're legitimate routes)
        if is_suspicious_path(path):
            client_ip = get_client_ip()
            user_agent = request.headers.get('User-Agent', 'Unknown')
            current_app.logger.info(
                f"[SECURITY] Suspicious path detected: {path} from IP: {client_ip} "
                f"(User-Agent: {user_agent})"
            )
    
    @app.after_request
    def add_security_headers(response):
        """Add security headers to all responses."""
        # Prevent information disclosure
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['X-XSS-Protection'] = '1; mode=block'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        
        # Content Security Policy (adjust as needed for your app)
        # This is a basic CSP - you may need to adjust based on your needs
        csp = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://www.gstatic.com https://accounts.google.com; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https: http:; "
            "font-src 'self' data:; "
            "connect-src 'self' https://accounts.google.com https://www.googleapis.com; "
            "frame-src 'self' https://accounts.google.com; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self'; "
            "frame-ancestors 'none'; "
            "upgrade-insecure-requests;"
        )
        response.headers['Content-Security-Policy'] = csp
        
        # Remove server information
        response.headers.pop('Server', None)
        
        return response
