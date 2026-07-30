# CAPWATCH Google Workspace Dashboard Setup

## 1) Pre-checks
- Install Python 3.10 or newer.
- Install MongoDB and confirm it is running.
- Confirm access to CAPWATCH input files.
- Confirm Google service account JSON path is valid.
- Confirm **domain-wide delegation (DWD)** on your Google service account (this app does **not** use GAM).
- DWD scopes should include at minimum:
  - `https://www.googleapis.com/auth/admin.directory.user`
  - `https://www.googleapis.com/auth/admin.directory.group.readonly`
  - `https://www.googleapis.com/auth/gmail.send` (mail)
  - `https://www.googleapis.com/auth/gmail.settings.basic` (CAPID default send-as)
  - `https://www.googleapis.com/auth/admin.directory.orgunit` (or `.readonly` if you list OUs via Admin SDK)

## 2) Google Workspace custom user schema (required)

Before provisioning or sync will work reliably, create a **custom user schema** in Google Admin. The app reads and writes this schema through the Admin SDK (`customSchemas.CAP`).

### Where to configure

In [Google Admin console](https://admin.google.com):

1. Go to **Directory** → **Users**.
2. Open **Manage custom attributes** (wording may vary by Admin console version).
3. Add a **custom schema** (not a single one-off attribute).

### Schema name (must match exactly)

| Setting | Value |
|--------|--------|
| Schema name | `CAP` |

Field names are case-sensitive. They must match the table below or API updates will fail or be ignored.

### Fields to create on schema `CAP`

Create each field as **Text** unless your wing already standardized another type that accepts plain strings.

| Field name | Required for app | Used for |
|------------|------------------|----------|
| `CAPID` | **Yes** | Matching members to Workspace accounts (`CAPID_MATCH`), avoiding email collisions, provisioning, inactive/name-change handling |
| `First_Name` | Recommended | Stores **legal** first name when the account display name uses a nickname (`First_Name` populated, given name is nickname) |
| `Email` | Recommended | Member contact email stored on the account |
| `Rank` | Recommended | Member rank on the account; rank sweep keeps this in sync with CAPWATCH |
| `Charter` | Recommended | Unit charter string (e.g. `NER-PA-185`) |

`CAPID` is the critical field. Without it, sync cannot tie accounts to CAPWATCH members by CAPID and provisioning safety checks are weakened.

### What the app does with this schema

- **New accounts:** writes `CAP` fields when creating users (`create_workspace_user`).
- **Existing accounts:** can set `CAPID` and related fields during match/sync (`set_user_capid`).
- **Rank sweep:** updates `CAP.Rank` when display names change.
- **Name-change logic:** uses `CAP.First_Name` to tell nickname vs legal first name apart.
- **Suspends / cleanup:** can clear `CAPID` on accounts during name-change workflows.

### Quick verification in Admin

After schema exists, provision or sync one test member, then in Admin → Users → open that user → **Profile** / custom attributes:

- Schema **CAP** is present.
- `CAPID` matches the member's CAPWATCH CAPID.

If schema updates fail, check Admin audit logs and confirm the service account has Directory user read/write scope on `DELEGATED_USER`.

## 3) Organizational units (OUs)

The app uses **org unit paths** exactly as shown in Google Admin (leading `/`, case-sensitive).

### Recommended OU tree

Create a wing member tree under a Google Workspace OU root your organization chooses. The examples below use a root named **`/PRIM Managed`** (a Workspace folder name only; this application is not dependent on any other software product). Replace `{Wing}` with your organization's wing folder name (e.g. `PAWG Members` or `NMWG Members`). Configure the resulting paths in `.env`.

**Do not create** a `Testing` OU for production use. Skip any `.../Testing/...` paths.

Recommended structure:

```
/PRIM Managed
/PRIM Managed/{Wing} Members
/PRIM Managed/{Wing} Members/Automation
/PRIM Managed/{Wing} Members/Automation/API_Integrations
/PRIM Managed/{Wing} Members/Automation/ReportsAndDashboards
/PRIM Managed/{Wing} Members/Automation/ServiceAccounts
/PRIM Managed/{Wing} Members/Cadets
/PRIM Managed/{Wing} Members/Cadets/Ages13to17
/PRIM Managed/{Wing} Members/Cadets/Ages18to20
/PRIM Managed/{Wing} Members/Cadets/RestrictedPending
/PRIM Managed/{Wing} Members/Restricted
/PRIM Managed/{Wing} Members/Restricted/Cadets
/PRIM Managed/{Wing} Members/Restricted/SeniorMembers
/PRIM Managed/{Wing} Members/SeniorMembers
/PRIM Managed/{Wing} Members/SeniorMembers/Active
/PRIM Managed/{Wing} Members/SeniorMembers/Inactive
/PRIM Managed/{Wing} Members/SeniorMembers/Inactive/Deceased
/PRIM Managed/{Wing} Members/SeniorMembers/Inactive/Retired
/PRIM Managed/{Wing} Members/SeniorMembers/RestrictedPending
```

Other OUs in your domain (for example `/Groups`, `/Wing`, `/Classroom Instructors`) are outside this onboarding tree. You do not need to mirror those for this app.

### `.env` OU variables

| Variable | Purpose |
|----------|---------|
| `GOOGLE_OU_PATH` | Where **new** provisioned accounts are created (typically `.../SeniorMembers/Active`) |
| `INACTIVE_OU` | Auto-move target for inactive members (when Auto OU-Move is enabled) |
| `DECEASED_OU` | Auto-move target for deceased members |
| `RETIRED_OU` | Auto-move target for retired members |

### Reactivation behavior

When a member becomes active again in CAPWATCH (back from inactive status), the app moves their account to the **domain root OU `/`**, not back into `SeniorMembers/Active`.

That is current app behavior (`ROOT_OU = "/"` in the scheduler and admin inactive-OU tools). Plan your processes accordingly: reactivated users land at `/` until an admin moves them or your organization has another routine.

### Example `.env` OU paths

The paths below are examples only (e.g. a `PAWG Members` folder name). Substitute the OU paths used in your Google Workspace domain.

```
GOOGLE_OU_PATH=/PRIM Managed/PAWG Members/SeniorMembers/Active
INACTIVE_OU=/PRIM Managed/PAWG Members/SeniorMembers/Inactive
DECEASED_OU=/PRIM Managed/PAWG Members/SeniorMembers/Inactive/Deceased
RETIRED_OU=/PRIM Managed/PAWG Members/SeniorMembers/Inactive/Retired
```

## 4) Configure environment
- Copy or rename `.env.sample` to `.env` if you do not already have one:
  - Windows: `copy .env.sample .env`
  - Linux: `cp .env.sample .env`
- Open `.env` and set all OAuth values (`GOOGLE_CLIENT_SECRET` stays in `.env` only).
- Set `FLASK_SECRET_KEY` and `CRED_ENC_KEY` to long random values (see comments in `.env.sample`).
- Set `SERVICE_ACCOUNT_FILE`.
- Set `DELEGATED_USER`.
- Set `OUTPUT_DIR`.
- Set `IT_SUPPORT_EMAIL` (required; app will not start without it).
- Set `PARENT_ORGID` to your Wing's `ORGID` in `Organization.txt` (required; no default wing).
- Set `GOOGLE_WORKSPACE_DOMAIN` to your wing domain (required).
- Set `USERNAME_METHOD` to `Name` or `CAPID`.
- Set OU paths (`GOOGLE_OU_PATH`, `INACTIVE_OU`, `DECEASED_OU`, `RETIRED_OU`) from section 3.
- For a Windows service / nginx reverse proxy, set `FLASK_HOST=0.0.0.0`. Leave `127.0.0.1` for local testing.

## 5) Initialize

### Windows
- Run `.\initialize.bat`
- Optional reset: `.\initialize.ps1 -RecreateVenv`

### Linux / Ubuntu
- Make the script executable once: `chmod +x initialize.sh`
- Run `./initialize.sh`
- Optional reset: `./initialize.sh --recreate-venv`
- If `python3 -m venv` fails, install the venv package first (`sudo apt install python3-venv python3-pip`)

## 6) Run

### Windows
- Start with:
  - `.\.venv\Scripts\python.exe run.py`

### Linux / Ubuntu
- Start with:
  - `./.venv/bin/python run.py`

## 7) Quick validation
- Sign in to `/admin`.
- Confirm sync can run.
- Provision a test member.
- In Google Admin, confirm the test user has schema **CAP** with `CAPID` set.
- If `USERNAME_METHOD=CAPID`, confirm:
  - primary account is `CAPID@domain`
  - name alias is created
  - default send-as is set to alias
