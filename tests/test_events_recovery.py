import copy
import json
import unittest
from unittest.mock import patch
from datetime import datetime
from zoneinfo import ZoneInfo

from events_intake import inspect_inbox as reader, publish_inbox as pub, retire_inbox as retire
from events_intake import publication_status as status
from events_intake.held_recovery import archived_parent
from test_events_intake import event, gym, record, story_event, story_record
from test_events_retention import MemoryR2

NOW=datetime(2026,12,26,15,0,tzinfo=ZoneInfo("America/New_York"))
BASE=event(event_date_text="Fri 2027-01-01, 9AM",approved_at="2026-12-24T19:00:00Z",host_name="Old Name")
GOOD=dict(BASE,host_name="Example Academy",approved_at="2026-12-26T19:00:00Z")


def delivery(e,n="a",parent=None,received="2026-12-24T20:00:00Z"):
    key,r=record([copy.deepcopy(e)],n,mode="approved",received_at=received)
    if parent is not None:
        r["payload"]["recovery_of"]=parent*64
    return key,r


def correction(e=GOOD,n="b",parent="a"):
    return delivery(e,n,parent,"2026-12-26T19:01:00Z")


class ArchiveR2(MemoryR2):
    def get_paginator(self, operation):
        assert operation=="list_objects_v2"
        return self
    def paginate(self, *, Bucket, Prefix):
        assert Bucket==reader.BUCKET and Prefix.startswith("held/v2/")
        yield {"Contents":[{"Key":key,"Size":len(data)} for key,data in self.data.items() if key.startswith(Prefix)]}


def plan(records,ledger=None,client=None,existing=(),retention=True,gyms=None):
    return pub.plan_import(records,gyms if gyms is not None else [gym()],list(existing),
        ledger or pub.empty_ledger(),NOW,retention=retention,
        recovery_lookup=(lambda parent,cid: archived_parent(client,parent,cid)) if client is not None else None)


def archive(rec,rows,ledger,report,client,receipt=True):
    key,r=rec
    manifest=retire.archive_plan([rec],report["decisions"],ledger)
    retire.validate_manifest(manifest,ledger)
    client.data[key]=json.dumps(r).encode()
    def write(k,record):
        report2=dict(report,mode="publish",csv_staged=bool(report["rows_to_append"]),ledger_staged=True,git_push_performed=True)
        status.store_receipt(client,status.build_receipt(k,record,report2,ledger,rows,[gym()]))
    retire.archive_one(client,manifest["objects"][0],write_status=write if receipt else None)


class TestRecovery(unittest.TestCase):
    def setUp(self):
        self.old=delivery(BASE)
        self.client=ArchiveR2([])
        rows,self.ledger,report=plan([self.old])
        self.assertFalse(rows)
        archive(self.old,rows,self.ledger,report,self.client)
        self.cid=reader.digest(BASE["candidate_id"])

    def test_corrected_held_publishes_once_and_keeps_history(self):
        new=correction()
        rows,ledger,report=plan([new],self.ledger,self.client)
        self.assertEqual(len(rows),1)
        self.assertEqual(report["recovery_revalidations"],1)
        self.assertIn(self.cid,ledger["holds"])
        old_status=self.client.data[status.receipt_key("a"*64)]
        archive(new,rows,ledger,report,self.client)
        self.assertEqual(self.client.data[status.receipt_key("a"*64)],old_status)
        self.assertEqual(json.loads(old_status)["candidates"][self.cid]["state"],"held")
        self.assertEqual(json.loads(self.client.data[status.receipt_key("b"*64)])["candidates"][self.cid]["state"],"committed")
        for rec in (new,self.old,correction(dict(GOOD,event_name="Changed: 9AM"),"c")):
            self.assertFalse(plan([rec],ledger,self.client)[0])

    def test_recover_legacy_access_hold_without_changing_access(self):
        # Reproduce a genuine pre-policy hold and its immutable receipt.
        old_event=dict(BASE,host_name=GOOD["host_name"],open_to_all="No",
                       category="Women's Only",event_name="Women's Open Mat: 9AM")
        old=delivery(old_event)
        client=ArchiveR2([])
        current_normalize=reader.normalize
        def legacy_normalize(e,gyms,today):
            row,method,reasons=current_normalize(e,gyms,today)
            if reader.key(e.get("open_to_all"))=="no":
                reasons.append("restricted_access")
            return row,method,reasons
        with patch.object(reader,"normalize",legacy_normalize):
            rows,ledger,report=plan([old])
            self.assertFalse(rows)
            self.assertEqual(report["hold_reasons"],{"restricted_access":1})
            archive(old,rows,ledger,report,client)
        prior_receipt=client.data[status.receipt_key("a"*64)]
        new_event=dict(old_event,approved_at=GOOD["approved_at"])
        unmarked=delivery(new_event,"b",received="2026-12-26T19:01:00Z")
        self.assertIn("previously_held_requires_resolution",
                      plan([unmarked],ledger,client)[2]["hold_reasons"])
        new=correction(new_event)
        rows,ledger,report=plan([new],ledger,client)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["FOR"],old_event["event_name"])
        self.assertEqual(report["recovery_revalidations"],1)
        self.assertEqual(new[1]["payload"]["events"][0]["open_to_all"],"No")
        archive(new,rows,ledger,report,client)
        self.assertEqual(client.data[status.receipt_key("a"*64)],prior_receipt)
        self.assertEqual(json.loads(prior_receipt)["candidates"][self.cid]["reasons"],["restricted_access"])
        self.assertEqual(json.loads(client.data[status.receipt_key("b"*64)])["candidates"][self.cid]["state"],"committed")
        self.assertFalse(plan([new],ledger,client,existing=rows)[0])

    def test_legacy_competition_directory_hold_requires_explicit_recovery(self):
        for name,category,host,ig,city,region,day in (
            ("Newbreed Grappling","Comp","Newbreed BJJ","@newbreedbjj","Newtown","CT","Sun 2027-02-21"),
            ("Underground VII","Comp (Invite)",None,"@flowsubonly","Rockland","ME","Sat 2027-01-23"),
        ):
            with self.subTest(name=name):
                e=dict(BASE,event_name=name,category=category,host_name=host,instagram_handle=ig,
                       city=city,state=region,event_date_text=day)
                cid=reader.digest(e["candidate_id"])
                old=delivery(e)
                client=ArchiveR2([])
                # Simulate the legacy directory-only hold on an approved
                # Instagram competition. Preserve the archived receipt.
                with patch.object(reader,"normalize",return_value=(None,None,["no_exact_directory_match"])):
                    rows,ledger,report=plan([old])
                    self.assertFalse(rows)
                    archive(old,rows,ledger,report,client)
                old_receipt=client.data[status.receipt_key("a"*64)]
                new_event=dict(e,approved_at=GOOD["approved_at"])
                unmarked=delivery(new_event,"b",received="2026-12-26T19:01:00Z")
                self.assertIn("previously_held_requires_resolution",
                              plan([unmarked],ledger,client)[2]["hold_reasons"])
                new=correction(new_event)
                rows,ledger,report=plan([new],ledger,client)
                self.assertEqual(len(rows),1)
                self.assertEqual(report["recovery_revalidations"],1)
                self.assertEqual((rows[0]["FOR"],rows[0]["WHERE"],rows[0]["CITY"]), (name,"",city))
                archive(new,rows,ledger,report,client)
                self.assertEqual(client.data[status.receipt_key("a"*64)],old_receipt)
                self.assertEqual(json.loads(client.data[status.receipt_key("b"*64)])["candidates"][cid]["state"],"committed")
                self.assertFalse(plan([new],ledger,client,existing=rows)[0])
                self.assertIn(cid,ledger["holds"])
    
    def test_legacy_archive_without_receipt(self):
        del self.client.data[status.receipt_key("a"*64)]
        self.assertEqual(len(plan([correction()],self.ledger,self.client)[0]),1)

    def test_unmarked_replay_after_directory_fix(self):
        new=delivery(GOOD,"b",received="2026-12-26T19:01:00Z")
        self.assertIn("previously_held_requires_resolution",plan([new],self.ledger,self.client)[2]["hold_reasons"])

    def test_missing_wrong_and_nonheld_parent(self):
        for rec in (correction(parent="f"),correction(dict(GOOD,candidate_id=GOOD["candidate_id"]+"|new"))):
            self.assertIn("recovery_requires_archived_hold",plan([rec],self.ledger,self.client)[2]["hold_reasons"])
        key=status.receipt_key("a"*64)
        old=json.loads(self.client.data[key])
        old["candidates"][self.cid]["state"]="committed"
        self.client.data[key]=json.dumps(old).encode()
        self.assertFalse(plan([correction()],self.ledger,self.client)[0])

    def test_old_approval_and_future_approval_rejected(self):
        for ts in ("2026-12-24T19:00:00Z","2026-12-26T20:00:00Z"):
            self.assertIn("recovery_requires_new_approval",plan([correction(dict(GOOD,approved_at=ts))],self.ledger,self.client)[2]["hold_reasons"])

    def test_still_invalid_cannot_be_replayed_after_directory_fix(self):
        bad=correction(dict(GOOD,host_name="Still Wrong"))
        rows,ledger,report=plan([bad],self.ledger,self.client)
        self.assertFalse(rows)
        self.assertEqual(ledger["held_recoveries"]["b"*64],self.cid)
        changed=[gym(name="Still Wrong")]
        self.assertIn("recovery_already_attempted_reapprove",plan([bad],ledger,self.client,gyms=changed)[2]["hold_reasons"])
        archive(bad,rows,ledger,report,self.client)
        latest=correction(dict(GOOD,host_name="Still Wrong",approved_at="2026-12-26T19:02:00Z"),"c","b")
        # A new receipt must be chronologically after the new approval.
        latest[1]["received_at"]="2026-12-26T19:03:00Z"
        self.assertEqual(len(plan([latest],ledger,self.client,gyms=changed)[0]),1)

    def test_concurrent_versions_held(self):
        recs=[correction(),correction(dict(GOOD,approved_at="2026-12-26T19:00:30Z"),"c")]
        for group in (recs,[correction(),self.old]):
            rows,ledger,r=plan(group,self.ledger,self.client)
            self.assertFalse(rows)
            self.assertIn("multiple_active_recovery_versions",r["hold_reasons"])
            self.assertIn("b"*64,ledger["held_recoveries"])

    def test_does_not_bypass_directory_date_or_duplicate_validation(self):
        for changes,reason in (({"city":"Wrong"},"directory_location_conflict"),
                               ({"event_date_text":"2026-12-25"},"past_event"),
                               ({"event_date_text":"2026-12-26 to 2027-01-01"},"multiple_or_range_dates")):
            self.assertIn(reason,plan([correction(dict(GOOD,**changes))],self.ledger,self.client)[2]["hold_reasons"])
        existing=plan([delivery(GOOD,"f")])[0]
        self.assertEqual(len(existing),1)
        rows,_,report=plan([correction()],self.ledger,self.client,existing)
        self.assertFalse(rows)
        self.assertEqual(report["counts"]["duplicate"],1)

    def test_conflicting_held_source_other_id(self):
        ledger=copy.deepcopy(self.ledger)
        ledger["holds"]["f"*64]=list(ledger["holds"][self.cid])
        self.assertIn("recovery_conflicting_held_source",plan([correction()],ledger,self.client)[2]["hold_reasons"])

    def test_retention_disabled(self):
        self.assertIn("recovery_requires_retention",plan([correction()],self.ledger,self.client,retention=False)[2]["hold_reasons"])

    def test_parent_corruption_fails_closed(self):
        key=next(k for k in self.client.data if k.startswith("held/v2/"))
        corrupted=json.loads(self.client.data[key])
        corrupted["payload"]["events"][0]["host_name"]="Tampered"
        self.client.data[key]=json.dumps(corrupted).encode()
        with self.assertRaises(ValueError):
            plan([correction()],self.ledger,self.client)

    def test_invalid_envelopes(self):
        for modify in (lambda r:r["payload"].update(recovery_of="invalid"),
                       lambda r:r["payload"].update(recovery_of="b"*64),
                       lambda r:r["payload"]["events"][0].update(approved_at=None),
                       lambda r:r["payload"].update(events=[GOOD,dict(GOOD,candidate_id=GOOD["candidate_id"]+"|2")],counts={"approved":2})):
            key,r=correction()
            modify(r)
            with self.assertRaises(ValueError):
                reader.validate_batch(r,key,"approved")


class TestStoryRecovery(unittest.TestCase):
    def test_archived_story_hold_requires_explicit_fresh_reapproval(self):
        e=story_event(event_date_text="Saturday 01/01/2027, 9 AM",
                      approved_at="2026-12-24T19:00:00Z")
        old=story_record([e],mode="approved",received_at="2026-12-24T20:00:00Z")
        client=ArchiveR2([])
        rows,ledger,report=plan([old])
        self.assertEqual(rows,[])
        self.assertIn("weekday_date_conflict",report["hold_reasons"])
        cid=reader.digest(e["candidate_id"])
        self.assertEqual(ledger["holds"][cid],[cid])
        archive(old,rows,ledger,report,client)
        corrected=dict(e,event_date_text="Saturday 01/02/2027, 9 AM",
                       approved_at="2026-12-26T19:00:00Z")
        new=story_record([corrected],"b",mode="approved",
                         received_at="2026-12-26T19:01:00Z")
        self.assertIn("previously_held_requires_resolution",
                      plan([new],ledger,client)[2]["hold_reasons"])
        new[1]["payload"]["recovery_of"]="a"*64
        rows,ledger,report=plan([new],ledger,client)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["DATE"],"01/02/2027")
        self.assertEqual(report["recovery_revalidations"],1)
        archive(new,rows,ledger,report,client)
        self.assertEqual(json.loads(client.data[status.receipt_key("a"*64)])["candidates"][cid]["state"],"held")
        self.assertEqual(json.loads(client.data[status.receipt_key("b"*64)])["candidates"][cid]["state"],"committed")
        self.assertFalse(plan([new],ledger,client,existing=rows)[0])

if __name__=="__main__":
    unittest.main()

