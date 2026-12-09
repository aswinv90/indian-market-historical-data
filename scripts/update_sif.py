"""
update_sif.py
-------------
Daily incremental updater for Indian Specialized Investment Funds (SIFs).

Fetches the latest daily AMFI SIF_NAVAll.txt feed, automatically backfills full
historical NAVs for any newly launched SIF scheme codes, merges and deduplicates
NAV records, updates metadata bounds, and atomically writes Parquet & CSV outputs.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_all_sif import (
    META_PARQUET,
    NAV_PARQUET,
    SIF_INCEPTION_FLOOR,
    build_meta_dataframe,
    fetch_scheme_history,
    fetch_sif_feed_lines,
    main as run_full_backfill,
    save_sif_datasets,
)
from sif_parser import parse_sif_nav_feed

logger = logging.getLogger("update_sif")
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")


def main() -> None:
    logger.info("=== Starting Daily SIF NAV Update ===")

    if not NAV_PARQUET.exists() or not META_PARQUET.exists():
        logger.info("Local SIF dataset not found. Running full historical backfill...")
        run_full_backfill()
        return

    existing_nav = pd.read_parquet(NAV_PARQUET)
    existing_meta = pd.read_parquet(META_PARQUET)
    known_codes = set(existing_meta["scheme_code"].astype(str).str.strip().str.upper())

    lines = fetch_sif_feed_lines()
    records, warnings = parse_sif_nav_feed(lines)
    for w in warnings[:10]:
        logger.warning(w)

    if not records:
        logger.error("No valid SIF records parsed from AMFI feed. Aborting update.")
        sys.exit(1)

    logger.info(f"Parsed {len(records)} active SIF schemes from daily feed.")
    records_by_code = {r.scheme_code: r for r in records}

    incoming_rows: List[Dict[str, Any]] = [
        {"scheme_code": r.scheme_code, "date": r.date, "nav": r.nav}
        for r in records
    ]

    # Automatically backfill full history for any newly launched SIF schemes
    new_codes = sorted(set(records_by_code.keys()) - known_codes)
    if new_codes:
        ist = timezone(timedelta(hours=5, minutes=30))
        today_str = datetime.now(ist).strftime("%Y-%m-%d")
        logger.info(f"Discovered {len(new_codes)} new SIF scheme(s): {new_codes[:10]}. Backfilling history...")
        for code in new_codes:
            hist_rows = fetch_scheme_history(code, SIF_INCEPTION_FLOOR, today_str)
            incoming_rows.extend(hist_rows)

    incoming_df = pd.DataFrame(incoming_rows)
    combined_nav = pd.concat([existing_nav, incoming_df], ignore_index=True)
    combined_nav = (
        combined_nav.drop_duplicates(subset=["scheme_code", "date"], keep="last")
        .sort_values(["scheme_code", "date"])
        .reset_index(drop=True)
    )

    added_rows = len(combined_nav) - len(existing_nav)
    updated_meta = build_meta_dataframe(records_by_code, combined_nav, existing_meta=existing_meta)
    save_sif_datasets(combined_nav, updated_meta)

    logger.info(
        f"SIF update complete: +{added_rows} new NAV row(s), "
        f"{len(updated_meta)} total schemes, {len(combined_nav):,} total NAV rows "
        f"(latest date: {combined_nav['date'].max()})."
    )


if __name__ == "__main__":
    main()
