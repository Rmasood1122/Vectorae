#!/bin/bash
# Quick wrapper to run the bulk lead import script
# Sets up environment and executes import_leads.py

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_PATH="${SCRIPT_DIR}/import_leads.py"

# Check if script exists
if [[ ! -f "$SCRIPT_PATH" ]]; then
    echo "Error: import_leads.py not found at $SCRIPT_PATH"
    exit 1
fi

# Check Python version
PYTHON_VERSION=$(python3 --version 2>&1 | awk '{print $2}')
MIN_VERSION="3.11"

if ! python3 -c "import sys; sys.exit(0 if sys.version_info >= tuple(map(int, '$MIN_VERSION'.split('.'))) else 1)" 2>/dev/null; then
    echo "Error: Python $MIN_VERSION or higher is required (found $PYTHON_VERSION)"
    exit 1
fi

# Check required packages
echo "Checking dependencies..."
python3 -c "import requests" 2>/dev/null || {
    echo "Error: 'requests' package is required but not installed"
    echo "Install with: pip install requests"
    exit 1
}

# Check environment variables
if [[ -z "$VECTORAE_API_KEY" ]]; then
    echo "Error: VECTORAE_API_KEY environment variable is not set"
    echo ""
    echo "Set it with:"
    echo "  export VECTORAE_API_KEY='your_api_key_here'"
    exit 1
fi

if [[ -z "$VECTORAE_STRATEGY_ID" ]]; then
    echo "Error: VECTORAE_STRATEGY_ID environment variable is not set"
    echo ""
    echo "Set it with:"
    echo "  export VECTORAE_STRATEGY_ID='5b304b4f-87ff-47c8-a3e9-1cca20568fbd'"
    exit 1
fi

echo ""
echo "════════════════════════════════════════════════════════════"
echo "Vectorae Bulk Lead Import"
echo "════════════════════════════════════════════════════════════"
echo ""
echo "Configuration:"
echo "  API Key: ${VECTORAE_API_KEY:0:20}..."
echo "  Strategy ID: ${VECTORAE_STRATEGY_ID}"
echo "  API Base URL: ${VECTORAE_BASE_URL:-https://api.calendarharvest.com}"
echo ""
echo "Leads to import: 3"
echo "  1. James Lemaster (President @ Done Right Plumbing)"
echo "  2. Steve Akian (Founder @ Akian Plumbing)"
echo "  3. Matt Kidd (CEO @ Endless Energy)"
echo ""
echo "Starting import in 3 seconds... (Press Ctrl+C to cancel)"
echo "════════════════════════════════════════════════════════════"
sleep 3

# Run the script
python3 "$SCRIPT_PATH"
EXIT_CODE=$?

echo ""
if [[ $EXIT_CODE -eq 0 ]]; then
    echo "✓ Import completed successfully!"
else
    echo "✗ Import failed with exit code $EXIT_CODE"
    echo "See import_leads.log for details"
fi

exit $EXIT_CODE
