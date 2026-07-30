# CAPWATCH Google Workspace Dashboard

Automates Google Workspace onboarding and account lifecycle work from CAPWATCH membership data. Point it at your wing's CAPWATCH export, Workspace domain, and OUs, and the same codebase runs for any Civil Air Patrol organization.

It covers member matching, TOS acceptance, provisioning, login follow-up, and inactive OU moves from one admin dashboard.

## What it does

- Syncs CAPWATCH member/contact data into the app workflow
- Matches members to existing Workspace accounts
- Sends TOS invites and reminder notifications
- Provisions accounts after TOS acceptance
- Tracks first login and status changes
- Manages inactive/deceased/retired OU placement
- Logs admin and system actions for review

## Core stack

- Python + Flask web app
- MongoDB for runtime data and workflow state
- Google Admin SDK for user/account operations
- Gmail API for outbound mail
- Local init scripts for Windows (`initialize.ps1` / `initialize.bat`) and Linux (`initialize.sh`)

## Quick start

1. Copy or rename `.env.sample` to `.env`, then fill in your wing values:
   - Windows: `copy .env.sample .env`
   - Linux: `cp .env.sample .env`
2. Run initialization (creates a venv and installs requirements). If `.env` is missing, the init script copies `.env.sample` for you and exits so you can edit it first:
   - Windows: `.\initialize.bat`
   - Linux / Ubuntu: `chmod +x initialize.sh` once, then `./initialize.sh`
3. Start the app:
   - Windows: `.\.venv\Scripts\python.exe run.py`
   - Linux / Ubuntu: `./.venv/bin/python run.py`
4. Open admin UI:
   - `http://localhost:5000/admin`

Full checklist: `SETUP.md`.

## Configuration

Credentials, CAPWATCH data, and runtime files are not in this repo. You supply them at deploy time via `.env` and local paths.

## Required pre-configuration

- Google service account with domain-wide delegation
- OAuth client values for web login flow
- Google Admin delegated mailbox (`DELEGATED_USER`)
- Custom user schema **`CAP`** in Google Admin (`CAPID` and related fields; see `SETUP.md`)
- OU paths in `.env` matching your Google Workspace tree (see `SETUP.md`)
- CAPWATCH data path (`CAPWATCH_DIR`)
- Writable output/data path (`OUTPUT_DIR`)
- MongoDB running and reachable
- `PARENT_ORGID` from CAPWATCH `Organization.txt` (required, no default)
- `IT_SUPPORT_EMAIL` set to the organization's monitored support mailbox (required)

If `USERNAME_METHOD=CAPID` and you want users to send from a readable alias by default, include Gmail settings scope in DWD:

- `https://www.googleapis.com/auth/gmail.settings.basic`

## Username modes

Set with `USERNAME_METHOD` in `.env`.

### Name mode

- Primary account is name-based (`first initial + last` pattern)
- Aliases may be added as needed

### CAPID mode

- Primary account is `CAPID@domain`
- Name alias like `first.last@domain` is created when available
- Provisioning attempts to set alias as default send-as

Stable account identity with a human-readable From address.

## Workflow status model

Typical progression:

1. `NOMATCH`
2. `PENDING_TOS` / `TOS_SENT`
3. `TOS_ACCEPTED`
4. `PROVISIONING_IN_PROGRESS`
5. `PENDING_LOGIN`
6. `ACTIVE` (after login detection)

Additional states exist for failures, manual review, inactive handling, and edge cases.

## Admin areas worth knowing

- Dashboard for sync/provisioning controls and health stats
- Admin Logs page for:
  - activity logs
  - failed operations
  - bulk operations
  - member list config (ignored CAPIDs, nickname overrides, reserved match emails)
- Template management for mail/TOS content
- Name change handling and discrepancy tools

## Key config values in `.env`

Start from `.env.sample` (copy/rename to `.env`). Inline comments there explain each setting.

- `GOOGLE_WORKSPACE_DOMAIN`
- `USERNAME_METHOD`
- `IT_SUPPORT_EMAIL` (required)
- `ADMIN_EMAILS`, `ADMIN_HELPER_EMAILS`, `SUPERADMIN_EMAILS`
- `RESET_AWARE_EMAILS`
- `CAPWATCH_DIR`, `OUTPUT_DIR`
- `PARENT_ORGID` (required, from `Organization.txt`)
- `SERVICE_ACCOUNT_FILE`, `DELEGATED_USER`
- `FLASK_HOST` / `PORT` (default binds localhost; use `0.0.0.0` behind nginx/NSSM)
- Reminder timers and OU paths

## How it runs

Flask admin UI plus a background scheduler in the same process. MongoDB holds workflow state. Google Admin SDK and Gmail API do the Workspace and mail work. Config comes from `.env` (and System Settings in Mongo for most non-secret knobs).

## Ops notes

- Keep `.env` and credential files private (`.env` is gitignored; `.env.sample` is the template in git)
- Use a dedicated service account and the least scopes you need
- Back up MongoDB; it is the source of truth for workflow data
- When provisioning fails, check system/admin logs first
- Do not expose the Flask process directly to the internet; put nginx (or similar) in front and set `FLASK_HOST=0.0.0.0` only for that local proxy hop

## Troubleshooting basics

- OAuth callback issues:
  - verify `BASE_URL` and `REDIRECT_URI` exactly match Google config
- Missing CAP schema updates:
  - confirm schema name `CAP` and field names match `SETUP.md`
  - verify Directory user scopes on the delegated service account
- No mail sending:
  - verify Gmail delegation scopes and delegated mailbox access
- Alias send-as not set in CAPID mode:
  - verify `gmail.settings.basic` is in DWD

## Project layout

- `run.py` - app entrypoint
- `scheduler.py` - background loops (sync/reminder/login checks)
- `routes/` - Flask routes
- `data/` - sync/provisioning workflows
- `utils/` - API/db/helpers/templates store
- `templates/` - HTML views (mail/TOS bodies live in admin Template UI and `email_templates.json` under `OUTPUT_DIR`)
- `.env.sample` - config template (copy/rename to `.env`)
- `initialize.ps1` / `initialize.bat` - first-time setup on Windows
- `initialize.sh` - first-time setup on Linux / Ubuntu
- `SETUP.md` - short setup checklist

## Disclaimer

This software is an independently developed project. It is not an official product of Civil Air Patrol, the United States Air Force, or any specific Civil Air Patrol Wing. References to CAPWATCH and Google Workspace describe supported integrations and deployment requirements only.

## Author

Originally designed and developed by Jayson Hansen.

## License

This project is distributed under the terms described in the LICENSE file.

Copyright (c) 2026 Jayson Hansen.
