import copy
import io
import json
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from events_intake import inspect_inbox as reader, publish_inbox as pub, retire_inbox as retire
from test_events_intake import event, gym, record

NOW=datetime(2026,12,24,19,0,tzinfo=ZoneInfo("America/New_York"))

class S3Error(Exception):
    def __init__(self,code):
        self.response={"Error":{"Code":code}}

class MemoryR2:
    def __init__(self,records):
        self.data={k:json.dumps(r).encode() for k,r in records}
        self.deleted=[]
        self.fail_copy=False
        self.corrupt_copy=False
    def get_object(self,*,Bucket,Key):
        assert Bucket==reader.BUCKET
        if Key not in self.data: raise S3Error("NoSuchKey")
        return {"Body":io.BytesIO(self.data[Key])}
    def put_object(self,*,Bucket,Key,Body,ContentType,IfNoneMatch):
        assert Bucket==reader.BUCKET and IfNoneMatch=="*"
        if self.fail_copy: raise S3Error("503")
        if Key in self.data: raise S3Error("412")
        self.data[Key]=b"bad" if self.corrupt_copy else Body
    def delete_object(self,*,Bucket,Key):
        assert Bucket==reader.BUCKET
        assert Key.startswith("approved/v2/")
        self.deleted.append(Key)
        del self.data[Key]

def batch(events,n="a"):
    return record(events,n,mode="approved",received_at="2026-12-24T20:00:00Z")

def make(records,ledger=None,existing=()):
    rows,led,report=pub.plan_import(records,[gym()],list(existing),ledger or pub.empty_ledger(),NOW,retention=True)
    manifest=retire.archive_plan(records,report["decisions"],led)
    retire.validate_manifest(manifest,led)
    return rows,led,report,manifest

class TestRetention(unittest.TestCase):
    def test_new_and_replayed_archive(self):
        records=[batch([event()])]
        rows,ledger,report,manifest=make(records)
        self.assertEqual(len(rows),1)
        task=manifest["objects"][0]
        self.assertTrue(task["destination"].startswith("processed/v2/"))
        client=MemoryR2(records)
        self.assertEqual(retire.archive_one(client,task),"processed")
        self.assertEqual(retire.archive_one(client,task),"already_archived")
        self.assertEqual(client.deleted,[task["key"]])
        # Even after CSV removal and original/archive expiry, no resurrection.
        self.assertEqual(make(records,ledger)[0],[])
    def test_mixed_batch_preserved_as_held_and_blocks_changed_candidate(self):
        a=event("Good")
        b=event("Bad",event_date_text="Fri 2026-12-25, 3PM",event_name="Holiday Open Mat: 3PM",host_name="Wrong")
        records=[batch([a,b])]
        rows,ledger,report,manifest=make(records)
        self.assertEqual(len(rows),1)
        self.assertEqual(len(ledger["holds"]),1)
        task=manifest["objects"][0]
        self.assertTrue(task["destination"].startswith("held/v2/"))
        client=MemoryR2(records)
        self.assertEqual(retire.archive_one(client,task),"held")
        corrected=dict(b,host_name="Example Academy",event_date_text="Sat 2026-12-26, 3PM")
        self.assertEqual(make([batch([corrected],"b")],ledger,rows)[0],[])
    def test_same_source_new_candidate_held(self):
        a=event(host_name="Wrong")
        _,ledger,_,_=make([batch([a])])
        changed=dict(a,candidate_id=a["candidate_id"]+"|new",host_name="Example Academy")
        self.assertEqual(make([batch([changed],"b")],ledger)[0],[])
    def test_copy_failure_keeps_original(self):
        records=[batch([event()])]
        task=make(records)[3]["objects"][0]
        for field in ("fail_copy","corrupt_copy"):
            client=MemoryR2(records)
            setattr(client,field,True)
            with self.assertRaises(Exception):
                retire.archive_one(client,task)
            self.assertIn(task["key"],client.data)
            self.assertFalse(client.deleted)
    def test_changed_source_kept(self):
        records=[batch([event()])]
        task=make(records)[3]["objects"][0]
        client=MemoryR2(records)
        client.data[task["key"]]=json.dumps(batch([event(event_name="Changed")])[1]).encode()
        with self.assertRaises(ValueError): retire.archive_one(client,task)
        self.assertFalse(client.deleted)
    def test_ledger_mismatch_and_tampered_destination(self):
        records=[batch([event()])]
        _,ledger,_,manifest=make(records)
        with self.assertRaises(ValueError): retire.validate_manifest(manifest,pub.empty_ledger())
        manifest["objects"][0]["destination"]="test/approved/v2/anything.json"
        with self.assertRaises(ValueError): retire.validate_manifest(manifest,ledger)
    def test_already_exists_identical_copy(self):
        records=[batch([event()])]
        task=make(records)[3]["objects"][0]
        client=MemoryR2(records)
        client.data[task["destination"]]=client.data[task["key"]]
        self.assertEqual(retire.archive_one(client,task),"processed")
    def test_existing_archive_conflict_keeps_source(self):
        records=[batch([event()])]
        task=make(records)[3]["objects"][0]
        client=MemoryR2(records)
        client.data[task["destination"]]=b"different"
        with self.assertRaises(ValueError): retire.archive_one(client,task)
        self.assertFalse(client.deleted)
    def test_existing_publisher_ledger_compatible(self):
        pub.validate_ledger(pub.empty_ledger())
    def test_no_archive_on_ordinary_plan(self):
        _,ledger,_=pub.plan_import([batch([event(host_name="Wrong")])],[gym()],[],pub.empty_ledger(),NOW)
        self.assertEqual(ledger,pub.empty_ledger())
if __name__=="__main__":
    unittest.main()
