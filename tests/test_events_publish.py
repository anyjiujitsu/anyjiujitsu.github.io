from __future__ import annotations
import copy
import csv
import io
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from events_intake import inspect_inbox as p
from events_intake import publish_inbox as pub
from test_events_intake import event,gym,record,story_event,story_record

NOW=datetime(2026,12,24,15,0,tzinfo=ZoneInfo("America/New_York"))


def batches(events,n="a"):
    return [record(events,n,mode="approved",received_at="2026-12-24T19:00:00Z")]


def plan(events,existing=(),ledger=None,gyms=None):
    return pub.plan_import(batches(events),gyms or [gym()],list(existing),ledger if ledger is not None else pub.empty_ledger(),NOW)


class TestPublication(unittest.TestCase):
    def test_hosted_competition_does_not_relax_other_event_or_today_rules(self):
        base=event("Comp",category="Comp",event_name="Underground VII",host_name=None,
                   instagram_handle="@flowsubonly",city="Rockland",state="ME",
                   event_date_text="Sat 2027-01-23")
        seminar=event("Seminar",category="Seminar",event_name="Example Seminar",host_name=None,
                      instagram_handle="@flowsubonly",city="Rockland",state="ME",
                      event_date_text="Sat 2027-01-23")
        rows,_,report=plan([base,seminar])
        self.assertEqual([r["FOR"] for r in rows],["Underground VII"])
        self.assertEqual(report["hold_reasons"],{"no_exact_directory_match":1})
        for date_text,reason in (("2026-12-24","same_day_start_unknown"),
                                 ("2026-12-24 9 AM","same_day_start_passed")):
            rows,_,report=plan([dict(base,event_date_text=date_text)])
            self.assertFalse(rows)
            self.assertEqual(report["hold_reasons"],{reason:1})
        rows,_,report=plan([dict(base,event_date_text="2026-12-24 5 PM")])
        self.assertEqual(len(rows),1)

    def test_insert_replay_and_manual_removal(self):
        a=event()
        rows,ledger,r=plan([a])
        self.assertEqual(len(rows),1)
        self.assertEqual(len(ledger["entries"]),1)
        for existing in (rows,[]):
            new,later,report=plan([a],existing,ledger)
            self.assertEqual(new,[])
            self.assertEqual(later,ledger)
            self.assertEqual(report["counts"]["previously_processed"],1)

    def test_existing_duplicate_is_remembered_even_without_append(self):
        a=event()
        existing=plan([a])[0]
        new,ledger,report=plan([a],existing)
        self.assertEqual(new,[])
        self.assertEqual(report["counts"]["duplicate"],1)
        self.assertEqual(len(ledger["entries"]),1)
        self.assertEqual(plan([a],ledger=ledger)[0],[])

    def test_cross_source_same_event_after_manual_removal(self):
        rows,ledger,_=plan([event()])
        new,later,report=plan([event("Other")],ledger=ledger)
        self.assertEqual(new,[])
        self.assertEqual(report["counts"]["previously_processed"],1)
        self.assertEqual(len(later["entries"]),2)

    def test_same_id_edited_after_publication_held(self):
        a=event()
        rows,ledger,_=plan([a])
        new,later,report=plan([dict(a,event_name="Edited Open Mat: 9AM")],ledger=ledger)
        self.assertEqual(new,[])
        self.assertEqual(later,ledger)
        self.assertIn("processed_candidate_changed",report["hold_reasons"])

    def test_regenerated_id_and_edited_title_same_occurrence_held(self):
        a=event()
        rows,ledger,_=plan([a])
        b=dict(a,candidate_id=a["candidate_id"]+"|regenerated",event_name="Edited Open Mat: 9AM")
        new,later,report=plan([b],ledger=ledger)
        self.assertEqual(new,[])
        self.assertEqual(later,ledger)
        self.assertIn("processed_source_occurrence_changed",report["hold_reasons"])

    def test_p_and_reel_url_same_occurrence_held(self):
        a=event()
        _,ledger,_=plan([a])
        url=a["source_url"].replace("/p/","/reel/")
        b=dict(a,candidate_id=url,source_url=url,event_name="Updated name: 9AM")
        self.assertIn("processed_source_occurrence_changed",plan([b],ledger=ledger)[2]["hold_reasons"])

    def test_distinct_dates_same_source_and_title(self):
        a=event()
        b=dict(a,candidate_id=a["candidate_id"]+"|2",event_date_text="Sat 2026-12-26, 9 AM")
        new,ledger,r=plan([a,b])
        self.assertEqual(len(new),2)
        self.assertEqual(len(ledger["entries"]),2)
        self.assertNotEqual(new[0]["DATE"],new[1]["DATE"])

    def test_same_day_after_start_held_before_start_ready(self):
        a=event("Past",event_date_text="Thu 2026-12-24, 9 AM")
        b=event("Future",event_name="Holiday Open Mat: 5PM",event_date_text="Thu 2026-12-24, 5 PM",
                host_name="Other Academy",instagram_handle="@other")
        g=[gym(),gym(name="Other Academy",ig="other")]
        rows,ledger,r=plan([a,b],gyms=g)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["FOR"],b["event_name"])
        self.assertIn("same_day_start_passed",r["hold_reasons"])
        self.assertEqual(len(ledger["entries"]),1)

    def test_today_unknown_start_held(self):
        rows,ledger,r=plan([event(event_name="Seminar",category="Seminar",event_date_text="Thu 2026-12-24")])
        self.assertEqual(rows,[])
        self.assertIn("same_day_start_unknown",r["hold_reasons"])

    def test_past_and_ambiguous_held_no_ledger(self):
        rows,ledger,r=plan([event("Past",event_date_text="Wed 2026-12-23, 9 AM"),
                            event("Amb",host_name="Unrelated")])
        self.assertEqual(rows,[])
        self.assertEqual(ledger,pub.empty_ledger())
        self.assertEqual(r["counts"]["held"],2)

    def test_test_prefix_never_published_even_with_real_batch(self):
        r=[record([event()],mode="test"),*batches([event("Other")],"b")]
        with self.assertRaises(ValueError):
            pub.plan_import(r,[gym()],[],pub.empty_ledger(),NOW)

    def test_unapproved_batch_fails_closed(self):
        with self.assertRaises(ValueError):
            plan([event(approval_status="pending")])

    def test_invalid_ledger_fails_closed(self):
        for l in ({},{"schema":1,"environment":"dev","entries":{}},{"schema":1,"environment":"prod","entries":{"bad":{}}}):
            with self.subTest(l=l),self.assertRaises(ValueError):
                plan([event()],ledger=l)

    def test_preserve_existing_csv_bytes_with_bom_crlf_and_quotes(self):
        row=plan([event()])[0][0]
        old=dict(row,FOR='Original, "manually edited"')
        for newline in ("\n","\r\n"):
            f=io.StringIO(newline="")
            w=csv.DictWriter(f,fieldnames=p.EVENT_FIELDS,lineterminator=newline)
            w.writeheader();w.writerow(old)
            for suffix in ("",newline):
                raw=b"\xef\xbb\xbf"+(f.getvalue().removesuffix(newline)+suffix).encode()
                updated=pub.append_csv(raw,[row])
                self.assertTrue(updated.startswith(raw))
                self.assertEqual(list(csv.DictReader(io.StringIO(updated.decode("utf-8-sig"),newline=""))),[old,row])
                self.assertEqual(pub.append_csv(raw,[]),raw)

    def test_no_events_no_ledger_change(self):
        rows,ledger,r=pub.plan_import([], [gym()], [], pub.empty_ledger(), NOW)
        self.assertEqual(rows,[])
        self.assertEqual(ledger,pub.empty_ledger())
        self.assertEqual(r["rows_to_append"],0)

    def test_unpublishable_primary_duplicate_not_marked(self):
        a=event("One",event_date_text="Thu 2026-12-24, 9 AM")
        b=event("Two",event_date_text="Thu 2026-12-24, 9 AM")
        rows,ledger,r=plan([a,b])
        self.assertEqual(rows,[])
        self.assertEqual(ledger,pub.empty_ledger())
        self.assertEqual(r["counts"]["held"],2)

    def test_story_publication_ledger_replay_cross_source_and_edit(self):
        a=story_event()
        def run(e,existing=(),ledger=None,n="a"):
            return pub.plan_import([story_record([e],n,mode="approved")],[gym()],
                                   list(existing),ledger or pub.empty_ledger(),NOW,retention=True)
        rows,ledger,report=run(a)
        self.assertEqual(len(rows),1)
        cid=p.digest(a["candidate_id"])
        self.assertEqual(ledger["entries"][cid]["source_occurrence_sha256"],cid)
        # Existing ledger prevents resurrection even if the published row is removed.
        self.assertEqual(run(a,ledger=ledger)[0],[])
        self.assertEqual(run(a,existing=rows,ledger=ledger)[2]["counts"]["previously_processed"],1)
        self.assertIn("processed_candidate_changed",
                      run(dict(a,event_name="Edited Open Mat: 9AM"),ledger=ledger,n="b")[2]["hold_reasons"])
        post=event(event_date_text=a["event_date_text"])
        self.assertEqual(plan([post],ledger=ledger)[0],[])
        self.assertEqual(plan([post],ledger=ledger)[2]["counts"]["previously_processed"],1)

    def test_story_same_day_start_guard_is_preserved(self):
        a=story_event(event_date_text="Thu 2026-12-24, 9 AM")
        rows,_,report=pub.plan_import([story_record([a],mode="approved")],[gym()],[],pub.empty_ledger(),NOW)
        self.assertEqual(rows,[])
        self.assertIn("same_day_start_passed",report["hold_reasons"])

if __name__=="__main__":
    unittest.main()
