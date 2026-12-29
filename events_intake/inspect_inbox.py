"""ANY PROD Muse approved inbox: read-only normalization and deduplication preview."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = "anyjiujitsu/anyjiujitsu.github.io"
BUCKET = "anyjj-events-inbox-prod"
SOURCE = "instagram-via-muse"
STORY_SOURCE = "instagram-story-via-muse"
PREFIXES = {"test": "test/approved/v2/", "approved": "approved/v2/"}
ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and not __package__:
    # The original inbox preview workflow starts this file by path.
    sys.path.insert(0, str(ROOT))
EVENT_FIELDS = ["EVENT", "FOR", "WHERE", "CITY", "STATE", "DAY", "DATE", "MEMBER",
                "NONMEMBER", "PRESALE", "CASH", "VENMO", "SIGN UP", "LAT", "LON", "CREATED"]
GYM_FIELDS = ["STATE", "CITY", "NAME", "IG", "SAT", "SUN", "OTA", "CREATED", "LAT", "LON"]
CATEGORIES = ["Seminar", "Open Mat", "Women's Only", "Workshop", "Charity Event", "Comp",
              "Comp (Invite)", "Tournament", "Grand Opening", "Kids Event", "Open House", "Self Defense"]
STATES = {"MA": "Massachusetts", "CT": "Connecticut", "RI": "Rhode Island",
          "NH": "New Hampshire", "ME": "Maine", "VT": "Vermont"}
URL = re.compile(r"https://www\.instagram\.com/(?:p|reel|tv)/[A-Za-z0-9_-]+/")
STORY_ID = re.compile(r"story:([a-z0-9_.]{1,30}):(\d{4}-\d{2}-\d{2}):[a-z0-9][a-z0-9_-]{0,255}")
STORY_PROFILE = re.compile(r"https://www\.instagram\.com/([a-zA-Z0-9_.]{1,30})/")
STORY_RESERVED = {"p", "reel", "reels", "tv", "stories", "explore", "accounts"}
HASH = re.compile(r"[a-f0-9]{64}")
ISO_DATE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
US_DATE = re.compile(r"(?<![\d/])\d{1,2}/\d{1,2}/\d{4}(?![\d/])")
MONTHS = re.compile(r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,\s*|\s+)(\d{4})\b",re.I)
WEEKDAYS = re.compile(r"\b(Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)\b",re.I)
TIME = re.compile(r"(?<!\d)(1[0-2]|[1-9])(?::([0-5]\d))?\s*([ap])\.?m\.?(?![a-z])",re.I)
# A shared trailing AM/PM applies to a same-half-day time range.
TIME_RANGE = re.compile(
    r"(?<![\d:-])(1[0-2]|[1-9])(?::([0-5]\d))?\s*([ap]\.?m\.?)?"
    r"\s*(?:[-–—]|\bto\b)\s*(1[0-2]|[1-9])(?::([0-5]\d))?\s*([ap]\.?m\.?)(?![a-z])",
    re.I)
TEXT_FIELDS = ["category", "event_name", "host_name", "instagram_handle", "city", "state",
               "event_date_text", "open_to_all", "source_url"]
MAX_OBJECT_BYTES = 8 * 1024 * 1024
MAX_BATCHES = 250
MAX_EVENTS = 10000


def digest(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def text(value):
    return value.strip() if isinstance(value, str) else ""


def key(value):
    value = unicodedata.normalize("NFKC", text(value)).casefold()
    value = value.replace("’", "'")
    return " ".join(re.findall(r"[^\W_]+", value, flags=re.UNICODE))


def time_values(value):
    return [(int(a), int(b or "0"), c.upper() + "M") for a,b,c in TIME.findall(text(value))]


def start_times(value):
    """Return the start of each explicitly stated session, not its end time."""
    raw = text(value)
    found = []
    uncertain = False
    for m in TIME_RANGE.finditer(raw):
        h, mi, mer, end_h, end_mi, end_mer = m.groups()
        h, mi, end_h, end_mi = int(h), int(mi or 0), int(end_h), int(end_mi or 0)
        if not mer and (h % 12, mi) >= (end_h % 12, end_mi):
            # Without a start meridiem, a range crossing noon/midnight
            # is ambiguous. Don't silently assign the end's meridiem.
            uncertain = True
        found.append((m.start(), (h, mi, (mer or end_mer)[0].upper()+"M")))
    remainder = TIME_RANGE.sub(lambda m: " " * len(m.group()), raw)
    for m in TIME.finditer(remainder):
        found.append((m.start(), (int(m[1]), int(m[2] or 0), m[3].upper()+"M")))
    return [t for _, t in sorted(found)], uncertain


def title_key(value):
    value = TIME.sub(lambda m:f"{int(m[1])}:{m[2] or '00'}{m[3].upper()}M", text(value))
    return key(value)


def handle(value):
    return text(value).removeprefix("@").casefold()


def state(value):
    value = text(value)
    return STATES.get(value.upper()) or next((s for s in STATES.values() if key(s)==key(value)), "")


def safe_field(value):
    return bool(value.strip()) and len(value) <= 512 and not value.lstrip().startswith(("=", "+", "-", "@")) and not any(ord(c) < 32 for c in value)


def mdy(d):
    return f"{d.month:02d}/{d.day:02d}/{d.year:04d}"


def parse_existing_date(value):
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            pass
    return None


def parse_event_date(value):
    """Only explicit, single, full-year dates; no inference from scan date."""
    s = text(value)
    dates = []
    try:
        dates += [date.fromisoformat(m.group()) for m in ISO_DATE.finditer(s)]
        dates += [datetime.strptime(m.group(), "%m/%d/%Y").date() for m in US_DATE.finditer(s)]
        for m in MONTHS.finditer(s):
            month = datetime.strptime(m[1][:3].title(), "%b").month
            dates.append(date(int(m[3]), month, int(m[2])))
    except ValueError:
        return None, "invalid_date"
    if not dates:
        return None, "missing_explicit_date"
    # Date ranges require individual candidates; do not choose one of two dates.
    if len(set(dates)) != 1 or re.search(r"\b\d{1,2}\s*[-–—]\s*\d{1,2}\s*,?\s*\d{4}\b", s) or re.search(r"\b\d{4}-\d\d-\d\d\s*(?:to|through|until|[-–—])\s*\d{1,2}\b",s,re.I):
        return None, "multiple_or_range_dates"
    d = dates[0]
    days = {m[1][:3].lower() for m in WEEKDAYS.finditer(s)}
    if days and days != {d.strftime("%a").lower()}:
        return None, "weekday_date_conflict"
    return d, None


def read_csv(path, required):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != required:
            raise ValueError(f"Unexpected CSV header: {path.name}")
        rows = list(reader)
    if any(None in r or any(v is None for v in r.values()) for r in rows):
        raise ValueError(f"Malformed CSV row: {path.name}")
    return rows


def location_text(value):
    value = text(value)
    return "" if key(value) in {"unknown", "not stated", "n a"} else value


def gym_name_variant(value):
    """Ignore only optional BJJ sport descriptors; keep distinctive words."""
    value = key(value)
    value = re.sub(r"\b(?:brazilian jiu jitsu|jiu jitsu|jiujitsu|bjj)\b", "", value)
    return " ".join(value.split())


def compatible_host(host, directory_name):
    a, b = gym_name_variant(host), gym_name_variant(directory_name)
    generic = {"academy", "gym", "club", "team", "training", "center", "centre", "school"}
    return bool(a and a == b and set(a.split()) - generic)


def select_gym(event, gyms):
    """Exact IG first; narrowly allow a sport-name variant with explicit location."""
    ig, host = handle(event.get("instagram_handle")), key(event.get("host_name"))
    city, raw_state = key(location_text(event.get("city"))), location_text(event.get("state"))
    region = state(raw_state)
    if raw_state and not region:
        return None, None, "state_outside_region_or_unknown"
    by_ig = [g for g in gyms if ig and handle(g["IG"]) == ig]
    def fits(g):
        return (not city or key(g["CITY"]) == city) and (not region or state(g["STATE"]) == region)
    if by_ig:
        matches = [g for g in by_ig if fits(g)]
        if not matches:
            return None, None, "directory_location_conflict"
        if len(matches) != 1:
            return None, None, "ambiguous_directory_handle"
        # A recognized publishing account may advertise another host's event.
        if host and host != key(matches[0]["NAME"]):
            if not (city and region and compatible_host(host, matches[0]["NAME"])):
                return None, None, "host_name_differs_from_directory"
            return matches[0], "instagram_handle_name_variant", None
        return matches[0], "instagram_handle", None
    if not (host and city and region):
        return None, None, "no_exact_directory_match"
    matches = [g for g in gyms if key(g["NAME"]) == host and fits(g)]
    if len(matches) == 1:
        return matches[0], "name_city_state", None
    return None, None, "ambiguous_directory_name" if matches else "no_exact_directory_match"


def row_key(row):
    return (key(row["EVENT"]), title_key(row["FOR"]), key(row["WHERE"]), key(row["CITY"]),
            key(state(row["STATE"]) or row["STATE"]), parse_existing_date(row["DATE"]))


def venue_key(row):
    k = row_key(row)
    return (k[0], *k[2:])


COMP_SOURCE = "smoothcomp-via-muse"
IBJJF_SOURCE = "ibjjf-via-muse"
COMP_SOURCES = {COMP_SOURCE, IBJJF_SOURCE}
COMP_PREFIXES = ("smoothcomp:", "ibjjf:")
COMP_CATEGORIES = {"Comp", "Comp (Invite)", "Tournament"}
COMP_CATEGORY_KEYS = {key(c) for c in COMP_CATEGORIES}


def validate_competition(e, source=COMP_SOURCE):
    url = e.get("source_url")
    cid = e.get("candidate_id")
    if source == COMP_SOURCE:
        from competition_discovery.feed import LISTING
        match = LISTING.fullmatch(url) if isinstance(url, str) else None
        valid_identity = bool(match and cid == "smoothcomp:" + match[1])
    elif source == IBJJF_SOURCE:
        from competition_discovery.ibjjf import LISTING, ID
        valid_identity = bool(isinstance(url,str) and LISTING.fullmatch(url)
                              and isinstance(cid,str) and ID.fullmatch(cid))
    else:
        valid_identity = False
    if (not valid_identity or len(url)>512
            or not isinstance(e.get("revision"), str) or not HASH.fullmatch(e["revision"])
            or timestamp(e.get("approved_at")) is None
            or text(e.get("category")) not in COMP_CATEGORIES
            or e.get("category") != text(e.get("category"))
            or not ISO_DATE.fullmatch(text(e.get("event_date_text")))):
        raise ValueError("invalid_competition")
    # Calendar events need a verified source listing, not an Instagram account.
    # Validate a supplied handle, but accept absent organizer contact metadata.
    ig = e.get("instagram_handle")
    if ig is not None and ig != "" and (
            not isinstance(ig, str) or not re.fullmatch("[a-z0-9_.]{1,30}", ig)):
        raise ValueError("invalid_competition")
    date.fromisoformat(e["event_date_text"])
    if "venue_coordinates" in e:
        pair = e["venue_coordinates"]
        if (not isinstance(pair, list) or len(pair) != 2
                or any(type(x) not in (float, int) for x in pair)
                or not 40.95 <= pair[0] <= 47.55 or not -73.6 <= pair[1] <= -66.8):
            raise ValueError("invalid_competition_coordinates")


def competition_row(event, today):
    name, city, region = text(event.get("event_name")), text(event.get("city")), state(event.get("state"))
    when = date.fromisoformat(event["event_date_text"])
    issues = []
    if not safe_field(name) or any(c in name for c in "<>"):
        issues.append("missing_or_unsafe_event_name")
    if not safe_field(city) or any(c in city for c in "<>") or key(city) in ("unknown","tbd","") or not region:
        issues.append("invalid_competition_location")
    if when < today:
        issues.append("past_event")
    row = dict.fromkeys(EVENT_FIELDS, "")
    row.update(EVENT=event["category"], FOR=name, CITY=city, STATE=region,
               DATE=mdy(when), DAY=when.strftime("%A"), CREATED=mdy(today))
    if "venue_coordinates" in event:
        row["LAT"], row["LON"] = (str(x) for x in event["venue_coordinates"])
    return row, None, issues


def competition_key(row, aliases):
    from competition_discovery.smoothcomp import identity
    if key(row["EVENT"]) not in COMP_CATEGORY_KEYS:
        return None
    title, _, _, divisions = identity(row["FOR"], aliases)
    return (title_key(title), divisions, *row_key(row)[3:])


def normalize(event, gyms, today):
    if text(event.get("candidate_id")).startswith(COMP_PREFIXES):
        return competition_row(event, today)
    reasons = []
    category = next((c for c in CATEGORIES if key(c) == key(event.get("category"))), "")
    is_comp = category in COMP_CATEGORIES
    if not category:
        reasons.append("unknown_category")
    name = event.get("event_name") if isinstance(event.get("event_name"), str) else ""
    if not safe_field(name) or (is_comp and any(c in name for c in "<>")):
        reasons.append("missing_or_unsafe_event_name")
    d, issue = parse_event_date(event.get("event_date_text"))
    if issue:
        reasons.append(issue)
    elif d < today:
        reasons.append("past_event")
    gym, match_method, issue = select_gym(event, gyms)
    if issue and not is_comp:
        reasons.append(issue)
    # Access information is editorial metadata. Muse approval, not this
    # field, determines whether an event is intended for publication.
    name_times = time_values(name)
    date_times, uncertain_time = start_times(event.get("event_date_text"))
    if uncertain_time or len(date_times) > 1:
        reasons.append("ambiguous_start_time")
    elif name_times and date_times and name_times[0] != date_times[0]:
        reasons.append("conflicting_start_times")
    # Muse's final approved title is authoritative. Never append or rewrite it.
    row = None
    if category and d and gym and safe_field(name):
        venue, city, region = text(gym["NAME"]), text(gym["CITY"]), state(gym["STATE"])
        if (not all(safe_field(x) for x in [venue, city, region])
                or (is_comp and any(c in venue + city for c in "<>"))):
            if is_comp:
                # An unreliable organizer-directory match is not venue evidence.
                gym, match_method = None, None
            else:
                reasons.append("invalid_directory_location")
        else:
            row = dict.fromkeys(EVENT_FIELDS, "")
            row.update({"EVENT":category, "FOR":name, "WHERE":venue, "CITY":city, "STATE":region,
                        "DAY":d.strftime("%A"), "DATE":mdy(d), "CREATED":mdy(today)})
            # Copy only finite valid gym coordinates. A competition does not
            # require coordinates, just as a calendar-source competition does.
            try:
                lat, lon = float(gym["LAT"]), float(gym["LON"])
                if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError()
                row.update(LAT=gym["LAT"], LON=gym["LON"])
            except (ValueError, TypeError):
                if not is_comp:
                    reasons.append("missing_or_invalid_gym_coordinates")
    if is_comp and gym is None:
        # An organizer can host a competition away from its own academy.
        # Trust the explicitly approved event city/state, not a guessed gym.
        # Blank WHERE is rendered as HOSTED LOCATION by the site.
        city = location_text(event.get("city"))
        region = state(event.get("state"))
        if (not safe_field(city) or any(c in city for c in "<>")
                or key(city) in {"unknown","tbd","not provided","not specified"} or not region):
            reasons.append("invalid_competition_location")
        elif d and safe_field(name):
            row = dict.fromkeys(EVENT_FIELDS, "")
            row.update(EVENT=category, FOR=name, CITY=city, STATE=region,
                       DATE=mdy(d), DAY=d.strftime("%A"), CREATED=mdy(today))
    return row, match_method, reasons


def validate_story(e):
    cid, url = e.get("candidate_id"), e.get("source_url")
    identity = STORY_ID.fullmatch(cid) if isinstance(cid, str) else None
    profile = STORY_PROFILE.fullmatch(url) if isinstance(url, str) else None
    if not identity:
        raise ValueError("invalid_event_identity")
    try:
        date.fromisoformat(identity[2])
    except ValueError:
        raise ValueError("invalid_event_identity") from None
    account = identity[1]
    if (not profile or profile[1].lower() != account or account in STORY_RESERVED
            or account.startswith(".") or account.endswith(".") or ".." in account
            or handle(e.get("instagram_handle")) != account):
        raise ValueError("invalid_event_identity")
    if e.get("media_type") != "story" or timestamp(e.get("approved_at")) is None:
        raise ValueError("invalid_story_metadata")
    # The date within the ID is provenance, not the approved event date.
    # A verified correction must preserve the exact frozen candidate ID.


def validate_batch(record, object_key, mode):
    prefix = PREFIXES[mode]
    if not object_key.startswith(prefix) or not object_key.endswith(".json"):
        raise ValueError("wrong_prefix")
    identifier = object_key[len(prefix):-5]
    if not HASH.fullmatch(identifier):
        raise ValueError("invalid_object_id")
    if not isinstance(record, dict) or record.get("inbox_schema_version") != 2 or record.get("environment") != "prod" or record.get("mode") != mode or record.get("delivery_id") != identifier:
        raise ValueError("invalid_record_metadata")
    payload = record.get("payload")
    if not isinstance(payload,dict) or payload.get("schema_version")!="2.0" or payload.get("source") not in {SOURCE, STORY_SOURCE, *COMP_SOURCES}:
        raise ValueError("invalid_payload")
    events = payload.get("events")
    counts = payload.get("counts")
    if not isinstance(events,list) or len(events)>500 or not isinstance(counts,dict) or type(counts.get("approved")) is not int or counts["approved"] != len(events):
        raise ValueError("invalid_approved_count")
    competition = payload.get("source") in COMP_SOURCES
    if competition and (mode != "approved" or len(events) != 1):
        raise ValueError("invalid_competition_envelope")
    seen=set()
    for e in events:
        if not isinstance(e,dict) or e.get("approval_status")!="approved":
            raise ValueError("unapproved_event")
        cid, url = e.get("candidate_id"),e.get("source_url")
        if competition:
            validate_competition(e, payload["source"])
        elif payload["source"] == STORY_SOURCE:
            validate_story(e)
        elif e.get("media_type") == "story" or not isinstance(cid,str) or len(cid)>2048 or not isinstance(url,str) or not URL.fullmatch(url) or not (cid==url or cid.startswith(url+"|") and cid[len(url)+1:].strip()):
            raise ValueError("invalid_event_identity")
        if cid in seen:
            raise ValueError("duplicate_id_in_batch")
        seen.add(cid)
        if any(e.get(f) is not None and not isinstance(e[f],str) for f in TEXT_FIELDS):
            raise ValueError("invalid_event_field")
    if "recovery_of" in payload:
        parent=payload["recovery_of"]
        if (not isinstance(parent,str) or not HASH.fullmatch(parent) or parent==identifier
                or len(events)!=1 or timestamp(events[0].get("approved_at")) is None):
            raise ValueError("invalid_recovery_envelope")
    return events


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(text(value).replace("Z", "+00:00"))
        return parsed if parsed.utcoffset() is not None else None
    except (TypeError, ValueError):
        return None


def material_key(event, ignore_date=False):
    return tuple(
        (event.get(f) or "") if f == "event_name" else
        text(event.get(f)) if f in {"source_url", "event_date_text"} else
        key(event.get(f))
        for f in TEXT_FIELDS if f != "open_to_all" and not (ignore_date and f == "event_date_text")
    )


def older_schedule_confirms(old, new):
    """Accept a corrected single occurrence only if the older full schedule
    uniquely corroborates the approved title's start time and corrected date."""
    old_text = old.get("event_date_text")
    new_date, new_issue = parse_event_date(new.get("event_date_text"))
    _, old_issue = parse_event_date(old_text)
    name_times = time_values(new.get("event_name"))
    new_times, new_uncertain = start_times(new.get("event_date_text"))
    if old_issue != "multiple_or_range_dates" or new_issue or new_uncertain or len(name_times) != 1 or new_times != name_times:
        return False
    matches = []
    for segment in re.split(r"[;\n]+", text(old_text)):
        if not segment.strip():
            continue
        d, issue = parse_event_date(segment)
        times, uncertain = start_times(segment)
        if issue or uncertain or len(times) != 1:
            return False
        if times == name_times:
            matches.append(d)
    return matches == [new_date]


def resolve_versions(occurrences):
    """Use receipt chronology, not object-key order; do not implement
    unrestricted latest-wins. Conflicting valid records remain held."""
    materials = {material_key(e) for e, _ in occurrences}
    if len(materials) == 1:
        return occurrences[0][0], False, False
    if any(t is None for _, t in occurrences):
        return occurrences[0][0], True, False
    latest = max(t for _, t in occurrences)
    latest_items = [e for e, t in occurrences if t == latest]
    if len({material_key(e) for e in latest_items}) != 1:
        return latest_items[0], True, False
    new = latest_items[0]
    approval = timestamp(new.get("approved_at"))
    if approval is None:
        return new, True, False
    for old, t in occurrences:
        if material_key(old) == material_key(new):
            continue
        if (t >= latest or timestamp(old.get("approved_at")) != approval
                or material_key(old, ignore_date=True) != material_key(new, ignore_date=True)
                or not older_schedule_confirms(old, new)):
            return new, True, False
    return new, False, True


def occurrence_metadata(event):
    """Sanitized source-occurrence identity independent of title edits and
    Instagram /p/ versus /reel/ routes; no raw URL in reports or ledger."""
    if text(event.get("candidate_id")).startswith(COMP_PREFIXES):
        return digest(event["candidate_id"]), None
    story_id = (digest(event["candidate_id"])
                if STORY_ID.fullmatch(text(event.get("candidate_id"))) else None)
    d, issue = parse_event_date(event.get("event_date_text"))
    times, uncertain = start_times(event.get("event_date_text"))
    if not times and not uncertain:
        times, uncertain = start_times(event.get("event_name"))
    if issue or uncertain or len(times) > 1:
        return story_id, None
    minute = None
    if times:
        h,m,mer=times[0]
        minute=(h%12)*60+m+(720 if mer=="PM" else 0)
    # A profile is shared by all screenshots from the same account. Do not
    # use it as a post shortcode or infer identity from edited date/time.
    if story_id:
        return story_id, minute
    # validate_batch has already checked the complete URL.
    shortcode=event["source_url"].rstrip("/").rsplit("/",1)[1]
    return digest(json.dumps([shortcode,d.isoformat(),minute],separators=(",",":"))),minute


def inspect_records(records, gyms, existing, today, mode):
    by_id=defaultdict(list)
    rejected=[]
    total_received=0
    batch_count=0
    for object_key, record in records:
        batch_count += 1
        try:
            approved = validate_batch(record,object_key,mode)
        except ValueError as e:
            rejected.append({"object_sha256":digest(object_key),"reason":str(e)})
            continue
        total_received += len(approved)
        if total_received>MAX_EVENTS:
            raise ValueError("Too many events for one preview; reduce scope.")
        for e in approved:
            by_id[e["candidate_id"]].append((e,timestamp(record.get("received_at"))))
    # Competition identity must be checked symmetrically across both sources.
    # Non-competition batches remain independent of the organizer catalog.
    aliases = None
    comp_existing = set()
    comp_pending = defaultdict(list)
    instagram_comp_pending = defaultdict(list)
    if any(key(e.get("category")) in COMP_CATEGORY_KEYS
           for occurrences in by_id.values() for e, _ in occurrences):
        from competition_discovery.smoothcomp import organizers
        aliases = organizers(ROOT / "competition_organizers.csv")
    exact_existing=set()
    venue_existing=set()
    for r in existing:
        if parse_existing_date(r["DATE"]) is None:
            raise ValueError("Unparseable date in events.csv; review before importing.")
        if aliases is not None:
            comp_existing.add(competition_key(r, aliases))
        exact_existing.add(row_key(r)); venue_existing.add(venue_key(r))
    results=[]
    eligible=defaultdict(list)
    for cid, occurrences in sorted(by_id.items()):
        e,conflict,corrected=resolve_versions(occurrences)
        row,match,reasons=normalize(e,gyms,today)
        if conflict:
            reasons.append("conflicting_versions_same_id")
        occurrence_id,start_minute=occurrence_metadata(e)
        item={"candidate_sha256":digest(cid),"source_occurrence_sha256":occurrence_id,
              "start_minute_local":start_minute,"occurrences":len(occurrences),
              "directory_match":match,"status":"held","reasons":reasons,
              "corrected_schedule":corrected,"normalized_preview":row}
        results.append(item)
        if row and not reasons:
            if row_key(row) in exact_existing:
                item["status"]="duplicate"
                item["reasons"].append("already_in_events_csv")
            elif row["EVENT"] in COMP_CATEGORIES:
                ck = competition_key(row, aliases)
                if ck in comp_existing:
                    item["reasons"].append("competition_identity_conflict")
                elif cid.startswith(COMP_PREFIXES):
                    comp_pending[ck].append(item)
                else:
                    if row["WHERE"] and venue_key(row) in venue_existing:
                        item["reasons"].append("same_venue_date_category_existing")
                    instagram_comp_pending[ck].append(item)
            elif venue_key(row) in venue_existing:
                item["reasons"].append("same_venue_date_category_existing")
            else:
                eligible[venue_key(row)].append(item)
    if aliases is not None:
        # A blank hosted venue is not an identity. Separate competitions and
        # divisions can share a city/date, so use the existing competition key
        # for either source rather than the ordinary gym/date/category key.
        # Keep the existing conservative ambiguity check for a real,
        # directory-matched gym venue. It must never apply to blank WHERE.
        verified_venues = defaultdict(list)
        for group in instagram_comp_pending.values():
            for i in group:
                row = i["normalized_preview"]
                if row["WHERE"] and not i["reasons"]:
                    verified_venues[venue_key(row)].append(i)
        for group in verified_venues.values():
            if len({row_key(i["normalized_preview"]) for i in group}) > 1:
                for i in group:
                    i["reasons"].append("possible_duplicate_same_venue_date_category")
        for ck, group in instagram_comp_pending.items():
            if (any(i["reasons"] for i in group)
                    or len({row_key(i["normalized_preview"]) for i in group}) > 1):
                for i in group:
                    if not i["reasons"]:
                        i["reasons"].append("competition_identity_conflict")
            else:
                eligible[("instagram_comp", ck)] = group
        # Retain Instagram priority, even if the competing IG group needs
        # review. Do not publish the calendar copy to bypass an ambiguity.
        for ck, group in comp_pending.items():
            if ck in instagram_comp_pending or len({row_key(i["normalized_preview"]) for i in group}) > 1:
                for i in group:
                    i["reasons"].append("competition_identity_conflict")
            else:
                eligible[("calendar_comp", ck)] = group
    for items in eligible.values():
        # Distinct names at same venue/date/type can be true separate sessions,
        # but do not automatically treat them as such at this stage.
        keys={row_key(item["normalized_preview"]) for item in items}
        if len(keys)>1:
            for item in items:
                item["reasons"].append("possible_duplicate_same_venue_date_category")
            continue
        items[0]["status"]="ready"
        for item in items[1:]:
            item["status"]="duplicate"
            item["reasons"].append("same_event_other_candidate")
    statuses=Counter(r["status"] for r in results)
    return {
        "mode":"read_only_preview","environment":"prod","source_prefix":PREFIXES[mode],
        "as_of":today.isoformat(),"batch_count":batch_count,"rejected_batches":rejected,
        "received_approved_events":total_received,"unique_candidate_ids":len(by_id),
        "repeated_candidate_occurrences":total_received-len(by_id),
        "directory_matches":sum(bool(r["directory_match"]) for r in results),
        "resolved_schedule_corrections":sum(r["corrected_schedule"] for r in results),
        "counts":{k:statuses[k] for k in ("ready","duplicate","held")},
        "hold_reasons":dict(Counter(reason for r in results if r["status"]=="held" for reason in r["reasons"])),
        "events_csv_modified":False, "results":results
    }


def r2_client():
    if os.environ.get("GITHUB_REPOSITORY") != REPO:
        raise ValueError("R2 preview is restricted to the ANY PROD repository.")
    account=os.environ.get("EVENTS_R2_ACCOUNT_ID","")
    access=os.environ.get("EVENTS_R2_ACCESS_KEY_ID","")
    secret=os.environ.get("EVENTS_R2_SECRET_ACCESS_KEY","")
    if not re.fullmatch(r"[a-f0-9]{32}",account) or not access or not secret:
        raise ValueError("Missing or invalid PROD inbox credentials.")
    import boto3
    from botocore.config import Config
    client=boto3.client("s3",endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                        aws_access_key_id=access,aws_secret_access_key=secret,region_name="auto",
                        config=Config(signature_version="s3v4",connect_timeout=10,read_timeout=30,
                                      retries={"max_attempts":3,"mode":"standard"}))
    return client


def r2_records(mode, *, client=None):
    # Read-only, including when verifying the held archive.
    if client is None:
        client=r2_client()
    prefix=PREFIXES[mode]
    count=0
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=BUCKET,Prefix=prefix):
        for obj in page.get("Contents",[]):
            k=obj["Key"]
            if not k.startswith(prefix) or not k.endswith(".json"):
                continue
            count+=1
            if count>MAX_BATCHES:
                raise ValueError("Too many batches for one preview; reduce scope.")
            if obj["Size"]>MAX_OBJECT_BYTES:
                yield k,None
                continue
            body=client.get_object(Bucket=BUCKET,Key=k)["Body"]
            try:
                raw=body.read(MAX_OBJECT_BYTES+1)
            finally:
                body.close()
            try:
                record=json.loads(raw) if len(raw)<=MAX_OBJECT_BYTES else None
            except (ValueError,UnicodeError):
                record=None
            yield k,record


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",choices=PREFIXES,default="test")
    parser.add_argument("--output",default="/tmp/any-events-preview.json",type=Path)
    args=parser.parse_args()
    # Only write a JSON report outside the repository. Never modify its contents.
    output=args.output.resolve()
    if output.is_relative_to(ROOT) or output.suffix!=".json":
        parser.error("output must be a JSON file outside the repository")
    try:
        gyms=read_csv(ROOT/"directory.csv",GYM_FIELDS)
        events=read_csv(ROOT/"events.csv",EVENT_FIELDS)
        today=datetime.now(ZoneInfo("America/New_York")).date()
        report=inspect_records(r2_records(args.source),gyms,events,today,args.source)
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
        summary={k:v for k,v in report.items() if k not in ("results","rejected_batches")}
        summary["rejected_batch_count"]=len(report["rejected_batches"])
        print(json.dumps(summary,indent=2))
        if not report["batch_count"] or report["rejected_batches"]:
            print("Preview requires a valid batch; no publication performed.",file=sys.stderr)
            return 1
        return 0
    except Exception as e:
        # SDK errors can contain request URLs; no raw payload, auth header or exception detail.
        print(f"Read-only preview failed: {type(e).__name__}. Check credentials, bucket and CSV schema.",file=sys.stderr)
        return 1


if __name__=="__main__":
    raise SystemExit(main())
