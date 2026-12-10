"""Tests for the Scout pipeline. Standard library only, no network calls.

Run with:  python -m unittest discover -s tests -v
"""
import csv
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import scout  # noqa: E402

CFG = json.loads((ROOT / "config.json").read_text())


def place(name="Test Kitchens", phone="020 7946 0999", rating=4.8, reviews=30,
          site=None, status="OPERATIONAL"):
    p = {"id": "x", "displayName": {"text": name}, "rating": rating,
         "userRatingCount": reviews, "businessStatus": status}
    if phone:
        p["nationalPhoneNumber"] = phone
    if site:
        p["websiteUri"] = site
    return p


class TestFilterAndScore(unittest.TestCase):
    def test_drops_rows_without_a_phone(self):
        self.assertIsNone(scout.score(place(phone=None), "fitters", CFG))

    def test_drops_closed_businesses(self):
        self.assertIsNone(scout.score(place(status="CLOSED_PERMANENTLY"), "fitters", CFG))

    def test_drops_chains(self):
        self.assertIsNone(scout.score(place(name="Howdens - Somewhere"), "fitters", CFG))

    def test_drops_very_large_businesses(self):
        self.assertIsNone(scout.score(place(reviews=401), "fitters", CFG))

    def test_no_website_and_no_reviews_scores_highest(self):
        s, signals = scout.score(place(rating=0, reviews=0), "fitters", CFG)
        self.assertEqual(s, 50 + 20 + 15)
        self.assertIn("No Google reviews yet", signals)

    def test_low_rating_adds_points(self):
        good, _ = scout.score(place(rating=4.5, reviews=30, site="https://a.co.uk"), "fitters", CFG)
        bad, _ = scout.score(place(rating=3.2, reviews=30, site="https://a.co.uk"), "fitters", CFG)
        self.assertEqual(bad - good, 15)

    def test_basic_site_counts_as_weak(self):
        s, signals = scout.score(place(site="https://www.facebook.com/x"), "fitters", CFG)
        self.assertTrue(any("Facebook" in x for x in signals))


class TestHelpers(unittest.TestCase):
    def test_area_is_postcode_district(self):
        self.assertEqual(scout.area_of("5 Aldermans Hill, London N13 4YD, UK"), "N13")
        self.assertEqual(scout.area_of("9 Station Rd, Barnet EN5 1PL, UK"), "EN5")

    def test_audit_without_website_needs_no_network(self):
        probs, has = scout.audit_site("", {"reviews": 0, "rating": 0})
        self.assertTrue(probs[0].startswith("No website"))
        self.assertIn("No Google reviews", probs)

    def test_pitch_picks_strongest_problem(self):
        line = scout.pitch_for(["Low Google rating (3.1)", "No tap-to-call link"])
        self.assertIn("under 4 stars", line)


class TestFollowUps(unittest.TestCase):
    """Past outcomes decide who comes back on today's sheet."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = scout.SHEETS_DIR
        scout.SHEETS_DIR = Path(self.tmp.name)
        self.today = datetime.date(2026, 12, 10)
        rows = [
            ("A", "020 1", "callback", "2026-12-09"),        # due: comes back
            ("B", "020 2", "callback", "2027-01-05"),        # future date: stays away
            ("C", "020 3", "not interested", ""),            # never comes back
            ("D", "020 4", "no answer", ""),                 # retry after 2 days
            ("E", "020 5", "", ""),                          # new row, never called: not a follow-up
        ]
        self._write("2026-12-07", rows)

    def tearDown(self):
        scout.SHEETS_DIR = self.old
        self.tmp.cleanup()

    def _write(self, day, rows):
        d = scout.SHEETS_DIR / "Fitters"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / f"{day} Fitters Call Sheet.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=scout.SHEET_COLS)
            w.writeheader()
            for i, (name, phone, outcome, fu) in enumerate(rows, 1):
                w.writerow({"Rank": i, "Business": name, "Phone": phone,
                            "Outcome": outcome, "Follow-up date": fu})

    def test_only_due_rows_come_back(self):
        due = {r["Business"] for r, _ in scout.follow_ups(self.today, "fitters")}
        self.assertEqual(due, {"A", "D"})

    def test_no_answer_stops_after_three_tries(self):
        for day in ("2026-11-30", "2026-12-02"):
            self._write(day, [("D", "020 4", "no answer", "")])
        due = {r["Business"] for r, _ in scout.follow_ups(self.today, "fitters")}
        self.assertNotIn("D", due)


class TestDemoRun(unittest.TestCase):
    """End to end on made-up businesses: extract, filter, dedupe, rank, write."""

    def test_demo_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, SCOUT_OUTPUT_DIR=tmp)
            subprocess.run([sys.executable, str(ROOT / "scout.py"), "--demo"],
                           env=env, check=True, capture_output=True)
            sheet = Path(tmp) / "Fitters" / "DEMO Fitters Call Sheet.csv"
            with open(sheet, encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
        names = [r["Business"] for r in rows]
        self.assertEqual(list(rows[0].keys()), scout.SHEET_COLS)
        for dropped in ("Closed Down Kitchens", "Howdens - Demo Depot",
                        "MegaReno Group", "No Phone Interiors"):
            self.assertNotIn(dropped, names)
        phones = [r["Phone"] for r in rows]
        self.assertEqual(len(phones), len(set(phones)), "same phone number appears twice")
        self.assertEqual([r["Rank"] for r in rows], [str(i) for i in range(1, len(rows) + 1)])


if __name__ == "__main__":
    unittest.main()
