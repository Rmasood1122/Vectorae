# Import Execution Example

This document shows what you'll see when you run the import script.

## Terminal Output

```bash
$ export VECTORAE_API_KEY="sk-xxxxxxxxxxxxxxxxxxxxxxxx"
$ export VECTORAE_STRATEGY_ID="5b304b4f-87ff-47c8-a3e9-1cca20568fbd"

$ ./import_leads.sh
════════════════════════════════════════════════════════════
Vectorae Bulk Lead Import
════════════════════════════════════════════════════════════

Configuration:
  API Key: sk-xxxxxxxxxxxxxxxx...
  Strategy ID: 5b304b4f-87ff-47c8-a3e9-1cca20568fbd
  API Base URL: https://api.calendarharvest.com

Leads to import: 3
  1. James Lemaster (President @ Done Right Plumbing)
  2. Steve Akian (Founder @ Akian Plumbing)
  3. Matt Kidd (CEO @ Endless Energy)

Starting import in 3 seconds... (Press Ctrl+C to cancel)
════════════════════════════════════════════════════════════

2026-11-29 14:30:00,123 - INFO - Starting bulk import of 3 leads
2026-11-29 14:30:00,124 - INFO - Strategy ID: 5b304b4f-87ff-47c8-a3e9-1cca20568fbd
2026-11-29 14:30:00,125 - INFO - API Base URL: https://api.calendarharvest.com
2026-11-29 14:30:01,500 - INFO - Uploading leads to strategy 5b304b4f-87ff-47c8-a3e9-1cca20568fbd...
2026-11-29 14:30:02,000 - INFO - Upload successful. Import ID: f47e3c8f-92d1-48b9-b6c3-7f2a1e9c3d4f
2026-11-29 14:30:02,001 - INFO - Upload result:
2026-11-29 14:30:02,002 - INFO -   Import ID: f47e3c8f-92d1-48b9-b6c3-7f2a1e9c3d4f
2026-11-29 14:30:02,003 - INFO -   Status: validating
2026-11-29 14:30:02,004 - INFO -   Total rows: 3
2026-11-29 14:30:02,005 - INFO -   Valid rows: 3
2026-11-29 14:30:02,006 - INFO -   Failed rows: 0
2026-11-29 14:30:02,007 - INFO - Waiting for import validation to complete...
2026-11-29 14:30:03,100 - DEBUG - Import status: validating. Waiting... (3s elapsed)
2026-11-29 14:30:08,000 - INFO - Import validation complete. Status: ready_for_preview
2026-11-29 14:30:08,001 - INFO - Preview result:
2026-11-29 14:30:08,002 - INFO -   Status: ready_for_preview
2026-11-29 14:30:08,003 - INFO -   Leads ready to import: 3
2026-11-29 14:30:09,000 - INFO - Confirming import...
2026-11-29 14:30:10,000 - INFO - Import confirmation result:
2026-11-29 14:30:10,001 - INFO -   Status: completed
2026-11-29 14:30:10,002 - INFO -   Imported: 3 leads
2026-11-29 14:30:10,003 - INFO - Successfully imported 3 leads to strategy 5b304b4f-87ff-47c8-a3e9-1cca20568fbd

✓ Import completed successfully!

$
```

## Log File Output (`import_leads.log`)

```
2026-11-29 14:30:00,123 - INFO - Starting bulk import of 3 leads
2026-11-29 14:30:00,124 - INFO - Strategy ID: 5b304b4f-87ff-47c8-a3e9-1cca20568fbd
2026-11-29 14:30:00,125 - INFO - API Base URL: https://api.calendarharvest.com
2026-11-29 14:30:01,500 - INFO - Uploading leads to strategy 5b304b4f-87ff-47c8-a3e9-1cca20568fbd...
2026-11-29 14:30:02,000 - INFO - Upload successful. Import ID: f47e3c8f-92d1-48b9-b6c3-7f2a1e9c3d4f
2026-11-29 14:30:02,001 - INFO - Upload result:
2026-11-29 14:30:02,002 - INFO -   Import ID: f47e3c8f-92d1-48b9-b6c3-7f2a1e9c3d4f
2026-11-29 14:30:02,003 - INFO -   Status: validating
2026-11-29 14:30:02,004 - INFO -   Total rows: 3
2026-11-29 14:30:02,005 - INFO -   Valid rows: 3
2026-11-29 14:30:02,006 - INFO -   Failed rows: 0
2026-11-29 14:30:02,007 - INFO - Waiting for import validation to complete...
2026-11-29 14:30:03,100 - DEBUG - Import status: validating. Waiting... (3s elapsed)
2026-11-29 14:30:08,000 - INFO - Import validation complete. Status: ready_for_preview
2026-11-29 14:30:08,001 - INFO - Preview result:
2026-11-29 14:30:08,002 - INFO -   Status: ready_for_preview
2026-11-29 14:30:08,003 - INFO -   Leads ready to import: 3
2026-11-29 14:30:09,000 - INFO - Confirming import...
2026-11-29 14:30:10,000 - INFO - Import confirmation result:
2026-11-29 14:30:10,001 - INFO -   Status: completed
2026-11-29 14:30:10,002 - INFO -   Imported: 3 leads
2026-11-29 14:30:10,003 - INFO - Successfully imported 3 leads to strategy 5b304b4f-87ff-47c8-a3e9-1cca20568fbd
```

## CSV Generated

The script generates this CSV internally (you won't see it):

```csv
full_name,title,company,phone,email,location
James Lemaster,President,Done Right Plumbing,(804) 814-2509,donerightplumbingllc@gmail.com,Aylett VA
Steve Akian,Founder,Akian Plumbing,(617) 394-1921,,Watertown MA
Matt Kidd,CEO,Endless Energy,508-501-9990,,Marlborough MA
```

## Vectorae UI After Import

After successful import, you'll see the leads in the Vectorae UI:

### LeadValets Strategy → Leads Tab

| Name | Title | Company | Status | Fit | Score |
|------|-------|---------|--------|-----|-------|
| James Lemaster | President | Done Right Plumbing | sourced | — | — |
| Steve Akian | Founder | Akian Plumbing | sourced | — | — |
| Matt Kidd | CEO | Endless Energy | sourced | — | — |

The leads will progress through the pipeline:
1. **sourced** (initial state after import)
2. **enriched** (data enrichment runs)
3. **email_found** (email verification completes)
4. **verified** (scoring completes) ← Ready for outreach
5. And so on...

## Verifying the Import

### Via Vectorae UI

1. Go to: Strategies → LeadValets
2. Click: Leads tab
3. You should see 3 leads with "sourced" status
4. Click each lead to see full details:
   - Full name
   - Title
   - Company
   - Phone
   - Email
   - Location

### Via API

```bash
# List the leads
curl -H "X-API-Key: $VECTORAE_API_KEY" \
  "https://api.calendarharvest.com/strategies/5b304b4f-87ff-47c8-a3e9-1cca20568fbd/leads"

# Get a specific lead (use the ID from the list)
curl -H "X-API-Key: $VECTORAE_API_KEY" \
  "https://api.calendarharvest.com/leads/{lead_id}"
```

## Error Scenarios

### Scenario 1: Invalid API Key

```
2026-11-29 14:30:01,500 - ERROR - API Error 401: {"error": "unauthorized", "message": "Invalid API key"}

✗ Import failed with exit code 1
See import_leads.log for details
```

**Solution**: Verify your API key with `echo $VECTORAE_API_KEY`

### Scenario 2: Strategy Not Found

```
2026-11-29 14:30:01,500 - ERROR - API Error 404: {"detail": "strategy not found"}

✗ Import failed with exit code 1
See import_leads.log for details
```

**Solution**: Verify the strategy ID is correct and belongs to your account.

### Scenario 3: Validation Error

```
2026-11-29 14:30:02,002 - INFO -   Failed rows: 1
2026-11-29 14:30:02,003 - INFO - Validation error: Missing required field: email
```

**Solution**: Check the CSV format. All required fields must be present.

## Success Indicators

✓ Import completed successfully!
- All 3 leads uploaded
- Status changed to "ready_for_preview"
- Confirmation returned successfully
- Leads now visible in UI with "sourced" status

## Timing

Typical execution timeline:
- **0s**: Start
- **1-2s**: Upload CSV to API
- **2-8s**: Validation (usually takes 5-6 seconds)
- **9-10s**: Confirm and finalize import
- **Total**: ~10 seconds for 3 leads

---

That's it! Your leads are now in Vectorae and ready to be enriched and scored.
