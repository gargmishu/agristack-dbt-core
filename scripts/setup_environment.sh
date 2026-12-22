#!/usr/bin/env bash
# ==============================================================================
# AgriStack Zero-Trust Sovereign DPI Orchestrator - Environment Setup Script
# ==============================================================================
# Creates or verifies a Python >=3.11 virtual environment (.venv) and installs
# runtime + dev dependencies from pyproject.toml. Uses `uv` automatically if
# already installed; otherwise uses standard `python3 -m venv` and `pip`.
#
# Usage:
#   bash scripts/setup_environment.sh          # setup .venv + install .[dev]
#   bash scripts/setup_environment.sh --test   # also run the pytest suite
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

RUN_TESTS=0
for arg in "$@"; do
    case "${arg}" in
        --test) RUN_TESTS=1 ;;
        -h|--help)
            echo "Usage: bash scripts/setup_environment.sh [--test]"
            exit 0
            ;;
        *)
            echo "Unknown option: ${arg}" >&2
            echo "Usage: bash scripts/setup_environment.sh [--test]" >&2
            exit 2
            ;;
    esac
done

echo "======================================================================"
echo "  AgriStack DPI Orchestrator - Environment & Dependency Setup"
echo "======================================================================"
echo "Project Root: ${PROJECT_ROOT}"
echo "OS:           $(uname -s) ($(uname -m))"
echo "----------------------------------------------------------------------"

# Include common user/Homebrew bin directories without installing anything
export PATH="${HOME}/.local/bin:/opt/homebrew/bin:${PATH}"

# Step 1: Locate an existing Python >=3.11 interpreter
echo "[1/3] Locating Python >=3.11..."
PYTHON_BIN=""
for candidate in python3 python3.13 python3.12 python3.11; do
    if command -v "${candidate}" >/dev/null 2>&1; then
        if "${candidate}" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then
            PYTHON_BIN="$(command -v "${candidate}")"
            break
        fi
    fi
done

if [ -z "${PYTHON_BIN}" ]; then
    echo "ERROR: Python 3.11+ is required but was not found on PATH." >&2
    echo "Install Python 3.11+ (e.g., via Homebrew, apt, or python.org) and re-run." >&2
    exit 1
fi
echo "  Using: ${PYTHON_BIN} ($("${PYTHON_BIN}" --version))"

# Prefer `uv` (faster package installer) if already installed on PATH; never
# download or install it automatically. Otherwise fall back to built-in venv + pip.
USE_UV=0
if command -v uv >/dev/null 2>&1; then
    USE_UV=1
    echo "  Installer: uv ($(uv --version))"
else
    echo "  Installer: standard venv + pip"
fi

# Step 2: Create or reuse .venv
echo "[2/3] Configuring virtual environment at .venv..."
VENV_PYTHON="${PROJECT_ROOT}/.venv/bin/python"
if [ ! -x "${VENV_PYTHON}" ] || ! "${VENV_PYTHON}" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then
    if [ "${USE_UV}" -eq 1 ]; then
        uv venv --python "${PYTHON_BIN}" .venv --clear
    else
        "${PYTHON_BIN}" -m venv --clear .venv
    fi
else
    echo "  Existing valid .venv found."
fi

# Step 3: Install runtime + dev dependencies from pyproject.toml
echo "[3/3] Installing dependencies (editable + dev extras)..."
if [ "${USE_UV}" -eq 1 ]; then
    uv pip install --python "${VENV_PYTHON}" -e ".[dev]"
else
    "${VENV_PYTHON}" -m pip install -e ".[dev]"
fi

echo "----------------------------------------------------------------------"
echo "Python: $("${VENV_PYTHON}" --version)"
echo "Pytest: $("${PROJECT_ROOT}/.venv/bin/pytest" --version | head -n 1)"
echo "Ruff:   $("${PROJECT_ROOT}/.venv/bin/ruff" --version)"
echo "----------------------------------------------------------------------"

if [ "${RUN_TESTS}" -eq 1 ]; then
    echo "Running pytest..."
    "${PROJECT_ROOT}/.venv/bin/pytest"
fi

echo "======================================================================"
echo "  Setup complete."
echo "  Run sandbox: PYTHONPATH=. .venv/bin/python scripts/run_e2e_webapp.py"
echo "  Run tests:   .venv/bin/pytest"
echo "======================================================================"
