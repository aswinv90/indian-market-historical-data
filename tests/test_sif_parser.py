import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from sif_parser import clean_isin, parse_amfi_date, parse_sif_history_payload, parse_sif_nav_feed


SAMPLE_SIF_FEED = """\
Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date

Open Ended Schemes(Equity Oriented Investment Strategies - Equity Ex-Top 100 Long-Short Fund)

Altiva SIF

SIF-120;INF754K30094;-;Altiva Equity Ex- Top 100 Long - Short Fund;Direct Plan;Growth;10.9495;09-Dec-2026
SIF-121;INF754K30102;INF754K30110;Altiva Equity Ex- Top 100 Long - Short Fund;Direct Plan;IDCW;10.9497;09-Dec-2026

Open Ended Schemes(Hybrid Investment Strategies - Hybrid Long-Short Fund)

Apex SIF

SIF-200;INF209K30073;-;Apex Hybrid Long-Short Fund;Regular Plan;Growth;11.12345;09-Dec-2026
"""


class TestSifParser(unittest.TestCase):
    def test_parse_valid_feed(self):
        records, warnings = parse_sif_nav_feed(SAMPLE_SIF_FEED.splitlines())
        self.assertEqual(len(warnings), 0)
        self.assertEqual(len(records), 3)

        r0 = records[0]
        self.assertEqual(r0.scheme_code, "SIF-120")
        self.assertEqual(r0.isin_growth, "INF754K30094")
        self.assertIsNone(r0.isin_div_reinvestment)
        self.assertEqual(r0.fund_house, "Altiva SIF")
        self.assertEqual(r0.scheme_type, "Open Ended Schemes")
        self.assertEqual(
            r0.scheme_category,
            "Equity Oriented Investment Strategies - Equity Ex-Top 100 Long-Short Fund",
        )
        self.assertEqual(r0.plan, "Direct Plan")
        self.assertEqual(r0.option, "Growth")
        self.assertEqual(r0.nav, 10.9495)
        self.assertEqual(r0.date, "2026-12-09")

        r1 = records[1]
        self.assertEqual(r1.isin_div_reinvestment, "INF754K30110")

        r2 = records[2]
        self.assertEqual(r2.fund_house, "Apex SIF")
        self.assertEqual(r2.scheme_category, "Hybrid Investment Strategies - Hybrid Long-Short Fund")
        self.assertEqual(r2.nav, 11.1235)  # rounded to 4 decimals

    def test_rejects_malformed_and_invalid_rows(self):
        bad_lines = [
            "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date",
            "BAD-1;INF754K30094;-;Invalid Code;Direct;Growth;10.5;09-Dec-2026",
            "SIF-10;INF754K30094;-;Missing Fields;Direct;10.5;09-Dec-2026",
            "SIF-11;INF754K30094;-;Negative NAV;Direct;Growth;-5.0;09-Dec-2026",
            "SIF-12;INF754K30094;-;Zero NAV;Direct;Growth;0;09-Dec-2026",
            "SIF-13;INF754K30094;-;Non Numeric NAV;Direct;Growth;N.A.;09-Dec-2026",
            "SIF-14;INF754K30094;-;Bad Date;Direct;Growth;10.5;99-Xyz-2026",
            "SIF-15;INF754K30094;-;;Direct;Growth;10.5;09-Dec-2026",
            "SIF-16;INF754K30094;-;Valid Fund;Direct;Growth;10.5;09-Dec-2026",
            "SIF-16;INF754K30094;-;Duplicate Code;Direct;Growth;10.6;09-Dec-2026",
        ]
        records, warnings = parse_sif_nav_feed(bad_lines)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].scheme_code, "SIF-16")
        self.assertEqual(len(warnings), 8)

    def test_clean_isin_and_dates(self):
        self.assertEqual(clean_isin("inf754k30094"), "INF754K30094")
        self.assertIsNone(clean_isin("-"))
        self.assertIsNone(clean_isin("N.A."))
        self.assertIsNone(clean_isin("INVALID"))
        self.assertEqual(parse_amfi_date("09-Dec-2026"), "2026-12-09")
        self.assertEqual(parse_amfi_date("2026-06-10"), "2026-06-10")
        self.assertIsNone(parse_amfi_date("not-a-date"))

    def test_parse_sif_history_payload(self):
        payload = {
            "data": {
                "mf_name": "Altiva SIF",
                "nav_groups": [
                    {
                        "nav_name": "Altiva Fund - Direct - Growth",
                        "historical_records": [
                            {"date": "2026-06-10", "nav": 9.9692},
                            {"date": "2026-06-11", "nav": "10.01234"},
                            {"date": "2026-06-12", "nav": None},
                            {"date": "bad-date", "nav": 10.5},
                            {"date": "2026-06-13", "nav": -1.0},
                        ],
                    }
                ],
            }
        }
        rows = parse_sif_history_payload("sif-120", payload)
        self.assertEqual(
            rows,
            [
                {"scheme_code": "SIF-120", "date": "2026-06-10", "nav": 9.9692},
                {"scheme_code": "SIF-120", "date": "2026-06-11", "nav": 10.0123},
            ],
        )


if __name__ == "__main__":
    unittest.main()
