# Quick Start: Import 3 Leads into Vectorae

## 30-Second Setup

### 1. Get Your API Key

Log in to Vectorae → Account Settings → API Keys → Create new key

### 2. Set Environment Variables

```bash
export VECTORAE_API_KEY="paste_your_api_key_here"
export VECTORAE_STRATEGY_ID="5b304b4f-87ff-47c8-a3e9-1cca20568fbd"
```

### 3. Run the Import

```bash
# Option A: Use the shell wrapper (easiest)
./import_leads.sh

# Option B: Run Python directly
python3 import_leads.py
```

That's it! The script will:
- Create a CSV with the 3 leads
- Upload to Vectorae
- Wait for validation
- Confirm the import
- Show you the results

## What Gets Imported

✓ **James Lemaster** - President @ Done Right Plumbing (Aylett, VA)  
✓ **Steve Akian** - Founder @ Akian Plumbing (Watertown, MA)  
✓ **Matt Kidd** - CEO @ Endless Energy (Marlborough, MA)

All leads go into the **LeadValets** strategy.

## Verify It Worked

Check the Vectorae UI:

1. Log in to your account
2. Go to: Strategies → LeadValets
3. Click: Leads tab
4. You should see 3 new leads with status "sourced"

## Troubleshooting

### "API Key is required"
```bash
# Make sure the API key is exported:
export VECTORAE_API_KEY="your_key_here"
# Then verify it's set:
echo $VECTORAE_API_KEY
```

### "Strategy not found"
```bash
# Verify the strategy ID is correct:
export VECTORAE_STRATEGY_ID="5b304b4f-87ff-47c8-a3e9-1cca20568fbd"
```

### Script won't run
```bash
# Check Python version (needs 3.11+):
python3 --version

# Check requests is installed:
python3 -c "import requests; print('OK')"

# If missing, install:
pip install requests
```

## Need More Details?

See **IMPORT_LEADS_README.md** for:
- Detailed configuration
- Customizing the leads
- Error handling
- API flow explanation
- Security considerations

## Support

For issues:
1. Check the log file: `cat import_leads.log`
2. Review the README: `cat IMPORT_LEADS_README.md`
3. Verify API key and strategy ID are correct

---

**That's all!** Your 3 leads are now ready to be enriched and scored by Vectorae.
