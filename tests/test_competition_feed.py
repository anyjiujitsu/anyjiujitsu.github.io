"""PROD only. All external storage and submission boundaries are simulated."""
import copy
import io
import json
import os
import subprocess
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, Mock

from competition_discovery import feed
from events_intake import inspect_inbox as reader, publish_inbox as publisher
from events_intake import publication_status, retire_inbox
from test_events_intake import event, record

NOW = datetime(2026,12,27,16,tzinfo=timezone.utc)
BASE = dict(id=999001, title="Tap Cancer Out (ADULTS)", startdate="2030-11-13",
            location_city="Danvers, MA", location_country="US", eventEnded=False,
            categoryGroups=["1"], location_lat=42.58, location_long=-70.95)
SAMPLE = [BASE, dict(BASE, id=999002, title="Tap Cancer Out (KIDS)")]


def worker_records(snapshot, *, approved_possible=None):
    # Actual JS Worker connected to the Python publisher using in-memory R2 and Queue.
    source = r"""
    import {readFileSync} from 'node:fs';
    import {timingSafeEqual} from 'node:crypto';
    import assert from 'node:assert/strict';
    Object.defineProperty(crypto.subtle,'timingSafeEqual',{
        value:(a,b)=>timingSafeEqual(Buffer.from(a),Buffer.from(b))});
    const src=readFileSync('cloudflare/events-intake/worker.js');
    const worker=(await import('data:text/javascript;base64,'+src.toString('base64'))).default;
    const {snapshot,approved_possible}=JSON.parse(readFileSync(0,'utf8'));
    const db=new Map([['discovery/v1/'+snapshot.source+'.json',snapshot]]);
    const keys=[];
    const env={EVENTS_PROD_INTAKE_ENABLED:'true',MUSE_WEBHOOK_TOKEN:'b'.repeat(64),COMPETITION_PUBLICATION_ENABLED:'true',
      EVENTS_AUTOMATION_ENABLED:'true',EVENTS_TRIGGER_QUEUE:{send:m=>keys.push(m.object.key)},
      EVENTS_INBOX:{put:(k,v)=>db.set(k,JSON.parse(v)),get:k=>db.has(k)?{json:()=>db.get(k)}:null}};
    async function send(route,body) {
      const req=new Request('https://anyjj-events-intake-prod.anynejiujitsu.workers.dev/v2/muse/competitions/'+route,
        {method:body?'POST':'GET',headers:{Authorization:'Bearer '+env.MUSE_WEBHOOK_TOKEN,
          'Content-Type':'application/json'},body:JSON.stringify(body)});
      const res=await worker.fetch(req,env);
      const data=await res.json();
      assert.equal(res.ok,true,JSON.stringify(data)); return data;
    }
    const feed=await send(snapshot.source==='ibjjf'?'ibjjf/feed':'feed');
    for(const {candidate_id,revision,listing_url,fields,decision} of feed.items) {
      if(decision!=='candidate' && !(decision==='possible' && Object.hasOwn(approved_possible,candidate_id))) continue;
      const approvedFields={...fields,...approved_possible[candidate_id]};
      const v={candidate_id,revision,listing_url,fields:approvedFields,environment:'prod',schema_version:'1.0',
        source:snapshot.source,category:'Comp',approval_status:'preview'};
      assert.equal((await send('validate',v)).stored,false);
      await send('approved',{...v,approval_status:'approved',approved_at:new Date().toISOString()});
    }
    console.log(JSON.stringify(keys.map(k=>[k,db.get(k)])));
    """
    request = json.dumps(dict(snapshot=json.loads(snapshot),
                              approved_possible=approved_possible or {})).encode()
    result = subprocess.run(["node","--input-type=module","-e",source], input=request,
                            cwd=reader.ROOT, capture_output=True, timeout=30)
    if result.returncode:
        raise AssertionError(result.stderr.decode()[-1200:])
    return json.loads(result.stdout)


class CompetitionFeed(unittest.TestCase):
    def setUp(self):
        with patch.object(feed.sc, "catalog",return_value=[]):
            self.snapshot = feed.build(SAMPLE, NOW)
        self.record = json.loads(self.snapshot)
        self.record["generated_at"] = datetime.now(timezone.utc).isoformat()

    def test_round_trip_divisions_and_status(self):
        records = worker_records(json.dumps(self.record).encode())
        self.assertEqual(len(records),2)
        rows,ledger,report = publisher.plan_import(records,[],[],publisher.empty_ledger(),NOW,retention=True)
        self.assertEqual(len(rows),2)
        self.assertEqual({x["FOR"] for x in rows},{"Tap Cancer Out (ADULTS)","Tap Cancer Out (KIDS)"})
        self.assertTrue(all(r["WHERE"]=="" and r["LAT"]=="42.58" for r in rows))
        manifest=retire_inbox.archive_plan(records,report["decisions"],ledger)
        retire_inbox.validate_manifest(manifest,ledger)
        for k,r in records:
            receipt=publication_status.build_receipt(k,r,dict(report,mode="publish"),ledger,rows,[])
            self.assertEqual(next(iter(receipt["candidates"].values()))["state"],"committed")
        again,_,out=publisher.plan_import(records,[],rows,ledger,NOW,retention=True)
        self.assertFalse(again)
        self.assertEqual(out["counts"]["previously_processed"],2)
        renamed=copy.deepcopy(records)
        renamed[0][1]["payload"]["events"][0]["event_name"]="Edited"
        again,_,out=publisher.plan_import(renamed,[],rows,ledger,NOW,retention=True)
        self.assertFalse(again)
        self.assertIn("processed_candidate_changed",out["hold_reasons"])

    def test_black_fly_explicit_approval_without_instagram(self):
        # Reproduce the reported PROD edge case from the known calendar listing.
        raw = dict(BASE, id=33517,
                   title="The Black Fly Kids Northeast Brazilian Jiu-Jitsu Championship",
                   startdate="2027-06-27", location_city="Rangeley, ME",
                   location_lat=44.9733902, location_long=-70.6528523,
                   url="https://smoothcomp.com/en/event/33517")
        with patch.object(feed.sc,"catalog",return_value=[]):
            snapshot = json.loads(feed.build([raw], NOW))
        snapshot["generated_at"] = datetime.now(timezone.utc).isoformat()
        item = snapshot["items"][0]
        self.assertEqual(item["decision"],"possible")
        self.assertEqual(item["reasons"],["Verify organizer Instagram"])
        self.assertIsNone(item["fields"]["instagram_link"])
        payload = json.dumps(snapshot).encode()
        self.assertEqual(worker_records(payload),[])  # no automatic possible-match submission
        records = worker_records(payload, approved_possible={
            "smoothcomp:33517":{"event_name":"The Black Fly Kids"}})
        self.assertEqual(len(records),1)
        k,r = records[0]
        event = r["payload"]["events"][0]
        self.assertIsNone(event["instagram_handle"])
        self.assertEqual(event["candidate_id"],item["candidate_id"])
        self.assertEqual(event["source_url"],item["listing_url"])
        self.assertEqual(event["revision"],item["revision"])
        rows,ledger,report = publisher.plan_import(records,[],[],publisher.empty_ledger(),NOW,retention=True)
        self.assertEqual(len(rows),1)
        row = rows[0]
        self.assertEqual({k:row[k] for k in ("EVENT","FOR","WHERE","CITY","STATE","DAY","DATE")},
            dict(EVENT="Comp",FOR="The Black Fly Kids",WHERE="",CITY="Rangeley",STATE="Maine",
                 DAY="Sunday",DATE="06/27/2027"))
        receipt = publication_status.build_receipt(k,r,dict(report,mode="publish"),ledger,rows,[])
        self.assertEqual(next(iter(receipt["candidates"].values()))["state"],"committed")
        manifest=retire_inbox.archive_plan(records,report["decisions"],ledger)
        retire_inbox.validate_manifest(manifest,ledger)
        again,_,replayed = publisher.plan_import(records,[],rows,ledger,NOW,retention=True)
        self.assertEqual(again,[])
        self.assertEqual(replayed["counts"]["previously_processed"],1)
        # A fresh ledger must still detect a pre-existing row.
        again,_,duplicate = publisher.plan_import(records,[],rows,publisher.empty_ledger(),NOW)
        self.assertEqual(again,[])
        self.assertEqual(duplicate["counts"]["duplicate"],1)
        for optional in ("",None):
            e = dict(event,instagram_handle=optional)
            reader.validate_competition(e)
        omitted = dict(event)
        del omitted["instagram_handle"]
        reader.validate_competition(omitted)
        for malformed in (123,[],{"handle":"x"},"not a handle","https://example.com/profile"):
            with self.assertRaises(ValueError):
                reader.validate_competition(dict(event,instagram_handle=malformed))

    def test_no_automatic_gym_link_or_overlap(self):
        records=worker_records(json.dumps(self.record).encode())
        rows,_,_=publisher.plan_import(records,[],[],publisher.empty_ledger(),NOW)
        existing=[dict(r,WHERE="Some Gym",EVENT="Comp (Invite)") for r in rows]
        out,_,report=publisher.plan_import(records,[],existing,publisher.empty_ledger(),NOW)
        self.assertFalse(out)
        self.assertEqual(report["hold_reasons"]["competition_identity_conflict"],2)
        records[0][1]["payload"]["source"]=reader.SOURCE
        with self.assertRaises(ValueError):
            publisher.plan_import(records,[],[],publisher.empty_ledger(),NOW)

    def test_instagram_competition_duplicate_checks_are_symmetric(self):
        calendar=worker_records(json.dumps(self.record).encode())
        rows,_,_=publisher.plan_import(calendar,[],[],publisher.empty_ledger(),NOW)
        ig=event("IGComp",category="Comp",event_name="Tap Cancer Out (ADULTS)",
                 instagram_handle="@tapcancerout",host_name=None,city="Danvers",state="MA",
                 event_date_text="2030-11-13")
        ig_record=record([ig],mode="approved")
        # An Instagram delivery cannot duplicate a calendar-published event.
        self.assertEqual(publisher.plan_import([ig_record],[],rows,publisher.empty_ledger(),NOW)[2]["counts"]["duplicate"],1)
        variant=record([dict(ig,category="Tournament")],mode="approved")
        out,_,report=publisher.plan_import([variant],[],rows,publisher.empty_ledger(),NOW)
        self.assertFalse(out)
        self.assertEqual(report["hold_reasons"],{"competition_identity_conflict":1})
        # In a mixed batch retain Instagram priority and publish the distinct
        # Kids division without suppressing it merely for sharing a date/city.
        out,_,report=publisher.plan_import(calendar+[ig_record],[],[],publisher.empty_ledger(),NOW)
        self.assertEqual({r["FOR"] for r in out},{"Tap Cancer Out (ADULTS)","Tap Cancer Out (KIDS)"})
        self.assertEqual(report["hold_reasons"],{"competition_identity_conflict":1})

    def test_revision_and_validation(self):
        with patch.object(feed.sc, "catalog",return_value=[]):
            stable=json.loads(feed.build(SAMPLE,NOW+timedelta(days=1)))
            moved=json.loads(feed.build([dict(BASE,location_city="Salem, MA")],NOW))
        original=self.record["items"][0]
        self.assertEqual(stable["items"][0]["revision"],original["revision"])
        self.assertNotEqual(moved["items"][0]["revision"],original["revision"])
        with patch.object(feed.sc,"catalog",return_value=[]), \
             patch.object(feed.sc,"classify",return_value="existing"):
            changed_decision=json.loads(feed.build(SAMPLE,NOW))
        self.assertEqual(changed_decision["items"][0]["revision"],original["revision"])
        for data in [[],[dict(BASE,url="https://invalid.example/en/event/999001")],
                     [dict(BASE,url="https://smoothcomp.com/en/event/99")]]:
            with self.assertRaises(ValueError):
                feed.build(data,NOW)

    def test_refresh_guards_and_readback(self):
        client=Mock()
        client.get_object.return_value={"Body":io.BytesIO(self.snapshot)}
        with patch.dict(os.environ,{"GITHUB_REPOSITORY":reader.REPO,"GITHUB_REF":"refs/heads/main",
                "GITHUB_EVENT_NAME":"schedule","GITHUB_RUN_ATTEMPT":"1","DAILY":"false"},clear=True), \
             patch.object(feed.sc,"download",return_value="var events = "+json.dumps(SAMPLE)) as download, \
             patch.object(reader,"r2_client",return_value=client), patch.object(feed,"build",return_value=self.snapshot):
            with self.assertRaises(ValueError):
                feed.refresh()
            os.environ.update(GITHUB_EVENT_NAME="workflow_dispatch",GITHUB_REPOSITORY="prod")
            with self.assertRaises(ValueError):
                feed.refresh()
            download.assert_not_called()
            os.environ["GITHUB_REPOSITORY"]=reader.REPO
            with patch("builtins.print"):
                feed.refresh()
            self.assertEqual(client.put_object.call_args.kwargs["Key"],feed.KEY)
            self.assertEqual(client.put_object.call_args.kwargs["Bucket"],reader.BUCKET)
            with self.assertRaises(ValueError):
                feed.refresh()
