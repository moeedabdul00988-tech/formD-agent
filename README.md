# Form D Daily Automation Agent

Daily automation that fetches new Form D filings from SEC EDGAR, filters out VCs and investment funds, extracts the legal signer, and pushes clean data to a Google Sheet — ready for enrichment and outbound sequencing.

Built for ClayVengers GTM Engineering.

---

## What It Does

```
Every day at 07:00 AM
        ↓
SEC EDGAR API → all new Form D filings from yesterday
        ↓
Filters out VCs, funds, holding companies
        ↓
Only keeps companies that have actually raised money (amount sold > 0)
        ↓
Extracts the legal signer (person who signed the Form D)
        ↓
Pushes 4 clean columns to Google Sheet
        ↓
Ready for Deepline enrichment → emails + LinkedIn → outbound
```

---

## Output

4 columns. One row per company. No clutter.

| Company Name | Signer Name | Date Filed | Offering Amount (USD) |
|---|---|---|---|
| American Terawatt, Inc. | Anton Troynikov | 2026-05-27 | $52,564,341 |
| ORNN AI INC | Kush Bavaria | 2026-05-27 | $33,717,924 |
| Haystack Collective, Inc. | Kieran Stover | 2026-05-27 | $2,500,000 |

---

## Why Form D?

Every US company raising private capital must file a Form D with the SEC within 15 days of their first sale. This means:

- Company just raised money → they have budget right now
- Filing is public and structured → free, no scraping needed
- One legal signer per filing → direct decision maker contact
- Daily new filings → fresh signal every morning

---

## Stack

- Python 3.10+
- SEC EDGAR API (free, no key required)
- gspread (Google Sheets)
- schedule (daily job runner)

---

## Setup

### 1. Install

```bash
git clone https://github.com/moeedabdul00988-tech/formD-agent
cd formD-agent
pip install requests gspread google-auth schedule
```

### 2. Google Service Account

1. Go to [console.cloud.google.com](https://console.cloud.google.com)
2. Create a project → enable Google Sheets API + Google Drive API
3. IAM → Service Accounts → Create → download JSON key
4. Save as `service_account.json` in the project folder
5. Create a Google Sheet named `Form D Leads`
6. Share it with the service account email (found in JSON under `client_email`)

### 3. Configure

Open `formd_agent.py` and update:

```python
CONFIG = {
    "GOOGLE_SHEET_NAME":    "Form D Leads",
    "SERVICE_ACCOUNT_FILE": "service_account.json",
    "EDGAR_USER_AGENT":     "FormD-Agent your@email.com",  # real email required by SEC
    "RUN_TIME":             "07:00",
}
```

### 4. Run

```bash
# Run now + schedule daily
python3 formd_agent.py

# Backfill a specific date
python3 formd_agent.py 2026-05-27

# Run in background
nohup python3 formd_agent.py &
```

---

## Filters Applied

| Filter | What It Removes |
|--------|----------------|
| Pooled investment fund flag | VCs, hedge funds, PE funds that self-identify |
| SIC code exclusion | Holding companies, investment offices, brokers |
| Company name keywords | "Venture Fund", "Capital Partners", "a Series of", etc. |
| Amount sold = 0 | Companies that filed but haven't closed any investors yet |
| Form D only (not D/A) | Amendments to old raises — new raises only |

---

## Full GTM Pipeline

```
Form D Agent (daily)
        ↓
Google Sheet (Company + Signer + Date + Amount)
        ↓
Deepline CLI → waterfall enrichment across 79 providers
→ verified work email + LinkedIn URL
        ↓
Instantly / Smartlead → outbound sequence fires
```

---

## Author

Abdul Moeed — GTM Engineer  
[github.com/moeedabdul00988-tech](https://github.com/moeedabdul00988-tech)
