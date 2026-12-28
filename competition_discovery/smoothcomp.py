"""Read-only PROD competition discovery. No approval, publication or external writes."""

import argparse
import csv
import json
import math
import re
import urllib.request
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
URL = "https://smoothcomp.com/en/events/upcoming"
STATES = {
    "CT": "Connecticut",
    "MA": "Massachusetts",
    "ME": "Maine",
    "NH": "New Hampshire",
    "RI": "Rhode Island",
    "VT": "Vermont",
}
BJJ = {"1", "3", "4", "7"}
# Only correct the marketing city at the actual venue. Never remap Boston globally.
PINS = [
    (42.12371, -70.82487, {"boston", "hanover"}, "Hanover", "MA"),
    (41.64413, -71.17826, {"tiverton"}, "Tiverton", "RI"),
    (44.26105, -69.77834, {"farmingdale"}, "Farmingdale", "ME"),
]


def norm(s):
    return " ".join(re.findall(r"[a-z0-9]+", s.casefold()))


def state_code(s):
    return next((k for k, v in STATES.items() if norm(s) in (k.lower(), v.lower())), "")


def rows(path, required):
    with path.open(encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        if not set(required.split()).issubset(r.fieldnames or []):
            raise ValueError(f"Check column headers in {path.name}")
        return list(r)


def organizers(path):
    result = {}
    for row in rows(path, "NAME IG ALIASES"):
        name, ig = row["NAME"].strip(), row["IG"].strip().lstrip("@").lower()
        if not norm(name) or (ig and not re.fullmatch(r"[a-z0-9_.]{1,30}", ig)):
            raise ValueError("Invalid organizer name or Instagram username")
        for a in [name] + row["ALIASES"].split("|"):
            if not norm(a):
                continue
            if result.setdefault(norm(a), (name, ig)) != (name, ig):
                raise ValueError(f"Conflicting organizer alias {a}")
    return result


def calendar(page):
    m = re.search(r"\b(?:var|let|const)\s+events\s*=\s*(?=\[)", page)
    if not m:
        raise ValueError("Calendar unavailable or layout changed. No conclusions about new events.")
    data, _ = json.JSONDecoder().raw_decode(page, m.end())
    if not data or not isinstance(data, list):
        raise ValueError("Empty or invalid event list")
    if not any(str(i.get("location_country", "")).upper() == "US" for i in data):
        raise ValueError("No US records. Check calendar coverage.")
    if not any(BJJ.intersection(map(str, i.get("categoryGroups") or [])) for i in data):
        raise ValueError("No Jiu-Jitsu category groups. Check calendar schema.")
    return data


def download():
    req = urllib.request.Request(
        URL, headers={"User-Agent": "ANYJJ-Competition-PROD/1.0 (read-only calendar preview)"}
    )
    with urllib.request.urlopen(req, timeout=45) as r:
        raw = r.read(16_000_001)
        if len(raw) > 16_000_000 or r.status != 200:
            raise ValueError("Incomplete Smoothcomp response")
        return raw.decode("utf-8")


def venue(rec):
    label = " ".join((rec["location_city"] or "").split())
    label = re.sub(r"[, ]+(USA|US|United States)$", "", label, flags=re.I)
    label = re.sub(r"\s+\d{5}(-\d{4})?$", "", label)
    city, sep, st = label.rpartition(",")
    if not sep:
        city, st = label, ""
        for k, full in STATES.items():
            m = re.fullmatch(r"(.+) (" + k + "|" + full + r")", label, re.I)
            if m:
                city, st = m[1], k
                break
    city = city.strip()
    state = state_code(st)
    lat, lon = (float(rec[k] or 0) for k in ("location_lat", "location_long"))
    if not math.isfinite(lat + lon):
        raise ValueError("Invalid venue coordinates")
    near = 40.95 <= lat <= 47.55 and -73.6 <= lon <= -66.8
    for y, x, names, town, code in PINS:
        if (
            norm(city) in names
            and (not st or state == code)
            and math.hypot((lat - y) * 111, (lon - x) * 82) < 0.45
        ):
            return town, code, ""
    if state:
        if lat and lon and not near:
            return city, state, "Check conflicting location coordinates"
        return city, state, "" if city else "Missing venue city"
    if near or (
        not (lat and lon) and any(v.lower() in rec["title"].lower() for v in STATES.values())
    ):
        return city, "", "Verify venue state"
    return None


def ibjjf_identity(title):
    """Normalize the standard IBJJF Open title to ANY's established naming.
    Separate advertised Kids, Gi and No-Gi retain separate identity.
    """
    text = norm(title)
    official = re.fullmatch(
        r"(.+?) (kids )?international open ibjjf jiu jitsu (no gi )?championship(?: 20[0-9]{2})?", text)
    compact = re.fullmatch(r"ibjjf (.+?) open(?: (kids|adults|gi|no gi|kids no gi|kids gi))?(?: 20[0-9]{2})?", text)
    if official:
        place, kids, nogi = official.groups()
        divisions = ("KIDS", "NO GI") if kids and nogi else ("KIDS",) if kids else ("NO GI",) if nogi else ("GI",)
    elif compact:
        place, division = compact.groups()
        divisions = {"kids":("KIDS",), "kids no gi":("KIDS","NO GI"),
                     "kids gi":("KIDS",), "no gi":("NO GI",),
                     "gi":("GI",), "adults":("GI",)}.get(division, ())
    else:
        return None
    base = "IBJJF " + place.title() + " Open" + (" ("+" ".join(divisions)+")" if divisions else "")
    return base, "ibjjf", "ibjjf", divisions


def identity(title, aliases):
    ib = ibjjf_identity(title)
    if ib:
        return ib
    text = norm(title)
    hits = [v for a, v in aliases.items() if " " + a + " " in " " + text + " "]
    orgs = set(hits)
    name, ig = next(iter(orgs)) if len(orgs) == 1 else ("", "")
    # One row per advertised competition. Category tags describe eligibility only.
    divisions = []
    if re.search(r"\b(kids?|children|youth)\b", text):
        divisions.append("KIDS")
    if re.search(r"\badults?\b", text):
        divisions.append("ADULTS")
    rest = re.sub(r"\bno ?gi\b", " NOGI ", text)
    if re.search(r"\bgi\b", rest):
        divisions.append("GI")
    if "NOGI" in rest:
        divisions.append("NO GI")
    base = name or title.strip()
    if name == "BJJ Boston 24/7/365" and text == "bjj boston 24 7 365 superfight series":
        base = name + " Superfight Series"
    elif name == "Fuji BJJ":
        season = next(
            (s for s in ("Spring", "Summer", "Fall", "Winter") if s.lower() in text.split()), None
        )
        base = f"Fuji {season} Championship" if season else title.strip()
    elif name and name not in {
        "Grappling Industries",
        "NAGA Grappling",
        "Newbreed BJJ",
        "Tap Cancer Out",
    }:
        base = title.strip()
    if base == name or (name == "Fuji BJJ" and base != title.strip()):
        base += "".join(f" ({d})" for d in divisions)
    return base, ig, norm(name or title), tuple(divisions)


def catalog(path, aliases):
    result = []
    for i in rows(path, "EVENT FOR CITY STATE DATE"):
        if norm(i["EVENT"]) not in {"comp", "comp invite", "tournament"}:
            continue
        when = datetime.strptime(i["DATE"].strip(), "%m/%d/%Y").date()
        state = state_code(i["STATE"])
        if not state:
            continue
        title, _, brand, div = identity(i["FOR"], aliases)
        result.append((when, norm(i["CITY"]), state, brand, div, norm(title)))
    if not result:
        raise ValueError("No New England competition rows in the comparison CSV")
    return result


def classify(day, city, state, brand, div, name, existing, prior, reasons):
    key = (day, norm(city), state, brand, div, norm(name))
    if prior:
        expected = (
            prior["DATE"],
            norm(prior["CITY"]),
            state_code(prior["STATE"]),
            norm(prior["NAME"]),
        )
        if expected != (day.isoformat(), norm(city), state, norm(name)):
            reasons.append("Previously seen ID with changed details")
        elif not reasons and key not in existing:
            return "seen"
    if key in existing and (not reasons or reasons == ["Verify organizer Instagram"]):
        reasons.clear()
        return "existing"
    for d, c, s, b, v, t in existing:
        if b != brand:
            continue
        if d == day and (norm(city), state) != (c, s):
            reasons.append("Same organizer and date, check venue")
        elif d == day and (not div or not v or div == v) and key not in existing:
            reasons.append("Check title or division against existing event")
        elif 0 < abs((d - day).days) <= 14 and (norm(city), state, div) == (c, s, v):
            reasons.append("Check for a reschedule")
    return "possible" if reasons else "candidate"


def preview(data, aliases, existing, seen, today):
    items = []
    ids = {}
    unlocated = []
    for rec in data:
        if rec["location_country"] != "US" or rec["eventEnded"]:
            continue
        day = date.fromisoformat(rec["startdate"])
        if day < today:
            continue
        title = " ".join(rec["title"].split())
        groups = set(map(str, rec["categoryGroups"]))
        tagged = bool(groups & BJJ)
        if not tagged and not re.search(
            r"\b(bjj|grappling|jiu jitsu|jiujitsu|no ?gi)\b", norm(title)
        ):
            continue
        if re.search(r"\b(camp|seminar|clinic|open mat|lifetime pass|workshop)\b", norm(title)):
            continue
        loc = venue(rec)
        if not loc:
            if not (
                float(rec["location_lat"] or 0) and float(rec["location_long"] or 0)
            ) and "," not in (rec["location_city"] or ""):
                unlocated.append(
                    dict(id=str(rec["id"]), city=rec["location_city"] or "Unknown", title=title)
                )
            continue
        if not title or not re.fullmatch(r"[1-9]\d*", str(rec["id"])):
            raise ValueError("Invalid competition ID or title")
        city, state, warning = loc
        sid = "smoothcomp:" + str(rec["id"])
        if sid in ids:
            if ids[sid] != (day, city, state, title):
                raise ValueError(f"Conflicting calendar entries for {sid}")
            continue
        ids[sid] = (day, city, state, title)
        name, ig, brand, div = identity(title, aliases)
        reasons = [warning] if warning else []
        if not tagged:
            reasons.append("Verify sport")
        if not ig:
            reasons.append("Verify organizer Instagram")
        if re.search(r"\b(cancelled|canceled|postponed|rescheduled|tbd)\b", norm(title)):
            reasons.append("Verify event status")
        status = classify(day, city, state, brand, div, name, existing, seen.get(sid), reasons)
        fields = dict(
            event_name=name,
            instagram_link=f"https://www.instagram.com/{ig}/" if ig else None,
            event_date=day.isoformat(),
            city=city,
            state=state,
        )
        items.append(
            dict(
                candidate_id=sid,
                source="smoothcomp",
                source_title=title,
                source_city=rec["location_city"],
                fields=fields,
                decision=status,
                reasons=list(dict.fromkeys(reasons)),
            )
        )
    # Distinct IDs with identical display data must not silently create duplicates.
    collisions = Counter(tuple(i["fields"].values()) for i in items)
    for i in items:
        if collisions[tuple(i["fields"].values())] > 1:
            i["decision"] = "possible"
            i["reasons"].append("Multiple listings with the same event details")
    items.sort(key=lambda i: (i["fields"]["event_date"], i["candidate_id"]))
    return dict(
        as_of=today.isoformat(),
        source=URL,
        read_only=True,
        calendar_count=len(data),
        comparison_rows=len(existing),
        regional_count=len(items),
        unlocated_us=unlocated,
        counts=dict(Counter(i["decision"] for i in items)),
        items=items,
    )


SECTIONS = {
    "candidate": "Candidates for review",
    "possible": "Possible matches",
    "seen": "Previously seen in Muse",
    "existing": "Already listed in PROD",
}


def markdown(report):
    def safe(s):
        return re.sub(r"([^\w .,/()\-])", lambda m: f"&#{ord(m[1])};", s or "Unverified")

    lines = [
        "# Smoothcomp · PROD preview",
        "",
        f"{report['as_of']} · {report['calendar_count']:,} calendar listings · {report['regional_count']} regional results · {report['comparison_rows']} PROD competition rows",
        "",
        "Read only. Coverage of Muse history is limited to the PROD seen list. Nothing was submitted or published.",
        "",
    ]
    if report["unlocated_us"]:
        lines += [
            "<details><summary>US listings with incomplete location data ("
            + str(len(report["unlocated_us"]))
            + ")</summary>",
            "",
        ]
        for row in report["unlocated_us"]:
            lines.append(f"- {safe(row['title'])} — {safe(row['city'])} ({safe(row['id'])})")
        lines += ["", "</details>", ""]
    for code, header in SECTIONS.items():
        lines.extend([f"## {header} ({report['counts'].get(code,0)})", ""])
        subset = [i for i in report["items"] if i["decision"] == code]
        if not subset:
            continue
        lines.extend(["Event | Organizer Instagram | Start | City | State", "---|---|---|---|---"])
        for item in subset:
            f = item["fields"]
            link = f["instagram_link"]
            handle = f"[@{link.split('/')[-2]}]({link})" if link else "Unverified"
            lines.append(
                " | ".join(
                    [
                        safe(f["event_name"]),
                        handle,
                        f["event_date"],
                        safe(f["city"]),
                        safe(f["state"]),
                    ]
                )
            )
        lines.append("")
        for i in subset:
            if i["reasons"]:
                lines.append(f"- {safe(i['fields']['event_name'])} — {', '.join(i['reasons'])}")
        lines.append("")
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--html", type=Path, help="Saved calendar HTML for an offline replay")
    p.add_argument("--events", type=Path, default=ROOT / "events.csv")
    p.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=datetime.now(ZoneInfo("America/New_York")).date(),
    )
    p.add_argument("--out", type=Path, default=Path("smoothcomp-preview"))
    args = p.parse_args()
    aliases = organizers(ROOT / "competition_organizers.csv")
    existing = catalog(args.events, aliases)
    prior = rows(Path(__file__).with_name("prod_seen.csv"), "SOURCE_ID NAME DATE CITY STATE")
    seen = {i["SOURCE_ID"]: i for i in prior}
    if len(seen) != len(prior):
        raise ValueError("Duplicate source ID in PROD seen list")
    data = calendar(args.html.read_text(encoding="utf-8") if args.html else download())
    report = preview(data, aliases, existing, seen, args.as_of)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "discovery.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (args.out / "preview.md").write_text(markdown(report), encoding="utf-8")
    print(report["calendar_count"], report["regional_count"], report["counts"])


if __name__ == "__main__":
    main()
