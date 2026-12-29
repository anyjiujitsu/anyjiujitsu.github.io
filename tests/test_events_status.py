import copy
import json
import unittest
from events_intake import publication_status as status, inspect_inbox as reader
from events_intake import retire_inbox as retire, publish_inbox as pub
from test_events_intake import event, gym, story_event, story_record
from test_events_retention import batch, make, MemoryR2, NOW


def committed_report(report):
    return dict(report,mode="publish",csv_staged=bool(report["rows_to_append"]),
                ledger_staged=True,git_push_performed=True)


class TestPublicationReceipts(unittest.TestCase):
    def test_mixed_delivery_has_per_candidate_outcomes(self):
        good=event("Good")
        bad=event("Bad",host_name="Wrong",event_date_text="Sat 2026-12-26, 9AM")
        records=[batch([good,bad])]
        rows,ledger,report,manifest=make(records)
        receipt=status.build_receipt(*records[0],committed_report(report),ledger,rows,[gym()])
        items=receipt["candidates"]
        self.assertEqual(items[reader.digest(good["candidate_id"])]["state"],"committed")
        self.assertEqual(items[reader.digest(bad["candidate_id"])]["state"],"held")
        self.assertIn("host_name_differs_from_directory",items[reader.digest(bad["candidate_id"])]["reasons"])
        self.assertNotIn("PRIVATE_CAPTION",json.dumps(receipt))
        self.assertNotIn("PRIVATE_NOTES",json.dumps(receipt))
        self.assertNotIn("instagram.com",json.dumps(receipt))
        self.assertEqual(manifest["objects"][0]["destination"].split("/")[0],"held")
    def test_receipt_exists_before_delete_and_stays_on_retry(self):
        records=[batch([event()])]
        rows,ledger,report,manifest=make(records)
        client=MemoryR2(records)
        def write(key,record):
            self.assertIn(key,client.data) if not client.deleted else None
            r=status.build_receipt(key,record,committed_report(report),ledger,rows,[gym()])
            status.store_receipt(client,r)
        task=manifest["objects"][0]
        self.assertEqual(retire.archive_one(client,task,write_status=write),"processed")
        receipt_key=status.receipt_key(records[0][1]["delivery_id"])
        original=client.data[receipt_key]
        self.assertEqual(retire.archive_one(client,task,write_status=write),"already_archived")
        retry=dict(json.loads(original))
        retry["candidates"][reader.digest(event()["candidate_id"])]["state"]="already_committed"
        self.assertFalse(status.store_receipt(client,retry))
        self.assertEqual(client.data[receipt_key],original)
    def test_receipt_failure_prevents_pending_deletion(self):
        records=[batch([event()])]
        rows,ledger,report,manifest=make(records)
        client=MemoryR2(records)
        def fail(*_): raise RuntimeError("R2 unavailable")
        with self.assertRaises(RuntimeError):
            retire.archive_one(client,manifest["objects"][0],write_status=fail)
        self.assertIn(records[0][0],client.data)
        self.assertFalse(client.deleted)
    def test_plan_or_unconfirmed_commit_cannot_make_receipt(self):
        records=[batch([event()])]
        rows,ledger,report,_=make(records)
        for r in (dict(report,mode="plan"),dict(committed_report(report),git_push_performed=False)):
            with self.assertRaises(ValueError):
                status.build_receipt(*records[0],r,ledger,rows,[gym()])
    def test_duplicate_uses_exact_existing_csv_row(self):
        records=[batch([event()])]
        rows,_,_,_=make(records)
        rows[0]["FOR"]="Holiday Open Mat: 9:00 AM"
        rows[0]["DATE"]="12/25/2026"
        _,ledger,report,_=make(records,existing=rows)
        receipt=status.build_receipt(*records[0],committed_report(report),ledger,rows,[gym()])
        item=next(iter(receipt["candidates"].values()))
        self.assertEqual(item["state"],"already_committed")
        self.assertEqual(item["row"][1],rows[0]["FOR"])
    def test_previous_processed_but_deleted_is_held(self):
        records=[batch([event()])]
        rows,ledger,_,_=make(records)
        _,nextledger,report,_=make(records,ledger,[])
        receipt=status.build_receipt(*records[0],committed_report(report),nextledger,[],[gym()])
        self.assertEqual(next(iter(receipt["candidates"].values()))["reasons"],["processed_row_missing_from_csv"])
    def test_different_delivery_version_cannot_claim_other_row(self):
        good=batch([event()])
        different=batch([event(event_date_text="Sat 2026-12-26, 9AM")],"b")
        rows,ledger,report,_=make([good])
        receipt=status.build_receipt(*different,committed_report(report),ledger,rows,[gym()])
        self.assertEqual(next(iter(receipt["candidates"].values()))["reasons"],["delivery_version_differs_from_processed_event"])
    def test_status_namespace_separate_from_expiring_archive(self):
        self.assertEqual(status.receipt_key("a"*64),"status/v2/"+"a"*64+".json")
        with self.assertRaises(ValueError): status.receipt_key("../test")

    def test_story_receipt_archive_and_replay(self):
        e=story_event()
        records=[story_record([e],mode="approved",received_at="2026-12-28T17:00:00Z")]
        rows,ledger,report,manifest=make(records)
        self.assertEqual(len(rows),1)
        receipt=status.build_receipt(*records[0],committed_report(report),ledger,rows,[gym()])
        cid=reader.digest(e["candidate_id"])
        self.assertEqual(receipt["candidates"][cid]["state"],"committed")
        client=MemoryR2(records)
        def store(k,r):
            status.store_receipt(client,status.build_receipt(k,r,committed_report(report),ledger,rows,[gym()]))
        self.assertEqual(retire.archive_one(client,manifest["objects"][0],write_status=store),"processed")
        self.assertEqual(retire.archive_one(client,manifest["objects"][0],write_status=store),"already_archived")
        self.assertEqual(make(records,ledger)[0],[])
