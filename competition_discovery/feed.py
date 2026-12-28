"""Private PROD discovery snapshot. Only the guarded PROD workflow uploads it."""
import hashlib
import json
import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from . import smoothcomp as sc

KEY = "discovery/v1/smoothcomp.json"
MAX_BYTES = 1024 * 1024
LISTING = re.compile(r"https://(?:[a-z0-9-]+\.)?smoothcomp\.com/en/event/([1-9][0-9]*)/?")


def build(data, now):
    today = now.astimezone(ZoneInfo("America/New_York")).date()
    aliases = sc.organizers(sc.ROOT / "competition_organizers.csv")
    prior = sc.rows(Path(__file__).with_name("prod_seen.csv"), "SOURCE_ID NAME DATE CITY STATE")
    seen = {r["SOURCE_ID"]: r for r in prior}
    if len(seen) != len(prior):
        raise ValueError("Conflicting PROD exclusion rules")
    report = sc.preview(data, aliases, sc.catalog(sc.ROOT / "events.csv", aliases), seen, today)
    items = report["items"]
    if not items or len(items) > 2000 or len({i["candidate_id"] for i in items}) != len(items):
        raise ValueError("Unusable regional snapshot")
    sources = {}
    regional = {i["candidate_id"] for i in items}
    for r in data:
        ident = str(r.get("id", ""))
        if "smoothcomp:" + ident not in regional:
            continue
        if ident in sources and any(sources[ident].get(k) != r.get(k) for k in
                ("url", "location_lat", "location_long", "location_country", "startdate", "title")):
            raise ValueError("Conflicting listing metadata")
        sources[ident] = r
    for i in items:
        ident = i["candidate_id"].removeprefix("smoothcomp:")
        raw = sources[ident]
        url = raw.get("url") or "https://smoothcomp.com/en/event/" + ident
        match = LISTING.fullmatch(url)
        if not match or match[1] != ident or len(url) > 512:
            raise ValueError("Invalid listing URL")
        i["listing_url"] = url
        f = i["fields"]
        if (i["decision"] not in sc.SECTIONS or not f["event_name"].strip()
                or len(f["event_name"]) > 512 or len(f["city"]) > 128
                or f["state"] not in {*sc.STATES, ""}):
            raise ValueError("Invalid discovery fields")
        lat, lon = (float(raw.get(k) or 0) for k in ("location_lat", "location_long"))
        if 40.95 <= lat <= 47.55 and -73.6 <= lon <= -66.8 and f["state"]:
            i["venue_coordinates"] = [lat, lon]
        # Exclusion decisions reflect PROD/Muse history, not source changes.
        material = json.dumps({k:v for k,v in i.items() if k not in ("decision","reasons")},
                              ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        i["revision"] = hashlib.sha256(material.encode()).hexdigest()
    result = dict(ok=True, environment="prod", schema_version="1.0", source="smoothcomp",
                  generated_at=now.astimezone(timezone.utc).isoformat(), as_of=report["as_of"],
                  calendar_count=report["calendar_count"], regional_count=len(items),
                  counts=dict(Counter(i["decision"] for i in items)), items=items)
    body = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(body) > MAX_BYTES:
        raise ValueError("Snapshot exceeds size limit")
    return body


def refresh():
    from events_intake import inspect_inbox as inbox
    if (os.getenv("GITHUB_REPOSITORY") != inbox.REPO
            or os.getenv("GITHUB_REF") != "refs/heads/main"
            or os.getenv("GITHUB_EVENT_NAME") not in ("workflow_dispatch", "schedule")
            or (os.getenv("GITHUB_EVENT_NAME") == "schedule" and os.getenv("DAILY") != "true")):
        raise ValueError("Feed refresh requires PROD main and an enabled trigger")
    data = sc.calendar(sc.download())
    body = build(data, datetime.now(timezone.utc))
    client = inbox.r2_client()
    target = dict(Bucket=inbox.BUCKET, Key=KEY)
    client.put_object(**target, Body=body, ContentType="application/json", CacheControl="no-store")
    if client.get_object(**target)["Body"].read(MAX_BYTES + 1) != body:
        raise ValueError("PROD feed read-back mismatch")
    report = json.loads(body)
    line = f"Verified private PROD feed, {report['regional_count']} regional records. "
    line += ", ".join(f"{k} {v}" for k, v in sorted(report["counts"].items()))
    print(line)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(line, file=summary)


if __name__ == "__main__":
    refresh()
