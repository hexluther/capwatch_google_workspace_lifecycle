from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required
from utils.template_store import load_templates, get_template, set_template, DEFAULT_TEMPLATES
from utils.admin_logging import log_system_change
from utils.permissions import require_superadmin
from utils.env_config import get_workspace_domain

admin_templates_bp = Blueprint(
    'admin_templates', __name__, url_prefix='/admin/templates'
)

@admin_templates_bp.route('/', methods=['GET'])
@login_required
@require_superadmin
def list_templates():
    """
    List all email templates with their friendly names in workflow order.
    """
    templates = load_templates()
    
    # Define the display order (workflow order)
    template_order = [
        'tos_invite',
        'tos_reminder',
        'login_reminder',
        'inactive_notice',
        'reactivate_notice',
        'name_change_alias_created',
        'discovered_account_credentials',
        'provision_notice',
        'admin_notice',
        'admin_reset_notice',
        'tos_accepted_notice',
        'tos_template',
        'cadet_tos_invite',
        'cadet_tos_template',
        'parental_consent_invite',
        'parent_consent_form',
        'expired_token'
    ]
    
    # Create ordered dict based on template_order, then add any extras not in the list
    ordered_templates = {}
    for key in template_order:
        if key in templates:
            ordered_templates[key] = templates[key]
    
    # Add any templates not in the predefined order (for future additions)
    for key, value in templates.items():
        if key not in ordered_templates:
            ordered_templates[key] = value
    
    return render_template('admin_templates_list.html', templates=ordered_templates)


@admin_templates_bp.route('/<key>', methods=['GET', 'POST'])
@login_required
@require_superadmin
def edit_template(key):
    """
    View or update the subject/body of a specific template.
    """
    tpl = get_template(key)
    if not tpl:
        flash(f"Template '{key}' not found.", 'error')
        return redirect(url_for('admin_templates.list_templates'))

    if request.method == 'POST':
        # Handle restore default (value is '1' only when the modal was confirmed)
        if request.form.get('restore_default') == '1':
            default_tpl = DEFAULT_TEMPLATES.get(key)
            if default_tpl:
                set_template(key, default_tpl)
                
                # Log the template restore
                from flask_login import current_user
                log_system_change(current_user.id, "template_edit", {
                    "template_key": key,
                    "template_name": default_tpl.get('name', key),
                    "action": "restore_default"
                })
                # Flash message removed - changes are logged in admin logs
            else:
                flash("No default available to restore for this template.", 'error')
            return redirect(url_for('admin_templates.edit_template', key=key))

        # Sanitize template inputs (allow HTML for templates since admins edit them)
        from utils.sanitize import sanitize_string
        new_subject = sanitize_string(request.form.get('subject', tpl.get('subject', '')), allow_html=False)
        new_body    = sanitize_string(request.form.get('body',    tpl.get('body',    '')), allow_html=True)  # Allow HTML for email templates

        # Save-time validation for TOS template placeholders
        if key == 'tos_template':
            required_tokens = [
                '__NICKNAME_ENTRY__',
                '__INITIALS_SIGNATURE_ENTRY__',
                '__FULL_NAME_SIGNATURE_ENTRY__',
                '__SUBMIT_BUTTON__'
            ]
            missing = [tok for tok in required_tokens if tok not in new_body]
            if missing:
                flash(
                    "Cannot save. Missing required placeholders: " + ", ".join(missing),
                    'error'
                )
                # Re-render page with entered content without saving
                tpl['subject'] = new_subject
                tpl['body'] = new_body
                return render_template(
                    'admin_template_edit.html', key=key, template=tpl, fields=_merge_fields_for(key), field_help=_field_help_for(key)
                )

        tpl['subject'] = new_subject
        tpl['body']    = new_body
        set_template(key, tpl)
        
        # Log the template change
        from flask_login import current_user
        log_system_change(current_user.id, "template_edit", {
            "template_key": key,
            "template_name": tpl.get('name', key),
            "action": "update"
        })
        # Flash message removed - changes are logged in admin logs
        # Stay on this edit page
        return redirect(url_for('admin_templates.edit_template', key=key))

    fields = _merge_fields_for(key)
    field_help = _field_help_for(key)

    return render_template('admin_template_edit.html', key=key, template=tpl, fields=fields, field_help=field_help)


def _merge_fields_for(key):
    """Return merge fields list for a template key."""
    merge_fields = {
        'tos_invite':       ['first_name', 'last_name', 'rank', 'nick_name', 'tos_link', 'token_expiration_days'],
        'tos_reminder':     ['first_name', 'last_name', 'rank', 'tos_link', 'token_expiration_days'],
        'login_reminder':   ['first_name', 'last_name', 'rank', 'nick_name', 'email', 'temp_password', 'provision_link', 'members_unit', 'provisioned_datetime', 'is_reset'],
        'provision_notice': ['first_name', 'last_name', 'rank', 'nick_name', 'email', 'password', 'provision_link'],
        'admin_notice':     [
            'capid', 'first_name', 'last_name', 'rank', 'nick_name', 'members_unit', 'provisioned_email', 'temp_password', 'provisioned_datetime'
        ],
        'admin_reset_notice': [
            'capid', 'first_name', 'last_name', 'rank', 'workspace_email', 'contact_email', 'reset_by', 'reset_datetime', 'temp_password', 'is_resend'
        ],
        # For tos_template we show both context variables and required form placeholders
        'tos_template':     ['capid', 'error', '__NICKNAME_ENTRY__', '__INITIALS_SIGNATURE_ENTRY__', '__FULL_NAME_SIGNATURE_ENTRY__', '__SUBMIT_BUTTON__'],
        'expired_token':    [],  # No variables needed - universal template
        'inactive_notice':  ['capid', 'first_name', 'last_name', 'rank', 'workspace_email', 'contact_email', 'reason', 'moved_datetime'],
        'reactivate_notice': ['capid', 'first_name', 'last_name', 'rank', 'workspace_email', 'contact_email', 'reactivated_datetime'],
        'tos_accepted_notice': ['capid', 'first_name', 'last_name', 'rank', 'contact_email', 'accepted_datetime'],
        'cadet_tos_invite': ['first_name', 'last_name', 'rank', 'tos_link', 'token_expiration_days', 'selected_domain', 'notes'],
        'cadet_tos_template': ['capid', 'rank', 'first_name', 'last_name', 'selected_domain', 'error'],
        'parental_consent_invite': ['cadet_name', 'consent_link', 'token_expiration_days', 'selected_domain', 'notes'],
        'parent_consent_form':    ['cadet_name', 'error'],
    }
    return merge_fields.get(key, [])


def _field_help_for(key):
    """Return a dict of field -> description for display."""
    help_text = {
        'tos_invite': {
            'tos_link': 'URL for the member to open the Terms of Service page',
            'token_expiration_days': 'Number of days before the link expires'
        },
        'tos_reminder': {
            'tos_link': 'URL for the member to open the Terms of Service page',
            'token_expiration_days': 'Number of days before the link expires'
        },
        'login_reminder': {
            'email': 'Provisioned Workspace email address',
            'temp_password': 'Temporary password to sign in',
            'provision_link': 'Secure link to view credentials',
            'members_unit': 'Member\'s CAP unit',
            'provisioned_datetime': 'When the account was created',
            'is_reset': 'Boolean flag for password reset'
        },
        'provision_notice': {
            'email': 'Provisioned Workspace email address',
            'password': 'Temporary password to sign in'
        },
        'admin_notice': {
            'provisioned_email': 'User\'s provisioned Workspace email',
            'provisioned_datetime': 'When the account was created',
            'temp_password': 'Temporary password if included'
        },
        'admin_reset_notice': {
            'workspace_email': 'User\'s workspace email address',
            'contact_email': 'User\'s contact email address',
            'reset_by': 'Email of admin who performed the reset',
            'reset_datetime': 'When the reset was performed',
            'temp_password': 'New temporary password',
            'is_resend': 'Boolean flag to distinguish between password reset (false) and credential resend (true)'
        },
        'tos_template': {
            'capid': 'CAPID of the member displayed on the page',
            'error': 'Validation error message when fields are missing',
            'nickname_entry': 'Renders the Nickname/Preferred first name input (optional)',
            'initials_signature_entry': 'Renders the Initials input for acknowledgment',
            'full_name_signature_entry': 'Renders the Full Name signature input',
            'submit_button': 'Renders the form\'s submit button'
        },
        'expired_token': {
            'note': 'Universal template for expired tokens - no variables needed'
        },
        'inactive_notice': {
            'capid': 'CAPID of the member',
            'workspace_email': 'User\'s workspace email address',
            'contact_email': 'User\'s contact email address (where the email is sent)',
            'reason': 'Reason for the move (e.g., "Unit 000" or "Not in CAPWATCH")',
            'moved_datetime': 'Date and time when the account was moved to inactive status'
        },
        'reactivate_notice': {
            'capid': 'CAPID of the member',
            'workspace_email': 'User\'s workspace email address',
            'contact_email': 'User\'s contact email address (where the email is sent)',
            'reactivated_datetime': 'Date and time when the account was reactivated'
        },
        'tos_accepted_notice': {
            'capid': 'CAPID of the member',
            'contact_email': 'User\'s contact email address (where the email is sent)',
            'accepted_datetime': 'Date and time when the Terms of Service were accepted'
        },
        'cadet_tos_invite': {
            'tos_link': 'URL for the cadet to open the TOS acceptance page',
            'token_expiration_days': 'Number of days before the link expires',
            'selected_domain': 'The workspace domain chosen for this cadet (e.g. your Workspace domain)',
            'notes': 'Optional note from the Wing Commander included in the invite'
        },
        'cadet_tos_template': {
            'capid': 'CAPID of the cadet',
            'rank': 'Cadet rank (e.g. C/2d Lt)',
            'first_name': 'Cadet first name',
            'last_name': 'Cadet last name',
            'selected_domain': 'The workspace domain chosen for this cadet (e.g. your Workspace domain)',
            'error': 'Validation error message if form submission fails',
        },
        'parental_consent_invite': {
            'cadet_name': 'Full name of the cadet',
            'consent_link': 'URL for the parent/guardian to submit consent',
            'token_expiration_days': 'Number of days before the consent link expires',
            'selected_domain': 'The workspace domain chosen for this cadet',
            'notes': 'Optional message from the Wing Commander included in the consent email (use {% if notes %}...{% endif %} to keep it conditional)',
        },
        'parent_consent_form': {
            'cadet_name': 'Full name of the cadet (displayed on the consent page)',
            'error': 'Optional error message displayed if the form fails validation',
        },
    }
    return help_text.get(key, {})


def _preview_sample_context(template_key: str) -> dict:
    """Sample merge values for Live Preview of email / text templates."""
    try:
        domain = get_workspace_domain() or "your-wing.example.org"
    except Exception:
        domain = "your-wing.example.org"
    samples = {
        "capid": "123456",
        "first_name": "Jane",
        "last_name": "Sample",
        "rank": "Capt",
        "nick_name": "Janey",
        "email": f"jsample@{domain}",
        "password": "(preview - not a real password)",
        "temp_password": "",  # reminders/admin notices: blank by design
        "tos_link": "https://example.invalid/tos?token=preview",
        "provision_link": "https://example.invalid/credentials/preview",
        "consent_link": "https://example.invalid/parent_consent?token=preview",
        "token_expiration_days": 7,
        "members_unit": "NER-XX-000",
        "provisioned_email": f"jsample@{domain}",
        "workspace_email": f"jsample@{domain}",
        "contact_email": "jane.sample@example.com",
        "provisioned_datetime": "2026-07-21 12:00 UTC",
        "accepted_datetime": "2026-07-21 12:00 UTC",
        "reset_datetime": "2026-07-21 12:00 UTC",
        "moved_datetime": "2026-07-21 12:00 UTC",
        "reactivated_datetime": "2026-07-21 12:00 UTC",
        "reset_by": f"admin@{domain}",
        "reason": "Membership inactive / Unit 000",
        "is_reset": False,
        "is_resend": False,
        "selected_domain": domain,
        "cadet_name": "C/2d Lt Jane Sample",
        "notes": "Sample notes for preview.",
        "error": None,
    }
    fields = _merge_fields_for(template_key)
    if not fields:
        return samples
    ctx = {}
    for f in fields:
        if f.startswith("__"):
            continue
        ctx[f] = samples.get(f, f"[preview:{f}]")
    for f in ("first_name", "last_name", "rank", "nick_name", "capid"):
        ctx.setdefault(f, samples[f])
    return ctx


@admin_templates_bp.route('/preview', methods=['POST'])
@login_required
@require_superadmin
def preview_template():
    """Render a raw preview of the posted template body in a new tab."""
    from flask import make_response
    from utils.template_render import render_stored_template, render_stored_email
    import html as html_lib

    body = request.form.get('body', '')
    template_key = request.form.get('template_key', '')

    _PREVIEW_DISABLE_FORMS = (
        '<script>Array.from(document.getElementsByTagName("form")).forEach(function(f){'
        'f.addEventListener("submit",function(e){e.preventDefault();alert("This is a preview. Form submission is disabled.");});});</script></body>'
    )

    # Special handling for expired_token template - it's a complete HTML page, no variables
    if template_key == 'expired_token' or (
        body.strip().startswith('<!DOCTYPE html>')
        and template_key not in ('tos_template', 'cadet_tos_template', 'parent_consent_form')
    ):
        # For complete HTML pages that are NOT the TOS/consent templates, render as-is
        html = body
    elif template_key == 'parent_consent_form':
        html = render_stored_template(
            body,
            cadet_name='C/2d Lt Jane Sample',
            error=None,
        )
        html = html.replace('</body>', _PREVIEW_DISABLE_FORMS)
    elif template_key == 'cadet_tos_template' or (
        body.strip().startswith('<!DOCTYPE html>') and template_key == 'cadet_tos_template'
    ):
        try:
            domain = get_workspace_domain() or "your-wing.example.org"
        except Exception:
            domain = "your-wing.example.org"
        html = render_stored_template(
            body,
            capid='123456',
            rank='C/2d Lt',
            first_name='Jane',
            last_name='Sample',
            selected_domain=domain,
            error=None,
        )
        html = html.replace('</body>', _PREVIEW_DISABLE_FORMS)
    elif template_key == 'tos_template' or '{{ nickname_entry' in body or '{{ initials_signature_entry' in body:
        nickname_entry = (
            '<label>Nickname/Preferred first name (optional - leave blank if you want to use your legal first name):</label><br>'
            '<small style="color:#666;">If provided, this will replace your legal first name in your Google Workspace account display name. Your email address will still use your legal first name.</small><br>'
            '<input type="text" name="nickname" id="nickname" maxlength="20" placeholder="e.g., if your legal name is Robert but you prefer Bob"><br><br>'
        )
        initials_signature_entry = (
            '<label>Enter your initials to acknowledge:</label><br>'
            '<input type="text" name="initials" maxlength="5" required><br><br>'
        )
        full_name_signature_entry = (
            '<label>Enter your full name as signature:</label><br>'
            '<input type="text" name="signature" required><br><br>'
        )
        submit_button = '<button type="submit">Agree &amp; Continue</button>'

        body = body.replace('{{ nickname_entry }}', nickname_entry)
        body = body.replace('{{ initials_signature_entry }}', initials_signature_entry)
        body = body.replace('{{ full_name_signature_entry }}', full_name_signature_entry)
        body = body.replace('{{ submit_button }}', submit_button)
        body = render_stored_template(body, capid='123456', error=None)
        html = f"""<!doctype html>
<html><head><meta charset='utf-8'><title>Template Preview</title>
<style>body{{font-family:Arial,sans-serif; margin:24px;}}</style></head>
<body>{body}
<script>Array.from(document.getElementsByTagName('form')).forEach(function(f){{
  f.addEventListener('submit', function(e){{ e.preventDefault(); alert('This is a preview. Form submission is disabled.'); }});
}});</script></body></html>"""
    else:
        # Email / plain-text templates: render Jinja with sample merge values
        sample = _preview_sample_context(template_key)
        try:
            rendered = render_stored_email(body, **sample)
        except Exception as exc:
            rendered = f"[Preview render error: {exc}]\n\n{body}"
        safe = html_lib.escape(rendered).replace("\n", "<br>\n")
        html = f"""<!doctype html>
<html><head><meta charset='utf-8'><title>Template Preview</title>
<style>body{{font-family:Arial,sans-serif; margin:24px; line-height:1.45;}}</style></head>
<body>
<p style="color:#666;font-size:0.9em;">Live Preview - sample data (not a real send)</p>
<div>{safe}</div>
</body></html>"""

    resp = make_response(html)
    resp.headers['Content-Security-Policy'] = "default-src 'self' 'unsafe-inline' data:"
    return resp
