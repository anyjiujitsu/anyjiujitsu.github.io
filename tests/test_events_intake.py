from __future__ import annotations
import copy
import json
import unittest
from datetime import date
from events_intake import inspect_inbox as p

TODAY=date(2026,12,24)
def gym(name="Example Academy",city="Whitman",region="Massachusetts",ig="examplegym"):
    return dict(zip(p.GYM_FIELDS,[region,city,name,ig,"","","Y","","42.1","-70.9"]))

def event(n="One",**changes):
    url=f"https://www.instagram.com/p/{n}/"
    e={"candidate_id":url,"source_url":url,"approval_status":"approved","category":"Open Mat",
       "event_name":"Holiday Open Mat: 9AM","host_name":"Example Academy","instagram_handle":"@examplegym",
       "city":"Whitman","state":"MA","event_date_text":"Fri 2026-12-25, 9:00 AM","open_to_all":"Yes",
       "caption":"PRIVATE_CAPTION_DO_NOT_EXPORT","notes":"PRIVATE_NOTES_DO_NOT_EXPORT"}
    e.update(changes)
    return e

def record(events, n="a", mode="test", received_at=None):
    id=n*64
    return p.PREFIXES[mode]+id+".json", {"inbox_schema_version":2,"environment":"prod","mode":mode,"delivery_id":id,"received_at":received_at,
       "payload":{"schema_version":"2.0","source":p.SOURCE,"counts":{"approved":len(events)},"events":events}}

def inspect(events, existing=(), gyms=None):
    return p.inspect_records([record(events)],gyms if gyms is not None else [gym()],existing,TODAY,"test")

class TestInbox(unittest.TestCase):
    def test_preview_normalizes_exact_directory_row(self):
        r=inspect([event(city=None,state=None)])
        self.assertEqual(r["counts"],{"ready":1,"duplicate":0,"held":0})
        self.assertEqual(r["directory_matches"],1)
        row=r["results"][0]["normalized_preview"]
        self.assertEqual(list(row),p.EVENT_FIELDS)
        self.assertEqual((row["WHERE"],row["CITY"],row["STATE"],row["DAY"],row["DATE"],row["CREATED"]),
                         ("Example Academy","Whitman","Massachusetts","Friday","12/25/2026","12/24/2026"))
        self.assertEqual(row["LAT"],"42.1")
        self.assertEqual(row["MEMBER"],"")
        self.assertFalse(r["events_csv_modified"])
        self.assertNotIn("PRIVATE_CAPTION",json.dumps(r))
        self.assertNotIn("PRIVATE_NOTES",json.dumps(r))
        self.assertNotIn("instagram.com",json.dumps(r))

    def test_past_still_shows_normalized_preview_but_is_held(self):
        r=inspect([event(event_date_text="Wed 2026-12-23, 9:00 AM")])
        self.assertEqual(r["counts"]["held"],1)
        self.assertEqual(r["hold_reasons"],{"past_event":1})
        self.assertEqual(r["results"][0]["normalized_preview"]["DATE"],"12/23/2026")

    def test_exact_existing_duplicate_ignores_time_format(self):
        row=inspect([event()])["results"][0]["normalized_preview"]
        row["FOR"]="Holiday Open Mat: 9:00AM"
        row["DATE"]="12/25/2026"
        r=inspect([event()],existing=[row])
        self.assertEqual(r["counts"]["duplicate"],1)

    def test_similar_existing_event_held(self):
        row=inspect([event()])["results"][0]["normalized_preview"]
        row["FOR"]="Christmas Open Mat"
        r=inspect([event()],existing=[row])
        self.assertIn("same_venue_date_category_existing",r["hold_reasons"])

    def test_two_posts_same_event(self):
        r=inspect([event("One"),event("Two",event_name="Holiday Open Mat: 9:00 AM")])
        self.assertEqual(r["counts"],{"ready":1,"duplicate":1,"held":0})

    def test_two_possible_sessions_same_venue_held(self):
        r=inspect([event("One"),event("Two",event_name="Holiday Open Mat: 3PM",event_date_text="Fri 2026-12-25, 3 PM")])
        self.assertEqual(r["counts"]["held"],2)
        self.assertIn("possible_duplicate_same_venue_date_category",r["hold_reasons"])

    def test_repeated_id_across_objects(self):
        e=event()
        r=p.inspect_records([record([e],"a"),record([dict(e,caption="Updated metadata")],"b")],[gym()],[],TODAY,"test")
        self.assertEqual(r["counts"]["ready"],1)
        self.assertEqual(r["received_approved_events"],2)
        self.assertEqual(r["repeated_candidate_occurrences"],1)

    def test_corrected_identity_held_until_correction_policy(self):
        e=event()
        r=p.inspect_records([record([e],"a"),record([dict(e,event_name="New Name")],"b")],[gym()],[],TODAY,"test")
        self.assertIn("conflicting_versions_same_id",r["hold_reasons"])
        self.assertEqual(r["counts"]["ready"],0)

    def test_unknown_categories_and_locations(self):
        r=inspect([event(category="unknown",instagram_handle="unmatched",host_name="Elsewhere")])
        self.assertIn("no_exact_directory_match",r["hold_reasons"])
        self.assertIn("unknown_category",r["hold_reasons"])
        self.assertIsNone(r["results"][0]["normalized_preview"])

    def test_handle_location_conflict(self):
        r=inspect([event(city="Boston")])
        self.assertIn("directory_location_conflict",r["hold_reasons"])

    def test_same_handle_multiple_locations(self):
        g=[gym(),gym(city="Boston")]
        r=inspect([event(city=None)],gyms=g)
        self.assertIn("ambiguous_directory_handle",r["hold_reasons"])
        r=inspect([event()],gyms=g)
        self.assertEqual(r["counts"]["ready"],1)

    def test_exact_name_city_state_fallback(self):
        r=inspect([event(instagram_handle=None)])
        self.assertEqual(r["results"][0]["directory_match"],"name_city_state")
        self.assertEqual(r["counts"]["ready"],1)

    def test_different_host_account(self):
        r=inspect([event(host_name="Other Academy")])
        self.assertIn("host_name_differs_from_directory",r["hold_reasons"])

    def test_no_date_guessing(self):
        for s in ["Tomorrow 9 AM","Dec 25","2026-02-30","Tue 2026-12-25","2026-12-25 to 2026-12-26","Dec 25–26, 2026"]:
            with self.subTest(s=s):
                self.assertEqual(inspect([event(event_date_text=s)])["counts"]["held"],1)
        self.assertEqual(p.parse_event_date("December 25, 2026, 9AM"),(date(2026,12,25),None))
        self.assertEqual(p.parse_event_date("12/25/2026"),(date(2026,12,25),None))

    def test_conflicting_time_and_title(self):
        r=inspect([event(event_date_text="Fri 2026-12-25, 5 PM")])
        self.assertIn("conflicting_start_times",r["hold_reasons"])
        r=inspect([event(event_name="Holiday Open Mat")])
        self.assertEqual(r["results"][0]["normalized_preview"]["FOR"],"Holiday Open Mat")

    def test_preserve_title_verbatim(self):
        name="Holiday Open Mat:  9AM"
        r=inspect([event(event_name=name)])
        self.assertEqual(r["results"][0]["normalized_preview"]["FOR"],name)
        self.assertEqual(r["counts"]["ready"],1)

    def test_time_range_parses_start_not_end(self):
        for value in ("5:00–7:00 PM","5:00-7:00 PM","5 PM to 7 PM","5pm–7pm"):
            with self.subTest(value=value):
                r=inspect([event(event_name="Holiday Open Mat: 5:00PM",event_date_text="Fri 2026-12-25, "+value)])
                self.assertEqual(r["counts"]["ready"],1)
        r=inspect([event(event_date_text="Fri 2026-12-25, 5:00–7:00 PM")])
        self.assertIn("conflicting_start_times",r["hold_reasons"])

    def test_ambiguous_clock_ranges_stay_held(self):
        for value in ("11–1 PM","9 AM; 5 PM"):
            with self.subTest(value=value):
                r=inspect([event(event_date_text="Fri 2026-12-25, "+value)])
                self.assertIn("ambiguous_start_time",r["hold_reasons"])
        self.assertEqual(p.start_times("11 AM–1 PM"), ([(11,0,"AM")],False))

    def test_verified_name_variant_requires_location(self):
        g=gym(name="Example Academy")
        r=inspect([event(host_name="Example Jiu-Jitsu Academy")],gyms=[g])
        self.assertEqual(r["results"][0]["directory_match"],"instagram_handle_name_variant")
        self.assertEqual(r["results"][0]["normalized_preview"]["WHERE"],"Example Academy")
        self.assertEqual(r["counts"]["ready"],1)
        for changes in (dict(city=None),dict(state=None),dict(city="Boston")):
            r=inspect([event(host_name="Example Jiu-Jitsu Academy",**changes)],gyms=[g])
            self.assertEqual(r["counts"]["held"],1)
        r=inspect([event(host_name="Other Jiu-Jitsu Academy")],gyms=[g])
        self.assertEqual(r["counts"]["held"],1)

    def test_unknown_location_can_be_enriched_by_exact_handle(self):
        r=inspect([event(city="Unknown",state="Unknown")])
        self.assertEqual(r["counts"]["ready"],1)
        self.assertEqual(r["results"][0]["normalized_preview"]["CITY"],"Whitman")

    def test_same_flyer_identical_titles_different_dates(self):
        a=event(event_date_text="Fri 2026-12-25, 9 AM")
        b=dict(a,event_date_text="Sat 2026-12-26, 9 AM")
        a["candidate_id"] += "|occurrence-1"
        b["candidate_id"] += "|occurrence-2"
        r=inspect([a,b])
        self.assertEqual(r["unique_candidate_ids"],2)
        self.assertEqual(r["counts"],{"ready":2,"duplicate":0,"held":0})

    def schedule_pair(self):
        a=event(event_date_text="Thu 2026-12-24, 5:00-7:00 PM; Fri 2026-12-25, 9:00-11:00 AM",
                approved_at="2026-12-23T10:00:00Z")
        b=dict(a,event_date_text="Fri 2026-12-25, 9:00 AM")
        return a,b

    def test_valid_later_schedule_resolution_is_order_independent(self):
        a,b=self.schedule_pair()
        older=record([a],"f",received_at="2026-12-24T14:00:00Z")
        newer=record([b],"a",received_at="2026-12-24T15:00:00Z")
        for records in ([older,newer],[newer,older]):
            r=p.inspect_records(records,[gym()],[],TODAY,"test")
            self.assertEqual(r["counts"]["ready"],1)
            self.assertEqual(r["resolved_schedule_corrections"],1)
            self.assertEqual(r["results"][0]["normalized_preview"]["DATE"],"12/25/2026")

    def test_multiple_matching_old_dates_cannot_be_corrected_by_guess(self):
        a,b=self.schedule_pair()
        a["event_date_text"]="Thu 2026-12-24, 9 AM; Fri 2026-12-25, 9 AM"
        r=p.inspect_records([record([a],"a",received_at="2026-12-24T14:00:00Z"),
                             record([b],"b",received_at="2026-12-24T15:00:00Z")],[gym()],[],TODAY,"test")
        self.assertIn("conflicting_versions_same_id",r["hold_reasons"])

    def test_unrelated_revision_or_later_invalid_schedule_stays_held(self):
        a,b=self.schedule_pair()
        for newer in (dict(b,event_name="Changed name"),dict(b,approved_at="2026-12-24T10:00:00Z"),
                      dict(b,event_date_text="Sat 2026-12-26, 9 AM"),a):
            older=b if newer is a else a
            r=p.inspect_records([record([older],"a",received_at="2026-12-24T14:00:00Z"),
                                 record([newer],"b",received_at="2026-12-24T15:00:00Z")],[gym()],[],TODAY,"test")
            self.assertIn("conflicting_versions_same_id",r["hold_reasons"])
            self.assertEqual(r["resolved_schedule_corrections"],0)

    def test_two_conflicting_valid_dates_stay_held(self):
        a=event(approved_at="2026-12-23T10:00:00Z")
        b=dict(a,event_date_text="Sat 2026-12-26, 9 AM")
        r=p.inspect_records([record([a],"a",received_at="2026-12-24T14:00:00Z"),
                             record([b],"b",received_at="2026-12-24T15:00:00Z")],[gym()],[],TODAY,"test")
        self.assertIn("conflicting_versions_same_id",r["hold_reasons"])

    def test_same_receipt_timestamp_conflict_is_held(self):
        a,b=self.schedule_pair()
        r=p.inspect_records([record([a],"a",received_at="2026-12-24T14:00:00Z"),
                             record([b],"b",received_at="2026-12-24T14:00:00Z")],[gym()],[],TODAY,"test")
        self.assertIn("conflicting_versions_same_id",r["hold_reasons"])

    def test_access_metadata_never_gates_approved_events(self):
        for access in ("Yes", "No", "Members only", "Not open to all", "Private",
                       "Invitation only", "Women only", "Not stated", "", None):
            with self.subTest(access=access):
                e=event(open_to_all=access, category="Women's Only",
                        event_name="Women's Open Mat: 9AM",
                        notes="Members only", caption="Not open to all")
                r=inspect([e])
                self.assertEqual(r["counts"],{"ready":1,"duplicate":0,"held":0})
                self.assertEqual(r["results"][0]["normalized_preview"]["FOR"],e["event_name"])
                self.assertEqual(e["open_to_all"],access)

    def test_access_only_versions_are_not_conflicting(self):
        a=event(open_to_all="Yes")
        b=dict(a,open_to_all="Members only")
        for events in ((a,b),(b,a)):
            r=p.inspect_records([record([events[0]],"a"),record([events[1]],"b")],
                                [gym()],[],TODAY,"test")
            self.assertEqual(r["counts"],{"ready":1,"duplicate":0,"held":0})
        b["event_name"]="Changed name"
        r=p.inspect_records([record([a],"a"),record([b],"b")],[gym()],[],TODAY,"test")
        self.assertIn("conflicting_versions_same_id",r["hold_reasons"])

    def test_access_does_not_bypass_validation(self):
        for changes,reason in (({"event_name":"=HYPERLINK(1)"},"missing_or_unsafe_event_name"),
                               ({"city":"Boston"},"directory_location_conflict"),
                               ({"event_date_text":"2026-12-23"},"past_event")):
            r=inspect([event(open_to_all="No",**changes)])
            self.assertEqual(r["hold_reasons"],{reason:1})
        r=inspect([event(open_to_all=False)])
        self.assertEqual(r["rejected_batches"][0]["reason"],"invalid_event_field")

    def test_competition_without_directory_match_uses_approved_location(self):
        for category in ("Comp","Comp (Invite)","Tournament"):
            with self.subTest(category=category):
                e=event(category=category,event_name="Newbreed Grappling",
                        host_name="Newbreed BJJ",instagram_handle="@newbreedbjj",
                        city="Newtown",state="CT",event_date_text="Sun 2027-02-21")
                r=inspect([e])
                self.assertEqual(r["counts"],{"ready":1,"duplicate":0,"held":0})
                self.assertEqual(r["directory_matches"],0)
                row=r["results"][0]["normalized_preview"]
                self.assertEqual((row["EVENT"],row["FOR"],row["WHERE"],row["CITY"],row["STATE"],
                                  row["DAY"],row["DATE"],row["LAT"],row["LON"]),
                                 (category,"Newbreed Grappling","","Newtown","Connecticut",
                                  "Sunday","02/21/2027","",""))

    def test_competition_organizer_at_other_venue_is_not_a_gym_match(self):
        e=event(category="Comp",event_name="Example Competition",city="Boston",state="MA",
                event_date_text="2027-02-21")
        result=inspect([e])
        self.assertEqual(result["counts"]["ready"],1)
        self.assertEqual(result["directory_matches"],0)
        row=result["results"][0]["normalized_preview"]
        self.assertEqual((row["WHERE"],row["CITY"],row["LAT"],row["LON"]),("","Boston","",""))
        self.assertEqual(inspect([dict(e,category="Workshop")])["hold_reasons"],
                         {"directory_location_conflict":1})

    def test_verified_competition_gym_link_retained_coordinates_optional(self):
        e=event(category="Comp",event_name="Example Competition",event_date_text="2027-02-21")
        result=inspect([e])
        self.assertEqual(result["counts"]["ready"],1)
        self.assertEqual(result["directory_matches"],1)
        row=result["results"][0]["normalized_preview"]
        self.assertEqual((row["WHERE"],row["LAT"],row["LON"]),("Example Academy","42.1","-70.9"))
        result=inspect([e],gyms=[dict(gym(),LAT="NaN")])
        self.assertEqual(result["counts"]["ready"],1)
        self.assertEqual(result["results"][0]["normalized_preview"]["WHERE"],"Example Academy")
        self.assertEqual(result["results"][0]["normalized_preview"]["LAT"],"")

    def test_verified_competition_gym_still_holds_ambiguous_venue_collision(self):
        a=event("One",category="Comp",event_name="Example Championship",event_date_text="2027-02-21")
        b=event("Two",category="Comp",event_name="Example Tournament",event_date_text="2027-02-21")
        row=inspect([a])["results"][0]["normalized_preview"]
        self.assertEqual(inspect([b],existing=[row])["hold_reasons"],
                         {"same_venue_date_category_existing":1})
        self.assertEqual(inspect([a,b])["hold_reasons"],
                         {"possible_duplicate_same_venue_date_category":2})

    def test_hosted_competition_still_needs_valid_explicit_details(self):
        e=event(category="Comp",event_name="Underground VII",city="Rockland",state="ME",
                event_date_text="Sat 2027-01-23",host_name=None,instagram_handle="@flowsubonly")
        for changes,reason in (
            ({"city":None},"invalid_competition_location"),
            ({"city":"Unknown"},"invalid_competition_location"),
            ({"city":"TBD"},"invalid_competition_location"),
            ({"city":"=unsafe"},"invalid_competition_location"),
            ({"state":"NY"},"invalid_competition_location"),
            ({"state":None},"invalid_competition_location"),
            ({"event_name":"<unsafe>"},"missing_or_unsafe_event_name"),
            ({"event_name":"=unsafe"},"missing_or_unsafe_event_name"),
            ({"event_date_text":"Jan 23"},"missing_explicit_date"),
            ({"event_date_text":"2026-12-23"},"past_event"),
            ({"event_date_text":"2027-01-23 to 2027-01-24"},"multiple_or_range_dates"),
            ({"event_date_text":"Sun 2027-01-23"},"weekday_date_conflict"),
            ({"event_date_text":"2027-01-23 9 AM; 5 PM"},"ambiguous_start_time"),
        ):
            with self.subTest(changes=changes):
                result=inspect([dict(e,**changes)])
                self.assertEqual(result["counts"]["held"],1)
                self.assertIn(reason,result["hold_reasons"])
        for category in ("Open Mat","Seminar","Workshop","Women's Only"):
            result=inspect([dict(e,category=category)])
            self.assertIn("no_exact_directory_match",result["hold_reasons"])
            self.assertEqual(result["counts"]["ready"],0)

    def test_hosted_competitions_same_city_date_are_not_all_one_venue(self):
        e=event("Adults",category="Comp",event_name="Tap Cancer Out (ADULTS)",host_name=None,
                instagram_handle="@tapcancerout",city="Danvers",state="MA",event_date_text="2027-11-13")
        children=event("Kids",**{k:v for k,v in e.items() if k not in ("source_url","candidate_id","event_name")},
                       event_name="Tap Cancer Out (KIDS)")
        other=event("Other",category="Comp",event_name="Different Competition",host_name=None,
                    instagram_handle=None,city="Danvers",state="MA",event_date_text="2027-11-13")
        result=inspect([e,children,other])
        self.assertEqual(result["counts"]["ready"],3)
        existing=[result["results"][0]["normalized_preview"]]
        self.assertEqual(inspect([e,children,other],existing=existing)["counts"],
                         {"ready":2,"duplicate":1,"held":0})

    def test_hosted_competition_exact_duplicate_and_variant_still_protected(self):
        e=event("One",category="Comp",event_name="Newbreed Grappling",host_name=None,
                instagram_handle="@newbreedbjj",city="Newtown",state="CT",event_date_text="2027-02-21")
        same=event("Two",**{k:v for k,v in e.items() if k not in ("source_url","candidate_id")})
        row=inspect([e])["results"][0]["normalized_preview"]
        self.assertEqual(inspect([e,same])["counts"],{"ready":1,"duplicate":1,"held":0})
        result=inspect([e],existing=[dict(row,FOR="Newbreed BJJ",EVENT="Tournament")])
        self.assertEqual(result["hold_reasons"],{"competition_identity_conflict":1})
        result=inspect([e,dict(same,event_name="Newbreed BJJ",category="Tournament")])
        self.assertEqual(result["hold_reasons"],{"competition_identity_conflict":2})

    def test_no_unapproved_rows_even_in_mixed_batch(self):
        r=inspect([event("One"),event("Two",approval_status="pending")])
        self.assertEqual(r["unique_candidate_ids"],0)
        self.assertEqual(r["rejected_batches"][0]["reason"],"unapproved_event")

    def test_wrong_prefix_never_consumed(self):
        r=p.inspect_records([record([event()],mode="test")],[gym()],[],TODAY,"approved")
        self.assertEqual(r["rejected_batches"][0]["reason"],"wrong_prefix")
        self.assertEqual(r["counts"]["ready"],0)

    def test_bad_count_or_environment(self):
        k,b=record([event()])
        b["payload"]["counts"]["approved"]=2
        self.assertRaises(ValueError,p.validate_batch,b,k,"test")
        b["payload"]["counts"]["approved"]=1
        b["environment"]="dev"
        self.assertRaises(ValueError,p.validate_batch,b,k,"test")

    def test_invalid_gym_coordinates(self):
        g=gym(); g["LAT"]="NaN"
        r=inspect([event()],gyms=[g])
        self.assertIn("missing_or_invalid_gym_coordinates",r["hold_reasons"])

def story_event(**changes):
    e=event(candidate_id="story:examplegym:2027-01-01:holiday-open-mat-900am",
            source_url="https://www.instagram.com/examplegym/",media_type="story",
            scraped_from="[STORY_SCRAPE]",approved_at="2026-12-28T16:37:08.251Z",
            caption=None,post_created_at=None,event_date_text="Fri 2027-01-01, 9 AM")
    e.update(changes)
    return e


def story_record(events, n="a", mode="test", received_at=None):
    k,r=record(events,n,mode,received_at)
    r["payload"]["source"]=p.STORY_SOURCE
    return k,r


class TestStoryIntake(unittest.TestCase):
    def preview(self, records, existing=(), gyms=None):
        return p.inspect_records(records,gyms if gyms is not None else [gym()],
                                 list(existing),date(2026,12,28),"test")

    def test_faa_story_original_holds_corrected_date_keeps_identity(self):
        # Offline reproduction only; the proposed Jan 2 correction is a test,
        # not confirmation of the date actually advertised by the organizer.
        e=story_event(
            candidate_id="story:faa_ct:2027-01-01:holiday-open-mat-1000am-saturday",
            source_url="https://www.instagram.com/faa_ct/",instagram_handle="@faa_ct",
            host_name="Fighting Arts Academy CT",city="Milford",state="Connecticut",
            event_name="Holiday Open Mat: 10:00AM",section="possible",
            event_date_text="Sat 1/1/27 10:00AM-12:00PM",
            notes="Date conflict on flyer: New Years Day Closed.")
        g=[gym(e["host_name"],e["city"],e["state"],"faa_ct")]
        for dates,reason in ((e["event_date_text"],"missing_explicit_date"),
                             ("Saturday 01/01/2027 10:00AM-12:00PM","weekday_date_conflict")):
            result=self.preview([story_record([dict(e,event_date_text=dates)])],gyms=g)
            self.assertEqual(result["counts"]["held"],1)
            self.assertIn(reason,result["hold_reasons"])
            self.assertEqual(result["results"][0]["source_occurrence_sha256"],p.digest(e["candidate_id"]))
        corrected=dict(e,event_date_text="Saturday 01/02/2027 10:00AM-12:00PM",
                       approved_at="2026-12-28T17:10:00Z")
        result=self.preview([story_record([corrected])],gyms=g)
        self.assertEqual(result["counts"]["ready"],1)
        item=result["results"][0]
        self.assertEqual(item["normalized_preview"]["DATE"],"01/02/2027")
        self.assertEqual(item["normalized_preview"]["DAY"],"Saturday")
        self.assertEqual(item["start_minute_local"],600)
        self.assertEqual(item["source_occurrence_sha256"],p.digest(e["candidate_id"]))

    def test_multiple_occurrences_and_idempotent_replay(self):
        a=story_event()
        b=story_event(candidate_id="story:examplegym:2027-01-02:holiday-open-mat-900am",
                      event_date_text="Sat 2027-01-02, 9 AM")
        r=self.preview([story_record([a,b]),story_record([a],"b")])
        self.assertEqual(r["counts"],{"ready":2,"duplicate":0,"held":0})
        self.assertEqual(r["repeated_candidate_occurrences"],1)
        self.assertEqual(len({x["source_occurrence_sha256"] for x in r["results"]}),2)

    def test_story_and_feed_share_normalized_row_dedup(self):
        a=story_event()
        b=event(event_date_text=a["event_date_text"])
        r=self.preview([story_record([a]),record([b],"b")])
        self.assertEqual(r["counts"],{"ready":1,"duplicate":1,"held":0})
        row=next(x["normalized_preview"] for x in r["results"] if x["status"]=="ready")
        self.assertEqual(self.preview([story_record([a])],existing=[row])["counts"]["duplicate"],1)

    def test_multiple_same_day_same_category_remain_conservatively_held(self):
        a=story_event()
        b=story_event(candidate_id="story:examplegym:2027-01-01:holiday-open-mat-300pm",
                      event_name="Holiday Open Mat: 3PM",event_date_text="Fri 2027-01-01, 3 PM")
        r=self.preview([story_record([a,b])])
        self.assertEqual(r["counts"]["held"],2)
        self.assertIn("possible_duplicate_same_venue_date_category",r["hold_reasons"])
        self.assertEqual(len({x["source_occurrence_sha256"] for x in r["results"]}),2)

    def test_profile_is_not_a_post_or_a_general_url(self):
        a=story_event()
        for changes in (
            dict(source_url="https://www.instagram.com/other/"),
            dict(source_url="https://www.instagram.com/p/abc/"),
            dict(source_url="https://www.instagram.com/examplegym/?x=1"),
            dict(source_url="https://www.instagram.com/examplegym/\n"),
            dict(instagram_handle="@other"),
            dict(media_type="image"),dict(approved_at=None),
            dict(candidate_id="story:examplegym:2027-02-30:bad"),
            dict(candidate_id="story:examplegym:0000-01-01:bad"),
            dict(candidate_id="story:ExampleGym:2027-01-01:bad"),
            dict(candidate_id=a["candidate_id"]+"\n"),
            dict(approval_status="pending"),
            dict(candidate_id="story:stories:2027-01-01:a",
                 source_url="https://www.instagram.com/stories/",instagram_handle="@stories")
        ):
            with self.subTest(changes=changes):
                r=self.preview([story_record([dict(a,**changes)])])
                self.assertEqual(len(r["rejected_batches"]),1)
                self.assertEqual(r["received_approved_events"],0)
        for rec in (record([a]),story_record([a,event()]),record([event(media_type="story")])):
            self.assertEqual(len(self.preview([rec])["rejected_batches"]),1)

if __name__=="__main__":
    unittest.main()
