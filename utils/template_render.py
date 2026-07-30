"""
Helpers to render stored Jinja templates for pages and email.
"""

from jinja2.sandbox import SandboxedEnvironment

_html_env = SandboxedEnvironment(autoescape=True)
_email_env = SandboxedEnvironment(autoescape=False)


def render_stored_template(body: str, **context) -> str:
    """Render a stored HTML page body."""
    if body is None:
        return ""
    return _html_env.from_string(body).render(**context)


def render_stored_email(body: str, **context) -> str:
    """Render a stored email subject or body (no HTML autoescape)."""
    if body is None:
        return ""
    return _email_env.from_string(body).render(**context)
