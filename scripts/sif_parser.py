"""
sif_parser.py
-------------
Pure parsing and validation utilities for AMFI Specialized Investment Fund (SIF)
daily feeds (SIF_NAVAll.txt) and historical NAV API payloads.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger("sif_parser")

SIF_CODE_REGEX = re.compile(r"^SIF-\d+$", re.IGNORECASE)
ISIN_REGEX = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
CATEGORY_HEADER_REGEX = re.compile(
    r"^(Open Ended Schemes|Close Ended Schemes|Interval Fund Schemes)\s*\((.+)\)\s*$",
    re.IGNORECASE,
)


@dataclass
class SifRecord:
    scheme_code: str
    isin_growth: Optional[str]
    isin_div_reinvestment: Optional[str]
    scheme_name: str
    plan: str
    option: str
    nav: float
    date: str  # YYYY-MM-DD
    fund_house: str
    scheme_type: str
    scheme_category: str


def clean_isin(raw: str) -> Optional[str]:
    """Validate and normalize an ISIN string, returning None for placeholders/blanks."""
    val = (raw or "").strip().upper()
    if not val or val in {"-", "N.A.", "NA", "NONE", "NULL"}:
        return None
    if ISIN_REGEX.match(val):
        return val
    return None


def parse_amfi_date(raw: str) -> Optional[str]:
    """Parse AMFI date strings (e.g., '09-Dec-2026' or '2026-12-09') to YYYY-MM-DD."""
    text = (raw or "").strip()
    if not text:
        return None
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def parse_sif_nav_feed(lines: Iterable[str]) -> Tuple[List[SifRecord], List[str]]:
    """
    Parse AMFI SIF_NAVAll.txt lines into structured SifRecord objects.

    Expected 8-column data row format:
      Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date
    """
    records: List[SifRecord] = []
    warnings: List[str] = []
    seen_codes: set[str] = set()

    current_scheme_type = ""
    current_category = ""
    current_fund_house = ""

    for idx, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line:
            continue

        if line.startswith("Scheme Code;"):
            continue

        if ";" not in line:
            cat_match = CATEGORY_HEADER_REGEX.match(line)
            if cat_match:
                current_scheme_type = cat_match.group(1).strip()
                current_category = cat_match.group(2).strip()
            else:
                current_fund_house = line
            continue

        parts = [p.strip() for p in line.split(";")]
        if len(parts) != 8:
            warnings.append(f"Line {idx}: Expected 8 fields, got {len(parts)}: {line[:80]}")
            continue

        code_raw, isin1_raw, isin2_raw, scheme_name, plan, option, nav_raw, date_raw = parts
        scheme_code = code_raw.upper()

        if not SIF_CODE_REGEX.match(scheme_code):
            warnings.append(f"Line {idx}: Invalid SIF scheme code '{code_raw}'")
            continue

        if scheme_code in seen_codes:
            warnings.append(f"Line {idx}: Duplicate SIF scheme code '{scheme_code}'")
            continue

        if not scheme_name:
            warnings.append(f"Line {idx}: Missing scheme name for '{scheme_code}'")
            continue

        try:
            nav_val = float(nav_raw)
        except ValueError:
            warnings.append(f"Line {idx}: Non-numeric NAV '{nav_raw}' for '{scheme_code}'")
            continue

        if math.isnan(nav_val) or math.isinf(nav_val) or nav_val <= 0:
            warnings.append(f"Line {idx}: Invalid NAV {nav_val} for '{scheme_code}'")
            continue

        iso_date = parse_amfi_date(date_raw)
        if not iso_date:
            warnings.append(f"Line {idx}: Invalid date '{date_raw}' for '{scheme_code}'")
            continue

        seen_codes.add(scheme_code)
        records.append(
            SifRecord(
                scheme_code=scheme_code,
                isin_growth=clean_isin(isin1_raw),
                isin_div_reinvestment=clean_isin(isin2_raw),
                scheme_name=scheme_name,
                plan=plan,
                option=option,
                nav=round(nav_val, 4),
                date=iso_date,
                fund_house=current_fund_house,
                scheme_type=current_scheme_type,
                scheme_category=current_category,
            )
        )

    return records, warnings


def parse_sif_history_payload(scheme_code: str, payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Parse AMFI /api/sif-nav-history?query_type=historical_period JSON payload
    into a list of {scheme_code, date, nav} rows.
    """
    rows: List[Dict[str, Any]] = []
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return rows

    nav_groups = data.get("nav_groups") or []
    code_norm = scheme_code.strip().upper()

    for group in nav_groups:
        if not isinstance(group, dict):
            continue
        for rec in group.get("historical_records") or []:
            if not isinstance(rec, dict):
                continue
            iso_date = parse_amfi_date(str(rec.get("date") or ""))
            if not iso_date:
                continue
            try:
                nav_val = float(rec.get("nav"))
            except (TypeError, ValueError):
                continue
            if math.isnan(nav_val) or math.isinf(nav_val) or nav_val <= 0:
                continue
            rows.append(
                {
                    "scheme_code": code_norm,
                    "date": iso_date,
                    "nav": round(nav_val, 4),
                }
            )

    return rows
