# Vectorae Bulk Lead Import Script

This document describes the `import_leads.py` script for bulk importing leads into Vectorae via the API.

## Overview

The script creates 3 leads and imports them into a specified strategy using the Vectorae bulk import API endpoint. It includes:

- **Authentication**: API key-based authentication (personal API key)
- **Error Handling**: Comprehensive error handling with retry logic
- **Logging**: Detailed logging to both console and file
- **Status Polling**: Waits for import validation to complete
- **Production-Ready**: Includes docstrings, type hints, and proper resource cleanup

## Leads to Import

The script imports the following 3 leads into the LeadValets strategy:

| Name | Title | Company | Phone | Email | Location |
|------|-------|---------|-------|-------|----------|
| James Lemaster | President | Done Right Plumbing | (804) 814-2509 | donerightplumbingllc@gmail.com | Aylett, VA |
| Steve Akian | Founder | Akian Plumbing | (617) 394-1921 | *(not provided)* | Watertown, MA |
| Matt Kidd | CEO | Endless Energy | 508-501-9990 | *(not provided)* | Marlborough, MA |

## Prerequisites

- Python 3.11+ (project requirement)
- `requests` library (included in `requirements.txt`)
- Active Vectorae API key
- LeadValets strategy ID: `5b304b4f-87ff-47c8-a3e9-1cca20568fbd`

## Installation

No additional installation needed. The script uses only standard library + `requests` which is already a project dependency.

```bash
# Verify requests is available
python3 -c "import requests; print(requests.__version__)"
```

## Configuration

Set the following environment variables:

```bash
# Your personal API key (required)
export VECTORAE_API_KEY="your_api_key_here"

# Target strategy ID (required)
export VECTORAE_STRATEGY_ID="5b304b4f-87ff-47c8-a3e9-1cca20568fbd"

# Optional: API base URL (defaults to https://api.calendarharvest.com)
export VECTORAE_BASE_URL="https://api.calendarharvest.com"
```

### Getting Your API Key

1. Log in to your Vectorae account
2. Navigate to Account Settings → API Keys
3. Create a new Personal API Key if you don't have one
4. Copy the key and set it in `VECTORAE_API_KEY`

### Strategy ID

The LeadValets strategy ID is: `5b304b4f-87ff-47c8-a3e9-1cca20568fbd`

This is already hardcoded in the script's lead data, but you can override it via the environment variable.

## Usage

### Quick Start

```bash
# Set environment variables
export VECTORAE_API_KEY="your_api_key_here"
export VECTORAE_STRATEGY_ID="5b304b4f-87ff-47c8-a3e9-1cca20568fbd"

# Run the script
python3 import_leads.py
```

### Verbose Output

```bash
# The script logs to both console and import_leads.log
# Check logs in real-time:
tail -f import_leads.log
```

### Docker/Remote Execution

```bash
# In the project container:
docker compose exec api python3 import_leads.py
```

## Output

The script provides detailed logging:

```
2026-11-29 14:30:00,123 - INFO - Starting bulk import of 3 leads
2026-11-29 14:30:00,124 - INFO - Strategy ID: 5b304b4f-87ff-47c8-a3e9-1cca20568fbd
2026-11-29 14:30:00,125 - INFO - API Base URL: https://api.calendarharvest.com
2026-11-29 14:30:01,500 - INFO - Uploading leads to strategy 5b304b4f-87ff-47c8-a3e9-1cca20568fbd...
2026-11-29 14:30:02,000 - INFO - Upload successful. Import ID: abc-def-123
2026-11-29 14:30:02,001 - INFO - Upload result:
2026-11-29 14:30:02,002 - INFO -   Import ID: abc-def-123
2026-11-29 14:30:02,003 - INFO -   Status: validating
2026-11-29 14:30:02,004 - INFO -   Total rows: 3
2026-11-29 14:30:02,005 - INFO -   Valid rows: 3
2026-11-29 14:30:02,006 - INFO -   Failed rows: 0
2026-11-29 14:30:03,000 - INFO - Waiting for import validation to complete...
2026-11-29 14:30:08,000 - INFO - Preview result:
2026-11-29 14:30:08,001 - INFO -   Status: ready_for_preview
2026-11-29 14:30:08,002 - INFO -   Leads ready to import: 3
2026-11-29 14:30:09,000 - INFO - Confirming import...
2026-11-29 14:30:10,000 - INFO - Import confirmation result:
2026-11-29 14:30:10,001 - INFO -   Status: completed
2026-11-29 14:30:10,002 - INFO -   Imported: 3 leads
2026-11-29 14:30:10,003 - INFO - Successfully imported 3 leads to strategy 5b304b4f-87ff-47c8-a3e9-1cca20568fbd
```

## API Flow

The script follows this process:

1. **Upload** (`POST /bulk-import/upload`)
   - Sends CSV file and strategy ID
   - Returns import job ID and initial status
   - Validates CSV format and content

2. **Poll for Validation** (`GET /bulk-import/{import_id}/preview`)
   - Waits for validation to complete (max 5 minutes)
   - Checks status every 5 seconds
   - Returns preview with leads ready to import

3. **Confirm Import** (`POST /bulk-import/{import_id}/confirm`)
   - Confirms the import and starts processing
   - Returns confirmation status
   - Leads are now associated with the strategy

## Error Handling

The script includes robust error handling:

- **Validation Errors**: Logs if any leads fail CSV validation
- **API Errors**: Catches HTTP errors (401, 403, 404, 500, etc.)
- **Network Errors**: Retries failed requests up to 3 times
- **Timeout**: Fails gracefully if import takes too long
- **Missing Environment**: Clear error messages for missing configuration

## CSV Format

The CSV format expected by Vectorae:

```csv
full_name,title,company,phone,email,location
James Lemaster,President,Done Right Plumbing,(804) 814-2509,donerightplumbingllc@gmail.com,Aylett VA
...
```

Fields:
- `full_name` (required): Contact's full name
- `title` (required): Job title
- `company` (required): Company name
- `phone` (required): Phone number
- `email` (optional): Email address
- `location` (required): City/State or location

## Customization

To import different leads, modify the `leads` list in the `main()` function:

```python
leads = [
    Lead(
        full_name="Your Name",
        title="Your Title",
        company="Your Company",
        phone="123-456-7890",
        email="email@example.com",
        location="City, State",
    ),
    # ... more leads
]
```

## Troubleshooting

### "VECTORAE_API_KEY environment variable is required"

**Solution**: Set your API key:
```bash
export VECTORAE_API_KEY="your_api_key_here"
```

### "VECTORAE_STRATEGY_ID environment variable is required"

**Solution**: Set the strategy ID:
```bash
export VECTORAE_STRATEGY_ID="5b304b4f-87ff-47c8-a3e9-1cca20568fbd"
```

### "API Error 401: Unauthorized"

**Solution**: Verify your API key is correct and still valid. API keys may expire if not used.

### "API Error 404: Strategy not found"

**Solution**: Verify the strategy ID is correct and belongs to your account.

### "Import did not complete within 300 seconds"

**Solution**: The import validation is taking longer than expected. Check:
1. Network connectivity
2. API health status
3. Strategy state (must be in a valid state to accept imports)

You can retry by running the script again.

### Script hangs during polling

**Solution**: The import validation is in progress. The script will wait up to 5 minutes by default. 

To increase timeout:
```python
# In the main() function, change:
preview = wait_for_import(client, import_id, max_wait_seconds=600)  # 10 minutes
```

## Logs

Logs are written to two places:

1. **Console**: Real-time output
2. **File**: `import_leads.log` in the current directory

Check the log file:
```bash
cat import_leads.log
```

## Exit Codes

- `0`: Import successful
- `1`: Import failed (see logs for details)

## Security Considerations

- **API Key**: Store your API key securely. Never commit it to version control.
- **Logging**: The script does not log sensitive data (API keys, passwords).
- **HTTPS**: Always use HTTPS with the production API (`https://api.calendarharvest.com`).

## Development / Local Testing

For local development, use a test strategy and verify the import in the UI:

```bash
# Set a test strategy ID
export VECTORAE_STRATEGY_ID="your-test-strategy-id"

# Run the script
python3 import_leads.py

# Check the UI: Strategies → Your Strategy → Leads
```

## Support

For issues or questions:

1. Check the logs: `cat import_leads.log`
2. Review this README's troubleshooting section
3. Verify API key and strategy ID are correct
4. Check network connectivity to `api.calendarharvest.com`

## Related Documentation

- [API_CONTRACTS.md](API_CONTRACTS.md) - Full API specification
- [.env.example](.env.example) - Configuration reference
- [app/api/bulk_import.py](app/api/bulk_import.py) - Backend implementation
