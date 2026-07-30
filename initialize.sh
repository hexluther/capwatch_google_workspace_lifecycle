#!/usr/bin/env bash
# CAPWATCH Google Workspace Dashboard - local initialization (Linux / Ubuntu)

set -euo pipefail

RECREATE_VENV=0
for arg in "$@"; do
  case "$arg" in
    --recreate-venv|-r)
      RECREATE_VENV=1
      ;;
    -h|--help)
      echo "Usage: ./initialize.sh [--recreate-venv]"
      echo ""
      echo "Creates or updates the local .venv, installs requirements,"
      echo "and runs a light .env checklist."
      echo "If .env is missing, copies .env.sample to .env and exits"
      echo "so you can fill in wing values first."
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      echo "Usage: ./initialize.sh [--recreate-venv]" >&2
      exit 1
      ;;
  esac
done

get_env_value() {
  local env_path="$1"
  local key="$2"
  local line
  line="$(grep -E "^[[:space:]]*${key}[[:space:]]*=" "$env_path" | grep -vE "^[[:space:]]*#" | head -n 1 || true)"
  if [[ -z "$line" ]]; then
    return 0
  fi
  printf '%s' "${line#*=}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//'
}

echo ""
echo "CAPWATCH Google Workspace Dashboard - local initialization"
echo "---------------------------------------------------------"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_PATH="${SCRIPT_DIR}/.env"
ENV_EXAMPLE_PATH="${SCRIPT_DIR}/.env.sample"
VENV_PATH="${SCRIPT_DIR}/.venv"
VENV_PYTHON="${VENV_PATH}/bin/python"
REQUIREMENTS_PATH="${SCRIPT_DIR}/requirements.txt"

if [[ ! -f "$ENV_PATH" ]]; then
  if [[ -f "$ENV_EXAMPLE_PATH" ]]; then
    cp "$ENV_EXAMPLE_PATH" "$ENV_PATH"
    echo "Created .env from .env.sample. Edit .env with your wing values, then re-run ./initialize.sh."
    exit 1
  fi
  echo ".env not found at $ENV_PATH (and no .env.sample to copy)." >&2
  exit 1
fi

if [[ ! -f "$REQUIREMENTS_PATH" ]]; then
  echo "requirements.txt not found at $REQUIREMENTS_PATH" >&2
  exit 1
fi

PYTHON_CMD=""
if command -v python3 >/dev/null 2>&1; then
  PYTHON_CMD="python3"
elif command -v python >/dev/null 2>&1; then
  # Prefer an actual Python 3 interpreter if "python" is available
  if python -c 'import sys; raise SystemExit(0 if sys.version_info[0] >= 3 else 1)' 2>/dev/null; then
    PYTHON_CMD="python"
  fi
fi

if [[ -z "$PYTHON_CMD" ]]; then
  echo "Python 3 not found. Install Python 3.10+ (for example: sudo apt install python3 python3-venv python3-pip) and re-run ./initialize.sh." >&2
  exit 1
fi

PY_MAJOR_MINOR="$("$PYTHON_CMD" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
PY_OK="$("$PYTHON_CMD" -c 'import sys; print(1 if sys.version_info >= (3, 10) else 0)')"
if [[ "$PY_OK" != "1" ]]; then
  echo "Python 3.10+ is required (found ${PY_MAJOR_MINOR})." >&2
  exit 1
fi

if [[ "$RECREATE_VENV" -eq 1 && -d "$VENV_PATH" ]]; then
  echo "Removing existing virtual environment (.venv)..."
  rm -rf "$VENV_PATH"
fi

if [[ ! -x "$VENV_PYTHON" ]]; then
  echo "Creating virtual environment at .venv..."
  "$PYTHON_CMD" -m venv "$VENV_PATH"
fi

echo "Upgrading pip/setuptools/wheel..."
"$VENV_PYTHON" -m pip install --upgrade pip setuptools wheel

echo "Installing Python dependencies..."
"$VENV_PYTHON" -m pip install -r "$REQUIREMENTS_PATH"

OUTPUT_DIR="$(get_env_value "$ENV_PATH" "OUTPUT_DIR")"
if [[ -n "$OUTPUT_DIR" ]]; then
  if [[ ! -d "$OUTPUT_DIR" ]]; then
    echo "Creating OUTPUT_DIR: $OUTPUT_DIR"
    mkdir -p "$OUTPUT_DIR"
  else
    echo "OUTPUT_DIR already exists: $OUTPUT_DIR"
  fi
fi

CHECKS=(
  GOOGLE_CLIENT_ID
  GOOGLE_CLIENT_SECRET
  GOOGLE_OAUTH_CLIENT_ID
  GOOGLE_OAUTH_CLIENT_SECRET
  SERVICE_ACCOUNT_FILE
  DELEGATED_USER
  BASE_URL
  REDIRECT_URI
  IT_SUPPORT_EMAIL
  PARENT_ORGID
)

ISSUES=()
for key in "${CHECKS[@]}"; do
  value="$(get_env_value "$ENV_PATH" "$key")"
  if [[ -z "$value" ]]; then
    ISSUES+=("${key} is blank")
    continue
  fi
  if [[ "$value" =~ change-me|example\.org|^https://onboard\.example\.org ]]; then
    ISSUES+=("${key} still has placeholder value")
  fi
done

SERVICE_ACCOUNT_FILE="$(get_env_value "$ENV_PATH" "SERVICE_ACCOUNT_FILE")"
if [[ -n "$SERVICE_ACCOUNT_FILE" && ! -f "$SERVICE_ACCOUNT_FILE" ]]; then
  ISSUES+=("SERVICE_ACCOUNT_FILE path not found: ${SERVICE_ACCOUNT_FILE}")
fi

PARENT_ORGID="$(get_env_value "$ENV_PATH" "PARENT_ORGID")"
if [[ -n "$PARENT_ORGID" && ! "$PARENT_ORGID" =~ ^[0-9]+$ ]]; then
  ISSUES+=("PARENT_ORGID must be numeric (ORGID from Organization.txt)")
fi

echo ""
echo "Initialization complete."
echo ""
echo "Next commands:"
echo "  ./.venv/bin/python run.py"

if [[ ${#ISSUES[@]} -gt 0 ]]; then
  echo ""
  echo "Configuration checklist before production run:"
  for issue in "${ISSUES[@]}"; do
    echo "  - $issue"
  done
fi
