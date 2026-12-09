"""
fetch_all_sif.py
----------------
Full historical backfill for Indian Specialized Investment Funds (SIFs)
sourced directly from AMFI's official daily feed and historical NAV API.

Outputs:
  - data/SIF/sif_nav.parquet & data/SIF/sif_nav.csv
  - data/SIF/sif_meta.parquet & data/SIF/sif_meta.csv
"""

from __future__ import annotations

import logging
import os
import ssl
import sys
import time
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sif_parser import SifRecord, parse_sif_history_payload, parse_sif_nav_feed

logger = logging.getLogger("fetch_all_sif")
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

BASE_DIR = Path(__file__).resolve().parent.parent
SIF_DIR = BASE_DIR / "data" / "SIF"
NAV_PARQUET = SIF_DIR / "sif_nav.parquet"
NAV_CSV = SIF_DIR / "sif_nav.csv"
META_PARQUET = SIF_DIR / "sif_meta.parquet"
META_CSV = SIF_DIR / "sif_meta.csv"

AMFI_SIF_URLS = [
    "https://www.amfiindia.com/spages/SIF_NAVAll.txt",
    "https://portal.amfiindia.com/spages/SIF_NAVAll.txt",
]
AMFI_SIF_HISTORY_URL = (
    "https://www.amfiindia.com/api/sif-nav-history"
    "?query_type=historical_period&sd_id={scheme_code}&from_date={from_date}&to_date={to_date}"
)
# SEBI SIF framework took effect April 1, 2025
SIF_INCEPTION_FLOOR = "2025-04-01"

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _try_fetch_text(url: str, timeout: int = 30) -> Optional[str]:
    """Fetch text using multi-tier HTTPS clients with strict TLS verification."""
    # Strategy 1: curl_cffi (Chrome TLS fingerprint impersonation)
    try:
        from curl_cffi import requests as c_requests

        resp = c_requests.get(url, headers=BROWSER_HEADERS, impersonate="chrome120", timeout=timeout)
        if resp.status_code == 200 and "Scheme Code;" in resp.text:
            return resp.text
    except Exception as exc:
        logger.debug(f"curl_cffi failed for {url}: {exc}")

    # Strategy 2: requests
    try:
        import requests

        resp = requests.get(url, headers=BROWSER_HEADERS, timeout=timeout)
        if resp.status_code == 200 and "Scheme Code;" in resp.text:
            return resp.text
    except Exception as exc:
        logger.debug(f"requests failed for {url}: {exc}")

    # Strategy 3: urllib with strict TLS verification
    try:
        ctx = ssl.create_default_context()
        req = urllib.request.Request(url, headers=BROWSER_HEADERS)
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            text = r.read().decode("utf-8", errors="ignore")
            if "Scheme Code;" in text:
                return text
    except Exception as exc:
        logger.debug(f"urllib failed for {url}: {exc}")

    return None


def fetch_sif_feed_lines(max_retries: int = 4, base_delay: float = 4.0) -> List[str]:
    """Fetch AMFI SIF_NAVAll.txt lines with retries and mirror fallback."""
    for attempt in range(1, max_retries + 1):
        logger.info(f"Fetching AMFI SIF feed (Attempt {attempt}/{max_retries})...")
        for url in AMFI_SIF_URLS:
            text = _try_fetch_text(url, timeout=30)
            if text:
                lines = text.splitlines()
                logger.info(f"Successfully fetched SIF feed from {url} ({len(lines)} lines).")
                return lines
        if attempt < max_retries:
            delay = base_delay * (2 ** (attempt - 1))
            logger.info(f"Retrying SIF feed in {delay:.1f}s...")
            time.sleep(delay)

    raise RuntimeError("Failed to fetch AMFI SIF_NAVAll.txt from all mirrors.")


def fetch_scheme_history(
    scheme_code: str,
    from_date: str = SIF_INCEPTION_FLOOR,
    to_date: Optional[str] = None,
    max_retries: int = 5,
    session: Any = None,
) -> List[Dict[str, Any]]:
    """Fetch full historical daily NAVs for a single SIF scheme code from AMFI."""
    if not to_date:
        ist = timezone(timedelta(hours=5, minutes=30))
        to_date = datetime.now(ist).strftime("%Y-%m-%d")

    url = AMFI_SIF_HISTORY_URL.format(
        scheme_code=scheme_code,
        from_date=from_date,
        to_date=to_date,
    )
    json_headers = {
        **BROWSER_HEADERS,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.amfiindia.com/sif/latest-nav",
    }

    for attempt in range(1, max_retries + 1):
        try:
            if session is not None:
                resp = session.get(url, headers=json_headers, impersonate="chrome120", timeout=25)
            else:
                from curl_cffi import requests as c_requests

                resp = c_requests.get(url, headers=json_headers, impersonate="chrome120", timeout=25)

            if resp.status_code == 200:
                return parse_sif_history_payload(scheme_code, resp.json())
            if resp.status_code == 429:
                wait = 4.0 * attempt
                logger.debug(f"429 rate-limited on {scheme_code} (attempt {attempt}), sleeping {wait:.1f}s...")
                time.sleep(wait)
                continue
        except Exception as exc:
            logger.debug(f"History fetch attempt {attempt} failed for {scheme_code}: {exc}")

        if attempt < max_retries:
            time.sleep(2.0 * attempt)

    logger.warning(f"Could not fetch historical series for {scheme_code}; will retain latest snapshot.")
    return []


def build_meta_dataframe(
    records_by_code: Dict[str, SifRecord],
    nav_df: pd.DataFrame,
    existing_meta: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """Build canonical sif_meta DataFrame enriched with date bounds and counts."""
    stats = (
        nav_df.groupby("scheme_code")["date"]
        .agg(first_nav_date="min", last_nav_date="max", record_count="count")
        .to_dict("index")
        if not nav_df.empty
        else {}
    )

    merged: Dict[str, Dict[str, Any]] = {}

    if existing_meta is not None and not existing_meta.empty:
        for row in existing_meta.to_dict("records"):
            code = str(row["scheme_code"]).strip().upper()
            merged[code] = {
                k: (None if pd.isna(v) else v) for k, v in row.items()
            }
            merged[code]["status"] = "inactive"

    for code, rec in records_by_code.items():
        merged[code] = {
            "scheme_code": rec.scheme_code,
            "isin_growth": rec.isin_growth,
            "isin_div_reinvestment": rec.isin_div_reinvestment,
            "scheme_name": rec.scheme_name,
            "plan": rec.plan,
            "option": rec.option,
            "fund_house": rec.fund_house,
            "scheme_type": rec.scheme_type,
            "scheme_category": rec.scheme_category,
            "status": "active",
        }

    meta_rows: List[Dict[str, Any]] = []
    for code in sorted(merged.keys()):
        entry = merged[code]
        st = stats.get(code, {})
        entry["first_nav_date"] = st.get("first_nav_date")
        entry["last_nav_date"] = st.get("last_nav_date")
        entry["record_count"] = int(st.get("record_count", 0))
        meta_rows.append(entry)

    cols = [
        "scheme_code",
        "isin_growth",
        "isin_div_reinvestment",
        "scheme_name",
        "plan",
        "option",
        "fund_house",
        "scheme_type",
        "scheme_category",
        "first_nav_date",
        "last_nav_date",
        "record_count",
        "status",
    ]
    return pd.DataFrame(meta_rows, columns=cols)


def save_sif_datasets(nav_df: pd.DataFrame, meta_df: pd.DataFrame) -> None:
    """Atomically persist SIF NAV and metadata datasets in Parquet and CSV."""
    SIF_DIR.mkdir(parents=True, exist_ok=True)

    nav_df = (
        nav_df[["scheme_code", "date", "nav"]]
        .drop_duplicates(subset=["scheme_code", "date"], keep="last")
        .sort_values(["scheme_code", "date"])
        .reset_index(drop=True)
    )
    nav_df["nav"] = pd.to_numeric(nav_df["nav"], errors="coerce").round(4)

    for df, parquet_path, csv_path in [
        (nav_df, NAV_PARQUET, NAV_CSV),
        (meta_df, META_PARQUET, META_CSV),
    ]:
        tmp_pq = parquet_path.with_suffix(".parquet.tmp")
        tmp_csv = csv_path.with_suffix(".csv.tmp")
        df.to_parquet(tmp_pq, engine="pyarrow", compression="snappy", index=False)
        df.to_csv(tmp_csv, index=False)
        os.replace(tmp_pq, parquet_path)
        os.replace(tmp_csv, csv_path)


def main() -> None:
    logger.info("=== Starting Full SIF Historical Backfill ===")
    lines = fetch_sif_feed_lines()
    records, warnings = parse_sif_nav_feed(lines)
    for w in warnings[:10]:
        logger.warning(w)
    if not records:
        logger.error("No valid SIF records parsed from AMFI feed.")
        sys.exit(1)

    logger.info(f"Parsed {len(records)} active SIF schemes from AMFI daily feed.")
    records_by_code = {r.scheme_code: r for r in records}

    ist = timezone(timedelta(hours=5, minutes=30))
    today_str = datetime.now(ist).strftime("%Y-%m-%d")

    all_nav_rows: List[Dict[str, Any]] = [
        {"scheme_code": r.scheme_code, "date": r.date, "nav": r.nav}
        for r in records
    ]

    logger.info(f"Fetching full historical NAVs ({SIF_INCEPTION_FLOOR} to {today_str}) for {len(records)} SIF schemes...")
    from curl_cffi import requests as c_requests

    session = c_requests.Session()
    try:
        for idx, rec in enumerate(records, start=1):
            hist_rows = fetch_scheme_history(
                rec.scheme_code,
                SIF_INCEPTION_FLOOR,
                today_str,
                session=session,
            )
            all_nav_rows.extend(hist_rows)
            if idx % 25 == 0 or idx == len(records):
                logger.info(f"  Progress: {idx}/{len(records)} schemes fetched ({len(all_nav_rows):,} raw rows)")
            time.sleep(0.45)
    finally:
        session.close()

    nav_df = pd.DataFrame(all_nav_rows)
    nav_df = (
        nav_df.drop_duplicates(subset=["scheme_code", "date"], keep="last")
        .sort_values(["scheme_code", "date"])
        .reset_index(drop=True)
    )

    meta_df = build_meta_dataframe(records_by_code, nav_df)
    save_sif_datasets(nav_df, meta_df)

    logger.info(
        f"Saved SIF dataset: {len(meta_df)} schemes, {len(nav_df):,} NAV rows "
        f"({nav_df['date'].min()} to {nav_df['date'].max()})."
    )


if __name__ == "__main__":
    main()
