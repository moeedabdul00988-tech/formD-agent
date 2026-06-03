"""
╔══════════════════════════════════════════════════════════════════╗
║           FORM D DAILY AUTOMATION AGENT v4.0                    ║
║           Built for ClayVengers GTM Engineering                 ║
╠══════════════════════════════════════════════════════════════════╣
║  4 columns only:                                                 ║
║  Company Name | Signer Name | Date Filed | Offering Amount      ║
║                                                                  ║
║  Rules:                                                          ║
║  - One row per company                                           ║
║  - Signer = person who legally signed the Form D                ║
║  - New raises only (Form D, not D/A amendments)                 ║
║  - Amount sold > 0 (actively raising)                           ║
║  - Excludes VCs, funds, holding companies                       ║
╚══════════════════════════════════════════════════════════════════╝

SETUP:
  pip install requests gspread google-auth schedule
  → Fill CONFIG below
  → python3 formd_agent.py

BACKFILL:
  python3 formd_agent.py 2026-05-27
"""

import requests
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime, timedelta
import time
import re
import sys
import logging
import schedule


# ── LOGGING ──────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("formd_agent.log")
    ]
)
log = logging.getLogger(__name__)


# ── CONFIG ───────────────────────────────────────────────────────
CONFIG = {
    "GOOGLE_SHEET_NAME":    "Form D Leads",
    "SERVICE_ACCOUNT_FILE": "service_account.json",
    "EDGAR_USER_AGENT":     "FormD-Agent moeed.abdul00988@gmail.com",
    "EDGAR_BATCH_SIZE":     100,
    "EDGAR_DELAY_SECONDS":  0.15,
    "RUN_TIME":             "07:00",
    "MAX_RETRIES":          3,
    "RETRY_DELAY":          5,
}


# ── SHEET COLUMNS (4 only) ────────────────────────────────────────
SHEET_COLUMNS = [
    "Company Name",
    "Signer Name",
    "Date Filed",
    "Offering Amount (USD)",
]


# ══════════════════════════════════════════════════════════════════
# EXCLUSION FILTER
# Exclude VCs, funds, holding companies
# ══════════════════════════════════════════════════════════════════

EXCLUDED_SIC_CODES = {
    "6019","6020","6021","6022","6159","6199",
    "6211","6221","6231","6241","6282",
    "6311","6321","6331","6351","6361",
    "6500","6510","6512","6513","6514",
    "6552","6553","6700","6710","6711","6712","6713",
    "6719","6720","6722","6723","6724",
    "6725","6726","6730","6732","6733",
    "6770","6792","6794","6795","6798","6799",
}

EXCLUDED_NAME_KEYWORDS = [
    "venture capital","venture fund","vc fund",
    "private equity","pe fund","hedge fund",
    "holdings llc","holdings inc","holdings corp","holdings lp",
    "holding company","holdco",
    "investment fund","investment trust","investment partners",
    "asset management","asset mgmt",
    "capital partners","capital management","capital fund",
    "equity partners","equity fund",
    " fund lp"," fund llc"," fund ltd",
    " fund i "," fund ii "," fund iii"," fund iv",
    " fund v "," fund vi"," fund vii"," fund viii",
    " fund ix"," fund x ",
    "opportunities fund","opportunity fund",
    "macro fund","quant fund","multi-strategy fund",
    "a series of"," series of ",", series",
    "real estate fund","realty fund",
    "special purpose vehicle"," spv ",
    "blank check","family office",
    "topco","opportunity zone",
    " fund ",
]

EXCLUDED_NAME_ENDINGS = [
    ", lp", ", l.p.", " lp", " l.p.",
    ", ltd.", " ltd.", ", ltd",
]

EXCLUDED_EXEMPTIONS = {"Section 3(c)(1)", "Section 3(c)(7)"}


def is_excluded(company_name, sic_code, exemption, is_pooled_fund):
    if is_pooled_fund:
        return True, "Pooled fund flag"
    if sic_code and str(sic_code) in EXCLUDED_SIC_CODES:
        return True, f"SIC {sic_code}"
    if exemption in EXCLUDED_EXEMPTIONS:
        return True, f"Fund exemption"
    if company_name:
        n = company_name.lower().strip()
        for kw in EXCLUDED_NAME_KEYWORDS:
            if kw in n:
                return True, f"Name: '{kw}'"
        for ending in EXCLUDED_NAME_ENDINGS:
            if n.endswith(ending):
                return True, f"Ends with: '{ending.strip()}'"
    return False, ""


# ══════════════════════════════════════════════════════════════════
# GOOGLE SHEETS
# ══════════════════════════════════════════════════════════════════

def connect_sheet():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(
        CONFIG["SERVICE_ACCOUNT_FILE"], scopes=scopes
    )
    client = gspread.authorize(creds)
    sheet = client.open(CONFIG["GOOGLE_SHEET_NAME"]).sheet1
    log.info(f"✓ Connected to Google Sheet: '{CONFIG['GOOGLE_SHEET_NAME']}'")
    return sheet


def ensure_headers(sheet):
    try:
        existing = sheet.row_values(1)
        if existing != SHEET_COLUMNS:
            sheet.clear()
            sheet.insert_row(SHEET_COLUMNS, index=1)
            log.info("✓ Headers written to sheet")
    except Exception:
        sheet.insert_row(SHEET_COLUMNS, index=1)
        log.info("✓ Headers written to sheet")


def get_existing_accessions(sheet):
    """
    We track processed companies via a hidden notes column
    to prevent duplicates. We use company name + date as key.
    """
    try:
        # Get all company names already in sheet
        names = sheet.col_values(1)
        return set(names[1:])
    except Exception as e:
        log.warning(f"Could not read existing companies: {e}")
        return set()


def push_to_sheet(sheet, rows):
    if not rows:
        log.info("[SHEET] No new rows to push")
        return 0
    log.info(f"[SHEET] Pushing {len(rows)} rows...")
    pushed = 0
    for i in range(0, len(rows), 100):
        batch = rows[i:i + 100]
        sheet.append_rows(batch, value_input_option="USER_ENTERED")
        pushed += len(batch)
        log.info(f"  Pushed {pushed}/{len(rows)} rows...")
        time.sleep(1)
    log.info(f"  ✓ {pushed} rows added to sheet")
    return pushed


# ══════════════════════════════════════════════════════════════════
# EDGAR API
# ══════════════════════════════════════════════════════════════════

def edgar_get(url, params=None):
    headers = {
        "User-Agent":      CONFIG["EDGAR_USER_AGENT"],
        "Accept":          "application/json",
        "Accept-Encoding": "gzip, deflate",
    }
    for attempt in range(1, CONFIG["MAX_RETRIES"] + 1):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=20)
            if r.status_code == 200:
                return r
            elif r.status_code == 429:
                wait = attempt * 10
                log.warning(f"  Rate limited. Waiting {wait}s...")
                time.sleep(wait)
            elif r.status_code == 403:
                log.error("  EDGAR 403 — check EDGAR_USER_AGENT email")
                return None
            elif r.status_code == 404:
                return None
            else:
                log.warning(f"  EDGAR {r.status_code} attempt {attempt}")
                time.sleep(CONFIG["RETRY_DELAY"])
        except requests.exceptions.Timeout:
            log.warning(f"  Timeout attempt {attempt}")
            time.sleep(CONFIG["RETRY_DELAY"])
        except requests.exceptions.ConnectionError as e:
            log.warning(f"  Connection error attempt {attempt}: {e}")
            time.sleep(CONFIG["RETRY_DELAY"])
    return None


def fetch_edgar_filings(date_str):
    """
    Fetch all NEW Form D filings (not amendments D/A) for a given date.
    """
    log.info(f"[EDGAR] Fetching new Form D filings for {date_str}...")
    all_hits = []
    offset = 0
    total = None

    while True:
        params = {
            "q":         '""',
            "forms":     "D",        # D only — excludes D/A amendments
            "dateRange": "custom",
            "startdt":   date_str,
            "enddt":     date_str,
            "from":      offset,
            "size":      CONFIG["EDGAR_BATCH_SIZE"],
        }
        r = edgar_get("https://efts.sec.gov/LATEST/search-index", params=params)
        if not r:
            break
        try:
            data = r.json()
        except Exception as e:
            log.error(f"Failed to parse EDGAR response: {e}")
            break

        hits = data.get("hits", {}).get("hits", [])
        if total is None:
            total = data.get("hits", {}).get("total", {}).get("value", 0)
            log.info(f"  Total new Form D filings for {date_str}: {total}")

        all_hits.extend(hits)
        if len(all_hits) >= total or len(hits) == 0:
            break
        offset += CONFIG["EDGAR_BATCH_SIZE"]
        time.sleep(CONFIG["EDGAR_DELAY_SECONDS"])

    log.info(f"  ✓ Fetched {len(all_hits)} filings")
    return all_hits


def fetch_formd_xml(accession_number, cik):
    """
    Fetch Form D XML and extract:
    - Signer name (legally signed the document)
    - Offering amount sold (to confirm active raise)
    - Total offering amount
    - Is pooled fund flag
    - Exemption type
    """
    acc_nodash = accession_number.replace("-", "")
    cik_int = int(cik)
    url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/primary_doc.xml"
    r = edgar_get(url)

    if not r:
        return None

    xml = r.text

    # ── Pooled fund flag ──
    pooled_match = re.search(
        r'<isPooledInvestmentFund>(.*?)</isPooledInvestmentFund>',
        xml, re.IGNORECASE
    )
    is_pooled_fund = bool(
        pooled_match and pooled_match.group(1).strip().lower() == "true"
    )

    # ── Signer name (the person who legally signed) ──
    signer_name = ""
    sig_block = re.search(
        r'<signatureBlock>(.*?)</signatureBlock>', xml, re.DOTALL
    )
    if sig_block:
        sig_name = re.search(
            r'<signatureName>(.*?)</signatureName>', sig_block.group(1)
        )
        if sig_name:
            signer_name = re.sub(r'^/s/\s*', '', sig_name.group(1).strip()).strip()

    # ── Total offering amount ──
    total_amt = re.search(
        r'<totalOfferingAmount>(.*?)</totalOfferingAmount>', xml
    )
    offering_amount = ""
    if total_amt:
        raw = total_amt.group(1).strip()
        try:
            val = float(raw)
            offering_amount = f"${val:,.0f}" if val > 0 else "Indefinite"
        except ValueError:
            offering_amount = raw

    # ── Amount already sold (confirms active raise) ──
    sold_amt = re.search(
        r'<totalAmountSold>(.*?)</totalAmountSold>', xml
    )
    amount_sold = 0
    if sold_amt:
        try:
            amount_sold = float(sold_amt.group(1).strip())
        except ValueError:
            amount_sold = 0

    # ── Exemption ──
    exemption = ""
    ex_block = re.search(
        r'<federalExemptionsExclusions>(.*?)</federalExemptionsExclusions>',
        xml, re.DOTALL
    )
    if ex_block:
        ex_item = re.search(r'<item>(.*?)</item>', ex_block.group(1))
        exemption = ex_item.group(1).strip() if ex_item else ""

    return {
        "signer_name":     signer_name,
        "offering_amount": offering_amount,
        "amount_sold":     amount_sold,
        "is_pooled_fund":  is_pooled_fund,
        "exemption":       exemption,
    }


def fetch_company_details(cik):
    cik_padded = str(cik).zfill(10)
    r = edgar_get(f"https://data.sec.gov/submissions/CIK{cik_padded}.json")
    if not r:
        return {"sic": ""}
    try:
        data = r.json()
        return {"sic": data.get("sic", "")}
    except Exception:
        return {"sic": ""}


# ══════════════════════════════════════════════════════════════════
# PROCESS FILINGS
# ══════════════════════════════════════════════════════════════════

def process_edgar_filings(hits, existing_companies):
    rows = []
    stats = {
        "total": len(hits), "duplicates": 0, "excluded": 0,
        "no_cik": 0, "no_raise": 0, "no_signer": 0, "kept": 0
    }

    for i, hit in enumerate(hits, 1):
        source_data   = hit.get("_source", {})
        display_names = source_data.get("display_names", [])
        company_name  = display_names[0].split("(CIK")[0].strip() if display_names else "Unknown"
        file_date     = source_data.get("file_date", "")
        ciks          = source_data.get("ciks", [])
        cik           = ciks[0] if ciks else None
        accession     = source_data.get("adsh", hit.get("_id", "").split(":")[0]).strip()

        log.info(f"  [{i}/{len(hits)}] {company_name}")

        # Skip duplicates
        if company_name in existing_companies:
            stats["duplicates"] += 1
            log.info(f"    → SKIP (duplicate)")
            continue

        if not cik:
            stats["no_cik"] += 1
            log.info(f"    → SKIP (no CIK)")
            continue

        # Fetch XML data
        xml_data = fetch_formd_xml(accession, cik)
        if not xml_data:
            stats["no_cik"] += 1
            log.info(f"    → SKIP (XML fetch failed)")
            continue

        # Fetch SIC code
        company_meta = fetch_company_details(cik)

        # Exclusion filter
        excluded, reason = is_excluded(
            company_name   = company_name,
            sic_code       = company_meta.get("sic", ""),
            exemption      = xml_data.get("exemption", ""),
            is_pooled_fund = xml_data.get("is_pooled_fund", False),
        )
        if excluded:
            stats["excluded"] += 1
            log.info(f"    → EXCLUDED: {reason}")
            continue

        # Must have actually raised money
        if xml_data.get("amount_sold", 0) == 0:
            stats["no_raise"] += 1
            log.info(f"    → SKIP (no funds raised yet)")
            continue

        # Must have a signer
        signer = xml_data.get("signer_name", "").strip()
        if not signer:
            stats["no_signer"] += 1
            log.info(f"    → SKIP (no signer found)")
            continue

        # Build clean 4-column row
        row = [
            company_name,
            signer,
            file_date,
            xml_data.get("offering_amount", ""),
        ]
        rows.append(row)
        stats["kept"] += 1
        log.info(f"    ✓ {signer} | {xml_data.get('offering_amount', '')}")

        time.sleep(CONFIG["EDGAR_DELAY_SECONDS"])

    log.info(
        f"\n  Stats: total={stats['total']} | kept={stats['kept']} | "
        f"excluded={stats['excluded']} | no_raise={stats['no_raise']} | "
        f"duplicates={stats['duplicates']} | no_signer={stats['no_signer']} | "
        f"no_cik={stats['no_cik']}"
    )
    return rows


# ══════════════════════════════════════════════════════════════════
# ASIC AUSTRALIA (PLACEHOLDER)
# ══════════════════════════════════════════════════════════════════

def fetch_asic_filings(date_str):
    log.info(f"[ASIC] Australia — not yet configured for {date_str}")
    return []


# ══════════════════════════════════════════════════════════════════
# MAIN JOB
# ══════════════════════════════════════════════════════════════════

def run_daily_job(target_date=None):
    date_str = target_date or (datetime.today() - timedelta(days=1)).strftime("%Y-%m-%d")
    run_ts   = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    log.info("")
    log.info("=" * 60)
    log.info(f"  FORM D AGENT v4.0 — {run_ts}")
    log.info(f"  Processing: {date_str}")
    log.info(f"  Output: Company | Signer | Date | Amount")
    log.info(f"  Filter: New raises only, no funds/VCs")
    log.info("=" * 60)

    try:
        sheet    = connect_sheet()
        ensure_headers(sheet)
        existing = get_existing_accessions(sheet)
        log.info(f"  Existing companies in sheet: {len(existing)}")
    except Exception as e:
        log.error(f"Sheet connection failed: {e}")
        return

    all_rows = []

    # US: EDGAR
    edgar_hits = fetch_edgar_filings(date_str)
    if edgar_hits:
        edgar_rows = process_edgar_filings(edgar_hits, existing)
        all_rows.extend(edgar_rows)
    else:
        log.info("  EDGAR: no filings found for this date")

    # AU: ASIC
    asic_rows = fetch_asic_filings(date_str)
    all_rows.extend(asic_rows)

    total_pushed = push_to_sheet(sheet, all_rows)

    log.info("")
    log.info("── SUMMARY " + "─" * 49)
    log.info(f"  Date          : {date_str}")
    log.info(f"  Filings found : {len(edgar_hits)}")
    log.info(f"  Rows pushed   : {total_pushed}")
    log.info(f"  Next run      : {CONFIG['RUN_TIME']} tomorrow")
    log.info("=" * 60)
    log.info("")


# ══════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    log.info("╔══════════════════════════════════════╗")
    log.info("║   FORM D DAILY AGENT v4.0 — START    ║")
    log.info("╚══════════════════════════════════════╝")

    if len(sys.argv) > 1:
        target = sys.argv[1]
        log.info(f"Manual run for date: {target}")
        run_daily_job(target_date=target)
    else:
        run_daily_job()
        schedule.every().day.at(CONFIG["RUN_TIME"]).do(run_daily_job)
        log.info(f"✓ Scheduler active — runs daily at {CONFIG['RUN_TIME']}")
        while True:
            schedule.run_pending()
            time.sleep(60)
