"""IBJJF location joining, safe empty feeds and end-to-end local publication."""
from collections import Counter
import copy
import io
import json
import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock, patch
from competition_discovery import ibjjf, smoothcomp as sc, feed
from events_intake import inspect_inbox as reader, publish_inbox as publisher, publication_status, retire_inbox
from test_competition_feed import worker_records
from test_events_intake import event, record

NOW=datetime(2026,12,27,22,tzinfo=timezone.utc)


def pair(ident=876001, variant="", city="Boston", state="MA", country=ibjjf.US,
         venue="Reggie Lewis Track and Athletic Center", year=2030):
    # Public calendar + upcoming shapes corresponding to the observed IBJJF
    # schema. Future names/dates/IDs here are synthetic, not real announcements.
    kids="Kids " if "kids" in variant else ""
    nogi="No-Gi " if "nogi" in variant else ""
    title=f"Boston Spring {kids}International Open IBJJF Jiu-Jitsu {nogi}Championship {year}"
    slug=sc.norm(title).replace(" ","-")
    c=dict(id=ident,name=title,city=city,local=venue,region="North America",
           year=year,month="May",startDay=4,endDay=5,intervalDays="May 4 - May 5",
           status="published",pageUrl="/events/"+slug)
    d=dict(name=title,slug=slug,city=city,state=state,country=country,
           eventIntervalDays=c["intervalDays"],urlLogo=f"https://www.ibjjfdb.com/Championship/Logo/{ident}",
           publishedPage=True)
    return c,d


def docs(*pairs):
    return ({"infosite_events":[p[0] for p in pairs]},{"championships":[p[1] for p in pairs]})


class IBJJF(unittest.TestCase):
    def setUp(self):
        self.pairs=[pair(),pair(876002,"nogi"),pair(876003,"kids"),pair(876004,"kids nogi")]
        self.docs=docs(*self.pairs)
        self.other=pair(876009,city="Portland",state="OR",venue="Portland Expo Center")
    def build(self, docs_=None, now=NOW, existing=()):
        with patch.object(sc,"catalog",return_value=list(existing)):
            return json.loads(ibjjf.build(*(docs_ or self.docs),now))
    def records(self, result):
        result=copy.deepcopy(result)
        result["generated_at"]=datetime.now(timezone.utc).isoformat()
        return worker_records(json.dumps(result).encode())

    def test_distinct_divisions_use_start_date_and_exact_venue(self):
        out=self.build()
        self.assertEqual(out["counts"],{"candidate":4})
        self.assertEqual({r["fields"]["event_name"] for r in out["items"]},
            {"IBJJF Boston Spring Open (GI)","IBJJF Boston Spring Open (NO GI)",
             "IBJJF Boston Spring Open (KIDS)","IBJJF Boston Spring Open (KIDS NO GI)"})
        self.assertTrue(all(r["fields"]["event_date"]=="2030-05-04" for r in out["items"]))
        self.assertTrue(all(r["fields"]["instagram_link"]==ibjjf.PROFILE for r in out["items"]))
        self.assertEqual(len({r["candidate_id"] for r in out["items"]}),4)
        self.assertEqual(out["coverage"]["verified_us_count"],4)

    def test_valid_zero_versus_failure(self):
        out=self.build(docs(self.other))
        self.assertEqual(out["regional_count"],0)
        self.assertEqual(out["counts"],{})
        self.assertEqual(out["coverage"]["verified_us_count"],1)
        self.assertFalse(self.records(out))
        for bad in [({},self.docs[1]),(self.docs[0],{}),({"infosite_events":[]},self.docs[1]),
                    (self.docs[0],{"championships":[]})]:
            with self.assertRaises(ValueError):
                self.build(bad)
        for mutate in [lambda c,d:d.update(eventIntervalDays="May 5"),
                       lambda c,d:d.update(urlLogo="https://example.com/876001"),
                       lambda c,d:c.update(startDay=5),lambda c,d:d.update(city="Portland")]:
            c,d=copy.deepcopy(self.pairs[0])
            mutate(c,d)
            with self.assertRaises(ValueError):
                self.build(docs((c,d)))

    def test_country_state_and_actual_venue_not_marketing_city(self):
        rows=[self.other,pair(876010,city="Portland",state="ME",venue="Test venue"),
              pair(876011,city="Springfield",state="MA",venue="Test venue"),
              pair(876012,city="Montreal",state="QC",country="Canada"),
              pair(876013,city="Hartford",state="CT"),pair(876014,city="Providence",state="RI"),
              pair(876015,city="Manchester",state="NH"),pair(876016,city="Burlington",state="VT")]
        out=self.build(docs(*rows))
        self.assertEqual({i["fields"]["state"] for i in out["items"]},set(sc.STATES))
        self.assertEqual(len(out["items"]),6)
        self.assertEqual(next(i["fields"]["city"] for i in out["items"] if i["fields"]["state"]=="ME"),"Portland")

    def test_calendar_only_venue_known_unknown_and_later_slug(self):
        c,d=copy.deepcopy(self.pairs[0])
        supplement=docs(self.other)
        c.update(status="upcoming",pageUrl=None)
        supplement[0]["infosite_events"].append(c)
        out=self.build(supplement)
        item=out["items"][0]
        self.assertEqual(item["listing_url"],ibjjf.CALENDAR)
        self.assertEqual(item["fields"]["state"],"MA")
        self.assertEqual(item["decision"],"possible")
        self.assertEqual(item["candidate_id"],"ibjjf:876001")
        self.assertFalse(self.records(out))
        published=self.build()["items"][0]
        self.assertEqual(item["candidate_id"],published["candidate_id"])
        self.assertNotEqual(item["revision"],published["revision"])
        c.update(city="Hartford",local="Unknown new venue")
        out=self.build(supplement)
        self.assertEqual(out["coverage"]["unresolved_location_count"],1)
        self.assertEqual(out["items"][0]["decision"],"possible")
        self.assertEqual(out["items"][0]["fields"]["state"],"")
        c.update(city="Unknown city")
        out=self.build(supplement)
        self.assertEqual(out["regional_count"],0)
        self.assertEqual(out["coverage"]["unresolved_location_count"],1)
        self.assertEqual(out["unresolved_locations"][0]["candidate_id"],"ibjjf:876001")
        c["status"]="published"
        with self.assertRaises(ValueError):
            self.build(supplement)

    def test_duplicate_existing_and_changes(self):
        out=self.build()
        i=out["items"][0]
        f=i["fields"]
        title,_,brand,div=sc.identity(f["event_name"],{})
        existing=[(datetime.fromisoformat(f["event_date"]).date(),sc.norm(f["city"]),f["state"],brand,div,sc.norm(title))]
        duplicate=self.build(existing=existing)
        self.assertEqual(duplicate["items"][0]["decision"],"existing")
        self.assertEqual(duplicate["items"][0]["revision"],i["revision"])
        self.assertEqual(duplicate["items"][1]["decision"],"candidate")
        self.assertEqual(self.build(now=NOW+timedelta(days=1))["items"][0]["revision"],i["revision"])
        c,d=copy.deepcopy(self.pairs[0])
        c.update(startDay=5,endDay=6,intervalDays="May 5 - May 6")
        d["eventIntervalDays"]=c["intervalDays"]
        moved=self.build(docs((c,d)))["items"][0]
        self.assertEqual(moved["candidate_id"],i["candidate_id"])
        self.assertNotEqual(moved["revision"],i["revision"])

    def test_js_python_publisher_and_replay(self):
        records=self.records(self.build())
        self.assertEqual(len(records),4)
        self.assertTrue(all(r[1]["payload"]["source"]=="ibjjf-via-muse" for r in records))
        rows,ledger,report=publisher.plan_import(records,[],[],publisher.empty_ledger(),NOW,retention=True)
        self.assertEqual(len(rows),4)
        self.assertTrue(all(r["WHERE"]=="" and r["LAT"]=="" for r in rows))
        for k,r in records:
            receipt=publication_status.build_receipt(k,r,dict(report,mode="publish"),ledger,rows,[])
            self.assertEqual(next(iter(receipt["candidates"].values()))["state"],"committed")
        manifest=retire_inbox.archive_plan(records,report["decisions"],ledger)
        retire_inbox.validate_manifest(manifest,ledger)
        again,_,r=publisher.plan_import(records,[],rows,ledger,NOW,retention=True)
        self.assertEqual(again,[])
        self.assertEqual(r["counts"]["previously_processed"],4)
        for source in (reader.SOURCE,reader.COMP_SOURCE):
            k,bad=copy.deepcopy(records[0])
            bad["payload"]["source"]=source
            with self.assertRaises(ValueError):
                reader.validate_batch(bad,k,"approved")

    def test_cross_source_duplicate_both_directions(self):
        records=self.records(self.build())
        rows,_,_=publisher.plan_import(records,[],[],publisher.empty_ledger(),NOW)
        ig=event("IBJJF",category="Comp",event_name="Boston Spring International Open IBJJF Jiu-Jitsu Championship 2030",
                 instagram_handle="@ibjjf",host_name=None,city="Boston",state="MA",event_date_text="2030-05-04")
        igrec=record([ig],mode="approved")
        out,_,r=publisher.plan_import([igrec],[],rows,publisher.empty_ledger(),NOW)
        self.assertFalse(out)
        self.assertIn("competition_identity_conflict",r["hold_reasons"])
        out,_,r=publisher.plan_import(records+[igrec],[],[],publisher.empty_ledger(),NOW)
        self.assertEqual(len(out),4)
        self.assertEqual(r["hold_reasons"]["competition_identity_conflict"],1)
        # A calendar copy discovered by Smoothcomp shares the same identity.
        raw=dict(id=981234,title=ig["event_name"],startdate="2030-05-04",
                 location_city="Boston, MA", location_country="US",eventEnded=False,
                 categoryGroups=["1"],location_lat=42.3385,location_long=-71.018)
        with patch.object(sc,"catalog",return_value=[]):
            smooth=json.loads(feed.build([raw],NOW))
        smooth["generated_at"]=datetime.now(timezone.utc).isoformat()
        smoothrec=worker_records(json.dumps(smooth).encode())
        self.assertEqual(len(smoothrec),1)
        out,_,r=publisher.plan_import(smoothrec,[],rows,publisher.empty_ledger(),NOW)
        self.assertFalse(out)
        smoothrows,_,_=publisher.plan_import(smoothrec,[],[],publisher.empty_ledger(),NOW)
        out,_,r=publisher.plan_import(records,[],smoothrows,publisher.empty_ledger(),NOW)
        self.assertEqual(len(out),3)

    def test_guarded_refresh_uses_separate_storage(self):
        raw=json.dumps(self.build()).encode()
        client=Mock();client.get_object.return_value={"Body":io.BytesIO(raw)}
        with patch.dict(os.environ,{"GITHUB_REPOSITORY":reader.REPO,"GITHUB_REF":"refs/heads/main",
                     "GITHUB_EVENT_NAME":"schedule","DAILY":"false"},clear=True), \
             patch.object(ibjjf,"fetch",side_effect=self.docs) as fetch, \
             patch.object(ibjjf,"build",return_value=raw), patch.object(reader,"r2_client",return_value=client):
            with self.assertRaises(ValueError):
                ibjjf.refresh()
            fetch.assert_not_called()
            os.environ["DAILY"]="true"
            with patch("builtins.print"):
                ibjjf.refresh()
            self.assertEqual(client.put_object.call_args.kwargs["Key"],ibjjf.KEY)
            self.assertNotEqual(ibjjf.KEY,feed.KEY)
