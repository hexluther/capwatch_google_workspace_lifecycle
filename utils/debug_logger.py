"""
Comprehensive debugging logger for provisioning issues.
Log files are rotated daily and retained for LOGFILE_LIFESPAN_DAYS days (default 14).
"""

import os
import logging
from logging.handlers import TimedRotatingFileHandler
from functools import wraps

# How many daily backup files to keep (one per day = lifespan in days)
LOGFILE_LIFESPAN_DAYS = int(os.getenv("LOGFILE_LIFESPAN_DAYS", "14"))


def setup_debug_logger():
    """Setup dedicated debug logger for provisioning issues."""

    scripts_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts')
    os.makedirs(scripts_dir, exist_ok=True)

    logger = logging.getLogger('provisioning_debug')
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()

    log_file = os.path.join(scripts_dir, 'provisioning_debug.log')
    # Rotate at midnight; keep LOGFILE_LIFESPAN_DAYS daily backups then auto-delete older ones
    file_handler = TimedRotatingFileHandler(
        log_file,
        when='midnight',
        backupCount=LOGFILE_LIFESPAN_DAYS,
        encoding='utf-8',
        utc=True,
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(
        '%(asctime)s [%(levelname)s] %(funcName)s:%(lineno)d - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))

    logger.addHandler(file_handler)
    return logger

# Global debug logger
_debug_logger = None

def get_debug_logger():
    """Get the global debug logger"""
    global _debug_logger
    if _debug_logger is None:
        _debug_logger = setup_debug_logger()
    return _debug_logger

def log_provisioning_step(step_name, capid=None, **kwargs):
    """Log a provisioning step with all relevant details"""
    logger = get_debug_logger()
    
    message_parts = [f"STEP: {step_name}"]
    if capid:
        message_parts.append(f"CAPID: {capid}")
    
    for key, value in kwargs.items():
        if value is not None:
            message_parts.append(f"{key}: {value}")
    
    logger.info(" | ".join(message_parts))

def log_provisioning_error(step_name, capid, error, **kwargs):
    """Log a provisioning error with full context"""
    logger = get_debug_logger()
    
    message_parts = [f"ERROR in {step_name}", f"CAPID: {capid}", f"ERROR: {str(error)}"]
    
    for key, value in kwargs.items():
        if value is not None:
            message_parts.append(f"{key}: {value}")
    
    logger.error(" | ".join(message_parts))

def log_provisioning_success(step_name, capid, **kwargs):
    """Log a successful provisioning step"""
    logger = get_debug_logger()
    
    message_parts = [f"SUCCESS: {step_name}", f"CAPID: {capid}"]
    
    for key, value in kwargs.items():
        if value is not None:
            message_parts.append(f"{key}: {value}")
    
    logger.info(" | ".join(message_parts))

def debug_function_call(func):
    """Decorator to log function calls with parameters and results"""
    @wraps(func)
    def wrapper(*args, **kwargs):
        logger = get_debug_logger()
        
        # Log function entry
        logger.debug(f"ENTERING {func.__name__} with args={args}, kwargs={kwargs}")
        
        try:
            result = func(*args, **kwargs)
            logger.debug(f"EXITING {func.__name__} with result={result}")
            return result
        except Exception as e:
            logger.error(f"EXCEPTION in {func.__name__}: {str(e)}", exc_info=True)
            raise
    
    return wrapper

def log_database_operation(operation, collection, query=None, update=None, result=None, error=None):
    """Log database operations with full details"""
    logger = get_debug_logger()
    
    message_parts = [f"DB_OP: {operation}", f"COLLECTION: {collection}"]
    
    if query is not None:
        message_parts.append(f"QUERY: {query}")
    if update is not None:
        message_parts.append(f"UPDATE: {update}")
    if result is not None:
        message_parts.append(f"RESULT: {result}")
    if error is not None:
        message_parts.append(f"ERROR: {error}")
    
    if error:
        logger.error(" | ".join(message_parts))
    else:
        logger.debug(" | ".join(message_parts))

def log_google_api_call(operation, params=None, result=None, error=None):
    """Log Google API calls with full details"""
    logger = get_debug_logger()
    
    message_parts = [f"GOOGLE_API: {operation}"]
    
    if params is not None:
        message_parts.append(f"PARAMS: {params}")
    if result is not None:
        message_parts.append(f"RESULT: {result}")
    if error is not None:
        message_parts.append(f"ERROR: {error}")
    
    if error:
        logger.error(" | ".join(message_parts))
    else:
        logger.debug(" | ".join(message_parts))

def log_email_operation(operation, recipient=None, subject=None, result=None, error=None):
    """Log email operations with full details"""
    logger = get_debug_logger()
    
    message_parts = [f"EMAIL: {operation}"]
    
    if recipient is not None:
        message_parts.append(f"TO: {recipient}")
    if subject is not None:
        message_parts.append(f"SUBJECT: {subject}")
    if result is not None:
        message_parts.append(f"RESULT: {result}")
    if error is not None:
        message_parts.append(f"ERROR: {error}")
    
    if error:
        logger.error(" | ".join(message_parts))
    else:
        logger.debug(" | ".join(message_parts))
