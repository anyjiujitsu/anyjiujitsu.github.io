"""Private PROD feed from IBJJF's own public calendar and upcoming-event JSON.
The calendar supplies stable IDs and dates; the upcoming list supplies country/state.
No account, scraping of brackets, registration details, or writes to site CSV.
"""
import calendar as cal
import hashlib
import json
import os
import re
import urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from . import smoothcomp as sc
from .feed import MAX_BYTES

BASE = "https://ibjjf.com"
CALENDAR = BASE + "/events/calendar"
CALENDAR_API = BASE + "/api/v1/events/calendar.json"
UPCOMING_API = BASE + "/api/v1/events/upcomings.json"
KEY = "discovery/v1/ibjjf.json"
LISTING = re.compile(r"https://ibjjf\.com/events/(?:calendar|[a-z0-9]+(?:-[a-z0-9]+)*)")
ID = re.compile(r"ibjjf:[1-9][0-9]*")
LOGO = re.compile(r"https://www\.ibjjfdb\.com/Championship/Logo/([1-9][0-9]*)")
PROFILE = "https://www.instagram.com/ibjjf/"
US = "United States of America"
US_STATES = set("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
MONTHS = {m: i for i, m in enumerate(cal.month_abbr) if i}
# Exact city + venue pairs, not a guess from a marketed tournament name.
# Boston: https://ibjjf.com/events/boston-fall-international-open-ibjjf-jiu-jitsu-championship-2026
# Long Beach: https://longbeachstate.com/sports/2025/5/27/parking
# Las Vegas: https://www.vegasmeansbusiness.com/listing/las-vegas-convention-center/31137/
KNOWN = {
    ("boston", "reggie lewis track and athletic center"): (US, "MA"),
    ("long beach", "lbs financial credit union pyramid"): (US, "CA"),
    ("las vegas", "las vegas convention center hall w1 w3"): (US, "NV"),
}


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "ANYJJ-Competition-PROD/1.0",
        "X-Requested-With": "XMLHttpRequest", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=45) as response:
        raw = response.read(8_000_001)
        if response.status != 200 or response.geturl() != url or len(raw) > 8_000_000:
            raise ValueError("Incomplete IBJJF response")
    return json.loads(raw)


def array(doc, field):
    data = doc.get(field) if isinstance(doc, dict) else None
    if not isinstance(data, list) or not data or not all(isinstance(r, dict) for r in data):
        raise ValueError("Invalid IBJJF " + field + " response")
    return data


def clean(v, max_len=512):
    if not isinstance(v, str):
        raise ValueError("Invalid IBJJF text")
    value = " ".join(v.split())
    if not value or len(value) > max_len or any(c in value for c in "<>") or value[0] in "=+@-":
        raise ValueError("Invalid IBJJF text")
    return value


def start(r):
    if type(r["year"]) is not int or type(r["startDay"]) is not int:
        raise ValueError("Invalid IBJJF date fields")
    when = date(r["year"], MONTHS[r["month"]], r["startDay"])
    if not re.match(r"^" + re.escape(r["month"]) + r" " + str(when.day) + r"(?:\*|\s|$)", r["intervalDays"]):
        raise ValueError("Conflicting IBJJF start date")
    return when


def build(calendar, upcoming, now, *, events=None, directory=None):
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    data = array(calendar, "infosite_events")
    details = array(upcoming, "championships")
    aliases = sc.organizers(sc.ROOT / "competition_organizers.csv")
    existing = sc.catalog(events or sc.ROOT / "events.csv", aliases)
    regional_cities = {sc.norm(r["CITY"]) for r in sc.rows(directory or sc.ROOT / "directory.csv", "CITY STATE")
                       if sc.state_code(r["STATE"])}
    regional_cities.update(("hartford","boston","providence","concord","augusta","montpelier",
                            "portland","manchester","burlington","springfield","worcester"))
    # One official numeric championship ID is shared by the calendar and logo URL.
    by_id, places = {}, defaultdict(set)
    for d in details:
        m = LOGO.fullmatch(d.get("urlLogo", ""))
        if not m or m[1] in by_id:
            raise ValueError("Missing or duplicate IBJJF detail identity")
        by_id[m[1]] = d
    if not any(d.get("country") == US and d.get("state") for d in details):
        raise ValueError("No verified US locations in upcoming IBJJF response")
    seen, future = set(), []
    for r in data:
        if type(r.get("id")) is not int or r["id"] <= 0 or str(r["id"]) in seen:
            raise ValueError("Missing or duplicate IBJJF calendar ID")
        ident = str(r["id"])
        seen.add(ident)
        when = start(r)
        if when < today or r.get("status") == "finished":
            continue
        if r.get("status") not in ("published", "upcoming"):
            raise ValueError("Unexpected upcoming IBJJF status")
        name = clean(r["name"])
        city, venue = clean(r["city"],128), clean(r["local"])
        detail = by_id.get(ident)
        if detail:
            if (clean(detail["name"]) != name or clean(detail["city"],128) != city
                    or detail["eventIntervalDays"] != r["intervalDays"]
                    or r["pageUrl"] != "/events/" + detail["slug"]):
                raise ValueError("Calendar and upcoming IBJJF detail mismatch")
            country = clean(detail["country"])
            if country==US and r["region"]!="North America":
                raise ValueError("Conflicting IBJJF geographic region")
            state = detail.get("state") or ""
            if not isinstance(state,str):
                raise ValueError("Invalid IBJJF location details")
            places[(sc.norm(city), sc.norm(venue))].add((country,state))
        elif r["status"] == "published":
            raise ValueError("Published future IBJJF competition missing from upcoming list")
        future.append((r, when, name, city, venue, detail))
    if not future or not any(r["region"] == "North America" for r,*_ in future):
        raise ValueError("No upcoming North American calendar coverage")
    # A future detail record missing from calendar means the two endpoints are out of sync.
    if set(by_id) - seen:
        raise ValueError("Upcoming IBJJF ID missing from calendar")
    items, unresolved = [], []
    verified_us = 0
    for r, when, title, city, venue, detail in future:
        if r["region"] != "North America":
            continue
        pair = (sc.norm(city), sc.norm(venue))
        reasons = []
        if detail:
            country, raw_state = detail["country"], detail.get("state") or ""
        elif len(places[pair]) == 1:
            country,raw_state = next(iter(places[pair]))
        elif pair in KNOWN and not places[pair]:
            country,raw_state = KNOWN[pair]
        else:
            country,raw_state = "", ""
        state = sc.state_code(raw_state)
        if country == US and (raw_state in US_STATES or state):
            verified_us += 1
            if not state:
                continue
        elif country and country != US:
            continue
        else:
            # An unpublished listing may not have country/state yet. Do not
            # infer an ambiguous state or silently claim full regional coverage.
            unresolved.append(dict(candidate_id="ibjjf:"+str(r["id"]), event_name=title,
                                   event_date=when.isoformat(), city=city, venue=venue))
            if sc.norm(city) not in regional_cities and not any(
                    re.search(r"\b"+re.escape(s.lower())+r"\b",title.lower()) for s in sc.STATES.values()):
                continue
            reasons.append("Verify IBJJF venue state and country")
        if not detail:
            # An announced calendar entry is useful before registration opens.
            # Require a human to review these early/unpublished listings.
            reasons.append("Calendar listing not yet published")
        url = BASE + r["pageUrl"] if r.get("pageUrl") else CALENDAR
        if not LISTING.fullmatch(url) or len(url)>512:
            raise ValueError("Invalid IBJJF listing URL")
        name, _, brand, div = sc.identity(title, aliases)
        f = dict(event_name=name,instagram_link=PROFILE,event_date=when.isoformat(),city=city,state=state)
        decision = sc.classify(when,city,state,brand,div,name,existing,None,reasons)
        if reasons == ["Calendar listing not yet published"] and (
                when,sc.norm(city),state,brand,div,sc.norm(name)) in existing:
            decision="existing"
            reasons=[]
        item = dict(source="ibjjf",candidate_id="ibjjf:"+str(r["id"]),listing_url=url,
                    source_title=title,source_city=city,source_venue=venue,fields=f)
        material=json.dumps(item,sort_keys=True,ensure_ascii=False,separators=(",",":"))
        item.update(revision=hashlib.sha256(material.encode()).hexdigest(),
                    decision=decision,reasons=list(dict.fromkeys(reasons)))
        items.append(item)
    collisions = Counter(tuple(i["fields"].values()) for i in items)
    for i in items:
        if collisions[tuple(i["fields"].values())]>1:
            i["decision"]="possible"
            i["reasons"].append("Multiple listings with the same event details")
    if verified_us == 0 or len(items)>2000 or len(unresolved)>2000:
        raise ValueError("Incomplete IBJJF geographic coverage")
    items.sort(key=lambda i:(i["fields"]["event_date"],i["candidate_id"]))
    result=dict(ok=True,environment="prod",schema_version="1.0",source="ibjjf",
                generated_at=now.astimezone(timezone.utc).isoformat(),as_of=today.isoformat(),
                calendar_count=len(data),regional_count=len(items),
                counts=dict(Counter(i["decision"] for i in items)),items=items,
                coverage=dict(future_count=len(future),published_count=len(details),
                              verified_us_count=verified_us,unresolved_location_count=len(unresolved)),
                unresolved_locations=unresolved)
    raw=json.dumps(result,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode()
    if len(raw)>MAX_BYTES:
        raise ValueError("IBJJF snapshot exceeds size limit")
    return raw


def refresh():
    from events_intake import inspect_inbox as inbox
    if (os.getenv("GITHUB_REPOSITORY") != inbox.REPO or os.getenv("GITHUB_REF") != "refs/heads/main"
            or os.getenv("GITHUB_EVENT_NAME") not in ("workflow_dispatch","schedule")
            or (os.getenv("GITHUB_EVENT_NAME")=="schedule" and os.getenv("DAILY")!="true")):
        raise ValueError("IBJJF refresh requires PROD main and enabled trigger")
    body=build(fetch(CALENDAR_API),fetch(UPCOMING_API),datetime.now(timezone.utc))
    client=inbox.r2_client()
    target=dict(Bucket=inbox.BUCKET,Key=KEY)
    client.put_object(**target,Body=body,ContentType="application/json",CacheControl="no-store")
    if client.get_object(**target)["Body"].read(MAX_BYTES+1)!=body:
        raise ValueError("PROD IBJJF feed read-back mismatch")
    result=json.loads(body)
    line=f"Verified private PROD IBJJF feed, {result['regional_count']} regional records; {result['coverage']}; {result['counts']}"
    print(line)
    for u in result["unresolved_locations"]:
        print("Unverified location:",u["event_name"],u["city"],u["venue"])
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as summary:
            print(line,file=summary)
            print("Unresolved locations: "+str(result["coverage"]["unresolved_location_count"]),file=summary)


if __name__=="__main__":
    refresh()
