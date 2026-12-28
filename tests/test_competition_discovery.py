import json
import tempfile
import unittest
from pathlib import Path
from datetime import date
from competition_discovery import smoothcomp as s

DAY = date(2027, 1, 2)
BASE = dict(
    id=1,
    title="Grappling Industries BOSTON",
    startdate="2027-01-02",
    enddate="2027-01-03",
    location_city="Boston, MA",
    location_country="US",
    eventEnded=False,
    categoryGroups=["1", "7", "3"],
    location_lat=42.12371,
    location_long=-70.82487,
)
ORG = s.organizers(s.ROOT / "competition_organizers.csv")


def run(*events, existing=(), seen=None):
    return s.preview([BASE | e for e in events], ORG, existing, seen or {}, DAY)


class Discovery(unittest.TestCase):
    def test_read_public_page(self):
        self.assertEqual(s.calendar("var events = " + json.dumps([BASE]) + "; foo()"), [BASE])

    def test_unavailable(self):
        for body in ("Just a moment", "var events = [];", "var events = [{", "var events = [{}];"):
            with self.assertRaises(ValueError):
                s.calendar(body)

    def test_single_listing_start_date_and_city(self):
        r = run({}, {})
        self.assertEqual(r["counts"], {"candidate": 1})
        self.assertEqual(
            r["items"][0]["fields"],
            dict(
                event_name="Grappling Industries",
                instagram_link="https://www.instagram.com/grapplingindustries/",
                event_date="2027-01-02",
                city="Hanover",
                state="MA",
            ),
        )

    def test_boston_is_not_always_hanover(self):
        r = run(dict(location_lat=42.36, location_long=-71.06))
        self.assertEqual(r["items"][0]["fields"]["city"], "Boston")

    def test_invite_and_changed_details(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "test.csv"
            p.write_text(
                "EVENT,FOR,CITY,STATE,DATE\nComp (Invite),Grappling Industries,Hanover,Massachusetts,1/2/2027\nOpen Mat,Other,Hanover,MA,1/2/2027\n"
            )
            existing = s.catalog(p, ORG)
            self.assertEqual(len(existing), 1)
            self.assertEqual(run({}, existing=existing)["counts"], {"existing": 1})
            for e in [dict(startdate="2027-01-09"), dict(location_city="Cambridge, MA")]:
                self.assertEqual(run(e, existing=existing)["counts"], {"possible": 1})

    def test_distinct_divisions_and_idempotence(self):
        events = [
            dict(id=n, title="Tap Cancer Out " + d)
            for n, d in enumerate(("Gi", "No-Gi", "Kids"), 1)
        ]
        r = run(*events)
        self.assertEqual(r, run(*events))
        self.assertEqual(r["counts"], {"candidate": 3})
        self.assertEqual(
            [i["fields"]["event_name"] for i in r["items"]],
            ["Tap Cancer Out (GI)", "Tap Cancer Out (NO GI)", "Tap Cancer Out (KIDS)"],
        )
        existing = [(DAY, "hanover", "MA", "tap cancer out", ("GI",), "tap cancer out gi")]
        self.assertEqual(run(*events, existing=existing)["counts"], {"existing": 1, "candidate": 2})

    def test_unknown_organizer(self):
        r = run(dict(title="Local Grappling Tournament"))
        self.assertEqual(r["counts"], {"possible": 1})
        self.assertIsNone(r["items"][0]["fields"]["instagram_link"])

    def test_exclusions(self):
        events = [
            dict(location_country="CA"),
            dict(startdate="2027-01-01"),
            dict(eventEnded=True),
            dict(title="Winter Judo Challenge", categoryGroups=[26]),
            dict(title="BJJ Camp"),
            dict(location_city="Albany, NY", location_lat=42.65, location_long=-73.75),
        ]
        self.assertEqual(run(*events)["items"], [])

    def test_state_variants(self):
        for code, state in s.STATES.items():
            for label in [state, code.lower()]:
                item = run(dict(location_city="Test City, " + label + " 01234"))["items"][0]
                self.assertEqual(item["fields"]["state"], code)
        self.assertEqual(
            run(dict(location_city="Tiverton", location_lat=41.64413, location_long=-71.17826))[
                "items"
            ][0]["fields"]["state"],
            "RI",
        )

    def test_history_and_changes(self):
        seen = {
            "smoothcomp:1": dict(
                NAME="Grappling Industries", DATE="2027-01-02", CITY="Hanover", STATE="MA"
            )
        }
        self.assertEqual(run({}, seen=seen)["counts"], {"seen": 1})
        self.assertEqual(run(dict(startdate="2027-07-01"), seen=seen)["counts"], {"possible": 1})

    def test_ambiguous_source(self):
        self.assertEqual(run({}, dict(id=2))["counts"], {"possible": 2})
        with self.assertRaises(ValueError):
            run({}, dict(title="Conflicting name"))
