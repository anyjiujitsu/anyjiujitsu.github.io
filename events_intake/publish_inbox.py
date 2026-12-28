"""PROD-only approved-inbox publisher. Plan or stage append-only CSV+ledger edits.
Git commit/push and optional retention are separate guarded Actions steps. No R2 writes."""
from __future__ import annotations

import argparse
import copy
import csv
import io
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import inspect_inbox as reader
from .held_recovery import recovery_problem, archived_parent

ROOT=Path(__file__).resolve().parents[1]
LEDGER_REL=".github/events-import-ledger.json"
EASTERN=ZoneInfo("America/New_York")
HASH=reader.HASH
MAX_LEDGER=200000


def empty_ledger():
    return {"schema":1,"environment":"prod","entries":{}}


def validate_ledger(data):
    if (not isinstance(data,dict) or not {"schema","environment","entries"} <= set(data) <= {"schema","environment","entries","holds","held_recoveries"}
            or type(data["schema"]) is not int or data["schema"]!=1 or data["environment"]!="prod"
            or not isinstance(data["entries"],dict) or len(data["entries"])>MAX_LEDGER):
        raise ValueError("Invalid PROD import ledger")
    holds=data.get("holds",{})
    if not isinstance(holds,dict) or len(holds)+len(data["entries"])>MAX_LEDGER:
        raise ValueError("Invalid PROD held index")
    for cid, sources in holds.items():
        if (not isinstance(cid,str) or not HASH.fullmatch(cid) or not isinstance(sources,list)
                or len(sources)>100 or any(not isinstance(x,str) or not HASH.fullmatch(x) for x in sources)
                or len(sources)!=len(set(sources))):
            raise ValueError("Invalid PROD held index entry")
    attempts=data.get("held_recoveries",{})
    if not isinstance(attempts,dict) or len(attempts)>MAX_LEDGER:
        raise ValueError("Invalid PROD recovery history")
    for delivery,cid in attempts.items():
        if (not isinstance(delivery,str) or not HASH.fullmatch(delivery)
                or not isinstance(cid,str) or not HASH.fullmatch(cid) or cid not in holds):
            raise ValueError("Invalid PROD held recovery")
    for cid,v in data["entries"].items():
        if (not isinstance(cid,str) or not HASH.fullmatch(cid) or not isinstance(v,dict)
                or set(v)!={"row_sha256","source_occurrence_sha256","disposition"}
                or not isinstance(v["row_sha256"],str) or not HASH.fullmatch(v["row_sha256"])
                or not isinstance(v["source_occurrence_sha256"],str) or not HASH.fullmatch(v["source_occurrence_sha256"])
                or v["disposition"] not in {"published","duplicate","previously_processed"}):
            raise ValueError("Invalid ledger entry")


def row_digest(row):
    *fields,d=reader.row_key(row)
    if d is None:
        raise ValueError("Invalid row date")
    return reader.digest(json.dumps([*fields,d.isoformat()],ensure_ascii=False,separators=(",",":")))


def plan_import(records, gyms, existing, ledger, now, *, retention=False, recovery_lookup=None):
    """Always validate the real approved prefix, never the test prefix."""
    validate_ledger(ledger)
    if now.utcoffset() is None:
        raise ValueError("Timezone-aware clock required")
    local=now.astimezone(EASTERN)
    records=list(records)
    report=reader.inspect_records(records,gyms,existing,local.date(),"approved")
    # Fail closed on malformed batches; no partial publication.
    if report["rejected_batches"]:
        raise ValueError("Rejected approved batch; no changes made")
    result=copy.deepcopy(ledger)
    entries=result["entries"]
    held_index=result.get("holds",{})
    held_sources={source for sources in held_index.values() for source in sources}
    held_owners=defaultdict(set)
    for owner,sources in held_index.items():
        for source in sources:
            held_owners[source].add(owner)
    attempts=result.get("held_recoveries",{})
    active=defaultdict(list)
    for key,record in records:
        for event in reader.validate_batch(record,key,"approved"):
            active[reader.digest(event["candidate_id"])].append(record)
    revalidations=0
    recorded_rows={v["row_sha256"] for v in entries.values()}
    recorded_sources=defaultdict(set)
    for v in entries.values():
        recorded_sources[v["source_occurrence_sha256"]].add(v["row_sha256"])
    current_rows={row_digest(r) for r in existing}
    new_rows=[]
    decisions=[]
    pending=[]
    for item in report["results"]:
        cid=item["candidate_sha256"]
        row=item["normalized_preview"]
        source=item.get("source_occurrence_sha256")
        fp=row_digest(row) if row else None
        decision={"candidate_sha256":cid,"status":"held","reasons":list(item["reasons"]),
                  "normalized_preview":row}
        decisions.append(decision)
        if cid in entries:
            # Never reinsert a previously processed ID, even after manual deletion.
            known=entries[cid]
            if fp==known["row_sha256"] and source==known["source_occurrence_sha256"] and not ("conflicting_versions_same_id" in item["reasons"]):
                decision.update(status="previously_processed",reasons=["candidate_already_processed"])
            else:
                decision["reasons"].append("processed_candidate_changed")
            continue
        recoveries=[r for r in active[cid] if "recovery_of" in r["payload"]]
        if recoveries:
            if not retention:
                problem="recovery_requires_retention"
            elif len(active[cid])!=1:
                problem="multiple_active_recovery_versions"
            else:
                problem=recovery_problem(recoveries[0],cid,held_index,attempts,recovery_lookup)
                if problem is None and held_owners[source]-{cid}:
                    problem="recovery_conflicting_held_source"
            if problem:
                decision["reasons"].append(problem)
                continue
            revalidations+=1
        elif cid in held_index or source in held_sources:
            decision["reasons"].append("previously_held_requires_resolution")
            continue
        if item["status"]=="held":
            # Do not ledger uncertain or historical candidates as successfully processed.
            continue
        if not source or not fp:
            decision["reasons"].append("missing_source_occurrence_identity")
            continue
        pending.append((item,decision,cid,row,source,fp))
    # A same-source occurrence with differing rows in the current batch is
    # ambiguous, regardless of candidate ID/name changes. Hold all such rows.
    source_rows=defaultdict(set)
    for _,_,_,_,source,fp in pending:
        source_rows[source].add(fp)
    # Ready rows come first, then duplicates that may reference a new row.
    pending.sort(key=lambda v:(v[0]["status"]!="ready",v[2]))
    for item,decision,cid,row,source,fp in pending:
        if len(source_rows[source])>1:
            decision["reasons"].append("ambiguous_source_occurrence")
            continue
        prior=recorded_sources.get(source,set())
        if prior and fp not in prior:
            decision["reasons"].append("processed_source_occurrence_changed")
            continue
        if fp in recorded_rows:
            status="previously_processed"
            reason="event_fingerprint_already_processed"
        elif fp in current_rows:
            status="duplicate"
            reason="already_in_events_csv_or_planned"
        elif item["status"]=="ready":
            d=reader.parse_existing_date(row["DATE"])
            # Unlike the date-only preview, publication skips already-started
            # same-day events. If there is no reliable time, hold today's row.
            if d==local.date():
                minute=item.get("start_minute_local")
                if minute is None:
                    decision["reasons"].append("same_day_start_unknown")
                    continue
                if minute<=local.hour*60+local.minute:
                    decision["reasons"].append("same_day_start_passed")
                    continue
            new_rows.append(row)
            current_rows.add(fp)
            status="published"
            reason="new_row"
        else:
            # A duplicate-of-another-candidate is only terminal if that row
            # actually exists, is planned, or is already in the ledger.
            decision["reasons"].append("duplicate_target_not_publishable")
            continue
        entries[cid]={"row_sha256":fp,"source_occurrence_sha256":source,"disposition":status}
        recorded_rows.add(fp)
        recorded_sources[source].add(fp)
        decision.update(status="ready_to_append" if status=="published" else status,reasons=[reason])
    if retention:
        # Quarantined records must not become eligible simply because they
        # disappear from the active prefix. Store durable hashes, not payloads.
        sources={x["candidate_sha256"]:x.get("source_occurrence_sha256") for x in report["results"]}
        for decision in decisions:
            if decision["status"]=="held":
                cid=decision["candidate_sha256"]
                held_index.setdefault(cid,[])
                source=sources.get(cid)
                for record in active[cid]:
                    if "recovery_of" in record["payload"]:
                        attempts.setdefault(record["delivery_id"],cid)
                if source and source not in held_index[cid]:
                    held_index[cid].append(source)
                    held_index[cid].sort()
        if held_index:
            result["holds"]=held_index
        if attempts:
            result["held_recoveries"]=attempts
    validate_ledger(result)
    # Deterministic append order, without reordering existing rows.
    new_rows.sort(key=lambda r:(reader.parse_existing_date(r["DATE"]),reader.key(r["STATE"]),reader.key(r["WHERE"]),reader.title_key(r["FOR"])))
    counts=Counter(x["status"] for x in decisions)
    return new_rows,result,{
        "environment":"prod","source_prefix":reader.PREFIXES["approved"],
        "as_of":local.isoformat(),"batch_count":report["batch_count"],
        "received_approved_events":report["received_approved_events"],
        "unique_candidate_ids":report["unique_candidate_ids"],"directory_matches":report["directory_matches"],
        "rejected_batch_count":0,
        "counts":{k:counts[k] for k in ("ready_to_append","duplicate","previously_processed","held")},
        "hold_reasons":dict(Counter(reason for x in decisions if x["status"]=="held" for reason in x["reasons"])),
        "rows_to_append":len(new_rows),"new_ledger_entries":len(entries)-len(ledger["entries"]),
        "new_hold_entries":len(result.get("holds",{}))-len(ledger.get("holds",{})),
        "recovery_revalidations":revalidations,
        "new_held_recoveries":len(result.get("held_recoveries",{}))-len(ledger.get("held_recoveries",{})),
        "decisions":decisions
    }


def append_csv(original:bytes, rows:list[dict]):
    """Preserve original bytes, BOM, row order, and existing quoted values."""
    if not rows:
        return original
    newline="\r\n" if original.splitlines(keepends=True)[0].endswith(b"\r\n") else "\n"
    buf=io.StringIO(newline="")
    writer=csv.DictWriter(buf,fieldnames=reader.EVENT_FIELDS,lineterminator=newline)
    writer.writerows(rows)
    separator=b"" if original.endswith(b"\n") else newline.encode()
    updated=original+separator+buf.getvalue().encode("utf-8")
    # Confirm header and parsed existing rows were preserved exactly.
    def decode(data):
        f=io.StringIO(data.decode("utf-8-sig"),newline="")
        r=csv.DictReader(f)
        if r.fieldnames!=reader.EVENT_FIELDS:
            raise ValueError("Unexpected CSV header")
        return list(r)
    if decode(updated)!=decode(original)+rows:
        raise ValueError("Append changed existing parsed rows")
    return updated


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=("plan","publish"),default="plan")
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--retention",action="store_true",help="Plan or stage quarantine index and archive manifest")
    args=parser.parse_args()
    # Runtime guard complements the workflow's repository/main guard.
    if (os.environ.get("GITHUB_REPOSITORY")!=reader.REPO or
            os.environ.get("GITHUB_REF")!="refs/heads/main" or
            os.environ.get("GITHUB_EVENT_NAME")!="workflow_dispatch"):
        parser.error("Only a PROD main dispatch workflow may run this publisher")
    if args.mode=="publish" and (os.environ.get("PROD_PUBLISH_ENABLED")!="true" or not args.retention):
        parser.error("PROD publish requires explicit enablement and retention")
    output=args.output.resolve()
    if output.is_relative_to(ROOT) or output.suffix!=".json":
        parser.error("Output must be JSON outside the repository")
    try:
        event_path=ROOT/"events.csv"
        ledger_path=ROOT/LEDGER_REL
        # Missing or invalid ledger fails closed; never silently initialize on run.
        ledger=json.loads(ledger_path.read_text(encoding="utf-8"))
        gyms=reader.read_csv(ROOT/"directory.csv",reader.GYM_FIELDS)
        events=reader.read_csv(event_path,reader.EVENT_FIELDS)
        client=reader.r2_client()
        records=list(reader.r2_records("approved",client=client))
        rows,next_ledger,report=plan_import(records,gyms,events,ledger,datetime.now(EASTERN),retention=args.retention,
                                             recovery_lookup=lambda parent,cid: archived_parent(client,parent,cid))
        if args.retention:
            from .retire_inbox import archive_plan
            manifest=archive_plan(records,report["decisions"],next_ledger)
            report["retention_plan"]={kind:sum(task["destination"].startswith(kind+"/") for task in manifest["objects"]) for kind in ("processed","held")}
            if args.mode=="publish":
                manifest_path=output.with_name("any-events-retention-manifest.json")
                manifest_path.write_text(json.dumps(manifest,indent=2)+"\n",encoding="utf-8")

        new_csv=append_csv(event_path.read_bytes(),rows)
        report["mode"]=args.mode
        report["csv_staged"] = False
        report["ledger_staged"] = False
        # Only publish mode may write to working tree; neither path commits.
        if args.mode=="publish":
            if rows:
                event_path.write_bytes(new_csv)
                report["csv_staged"]=True
            if next_ledger!=ledger:
                ledger_path.write_text(json.dumps(next_ledger,sort_keys=True,indent=2)+"\n",encoding="utf-8")
                report["ledger_staged"]=True
        # Report distinguishes plan from an actual successful Git push.
        report["git_push_performed"]=False
        output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
        print(json.dumps({k:v for k,v in report.items() if k!="decisions"},indent=2))
        if args.mode=="plan":
            print("Plan only: no repository files changed or published.")
        else:
            print("Staging complete; publication depends on the guarded Git push step.")
        return 0
    except Exception as e:
        print(f"PROD publisher stopped: {type(e).__name__}; no Git push performed.",file=sys.stderr)
        # Never leak raw SDK exceptions/payloads or credentials.
        return 1


if __name__=="__main__":
    raise SystemExit(main())
