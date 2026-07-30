param(
    [switch]$RecreateVenv
)

$ErrorActionPreference = "Stop"

function Get-EnvValue {
    param(
        [string]$EnvPath,
        [string]$Key
    )

    $line = Get-Content $EnvPath | Where-Object {
        $_ -match "^\s*$Key\s*=" -and $_ -notmatch "^\s*#"
    } | Select-Object -First 1

    if (-not $line) {
        return $null
    }

    return (($line -split "=", 2)[1]).Trim()
}

Write-Host ""
Write-Host "CAPWATCH Google Workspace Dashboard - local initialization"
Write-Host "---------------------------------------------------------"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$envPath = Join-Path $projectRoot ".env"
$envExamplePath = Join-Path $projectRoot ".env.sample"
$venvPath = Join-Path $projectRoot ".venv"
$venvPython = Join-Path $venvPath "Scripts\python.exe"
$requirementsPath = Join-Path $projectRoot "requirements.txt"

if (-not (Test-Path $envPath)) {
    if (Test-Path $envExamplePath) {
        Copy-Item $envExamplePath $envPath
        Write-Host "Created .env from .env.sample. Edit .env with your wing values, then re-run initialize.ps1."
        exit 1
    }
    throw ".env not found at $envPath (and no .env.sample to copy)."
}

if (-not (Test-Path $requirementsPath)) {
    throw "requirements.txt not found at $requirementsPath"
}

$pythonCmd = $null
try {
    & py -3 --version *> $null
    if ($LASTEXITCODE -eq 0) {
        $pythonCmd = "py -3"
    }
} catch {}

if (-not $pythonCmd) {
    try {
        & python --version *> $null
        if ($LASTEXITCODE -eq 0) {
            $pythonCmd = "python"
        }
    } catch {}
}

if (-not $pythonCmd) {
    throw "Python 3 not found. Install Python 3.10+ and re-run initialize.ps1."
}

if ($RecreateVenv -and (Test-Path $venvPath)) {
    Write-Host "Removing existing virtual environment (.venv)..."
    Remove-Item $venvPath -Recurse -Force
}

if (-not (Test-Path $venvPython)) {
    Write-Host "Creating virtual environment at .venv..."
    if ($pythonCmd -eq "py -3") {
        & py -3 -m venv $venvPath
    } else {
        & python -m venv $venvPath
    }
}

Write-Host "Upgrading pip/setuptools/wheel..."
& $venvPython -m pip install --upgrade pip setuptools wheel

Write-Host "Installing Python dependencies..."
& $venvPython -m pip install -r $requirementsPath

$outputDir = Get-EnvValue -EnvPath $envPath -Key "OUTPUT_DIR"
if ($outputDir) {
    if (-not (Test-Path $outputDir)) {
        Write-Host "Creating OUTPUT_DIR: $outputDir"
        New-Item -ItemType Directory -Path $outputDir -Force | Out-Null
    } else {
        Write-Host "OUTPUT_DIR already exists: $outputDir"
    }
}

$checks = @(
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_SECRET",
    "SERVICE_ACCOUNT_FILE",
    "DELEGATED_USER",
    "BASE_URL",
    "REDIRECT_URI",
    "IT_SUPPORT_EMAIL",
    "PARENT_ORGID"
)

$issues = @()
foreach ($key in $checks) {
    $value = Get-EnvValue -EnvPath $envPath -Key $key
    if (-not $value) {
        $issues += "$key is blank"
        continue
    }
    if ($value -match "change-me|example\.org|^https://onboard\.example\.org") {
        $issues += "$key still has placeholder value"
    }
}

$serviceAccountFile = Get-EnvValue -EnvPath $envPath -Key "SERVICE_ACCOUNT_FILE"
if ($serviceAccountFile -and -not (Test-Path $serviceAccountFile)) {
    $issues += "SERVICE_ACCOUNT_FILE path not found: $serviceAccountFile"
}

$parentOrgid = Get-EnvValue -EnvPath $envPath -Key "PARENT_ORGID"
if ($parentOrgid -and $parentOrgid -notmatch '^\d+$') {
    $issues += "PARENT_ORGID must be numeric (ORGID from Organization.txt)"
}

Write-Host ""
Write-Host "Initialization complete."
Write-Host ""
Write-Host "Next commands:"
Write-Host "  .\.venv\Scripts\python.exe run.py"

if ($issues.Count -gt 0) {
    Write-Host ""
    Write-Host "Configuration checklist before production run:"
    foreach ($issue in $issues) {
        Write-Host "  - $issue"
    }
}

