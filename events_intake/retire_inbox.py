"""PROD-only post-commit archival. Copy, verify, then remove the exact pending object."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from . import inspect_inbox as reader

ROOT=Path(__file__).resolve().parents[1]
KEY=re.compile(r"approved/v2/([a-f0-9]{64})\.json")
TERMINAL={"ready_to_append","duplicate","previously_processed"}


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


ledger_hash=canonical_hash


def destination(key, signature, kind):
    match=KEY.fullmatch(key)
    if not match or not reader.HASH.fullmatch(signature) or kind not in {"processed","held"}:
        raise ValueError("Invalid archive identifier")
    return f"{kind}/v2/{match[1]}/{signature}.json"


def archive_plan(records, decisions, ledger):
    status={x["candidate_sha256"]:x["status"] for x in decisions}
    tasks=[]
    for key,record in records:
        events=reader.validate_batch(record,key,"approved")
        ids=[reader.digest(e["candidate_id"]) for e in events]
        # A mixed batch is held in full if even one occurrence remains held.
        processed=all(status.get(cid) in TERMINAL and cid in ledger["entries"] for cid in ids)
        if not processed and any(status.get(cid) not in TERMINAL and cid not in ledger.get("holds",{}) for cid in ids):
            raise ValueError("No durable hold marker")
        sig=canonical_hash(record)
        tasks.append({"key":key,"sha256":sig,"destination":destination(key,sig,"processed" if processed else "held"),
                      "candidate_ids":ids,"held_ids":[cid for cid in ids if status.get(cid) not in TERMINAL]})
    return {"environment":"prod","ledger_sha256":ledger_hash(ledger),"objects":tasks}


def validate_manifest(manifest, committed_ledger):
    from .publish_inbox import validate_ledger
    validate_ledger(committed_ledger)
    if (manifest.get("environment")!="prod" or manifest.get("ledger_sha256")!=ledger_hash(committed_ledger)
            or not isinstance(manifest.get("objects"),list) or len(manifest["objects"])>reader.MAX_BATCHES):
        raise ValueError("Manifest does not match committed PROD ledger")
    seen=set()
    for task in manifest["objects"]:
        key,sig,dest=task["key"],task["sha256"],task["destination"]
        ids,held=task["candidate_ids"],task["held_ids"]
        if key in seen or not isinstance(ids,list) or not isinstance(held,list) or not set(held)<=set(ids):
            raise ValueError("Invalid manifest entry")
        seen.add(key)
        kind="held" if held else "processed"
        if dest!=destination(key,sig,kind) or any(not reader.HASH.fullmatch(cid) for cid in ids):
            raise ValueError("Unsafe archive destination")
        if any(cid not in committed_ledger["entries"] for cid in ids if cid not in held):
            raise ValueError("Uncommitted terminal candidate")
        if any(cid not in committed_ledger.get("holds",{}) for cid in held):
            raise ValueError("Uncommitted hold")


def error_code(exc):
    return str(getattr(exc,"response",{}).get("Error",{}).get("Code",""))


def get_bytes(client,key):
    try:
        obj=client.get_object(Bucket=reader.BUCKET,Key=key)
    except Exception as exc:
        if error_code(exc) in {"NoSuchKey","404","NotFound"}:
            return None
        raise
    body=obj["Body"]
    try:
        data=body.read(reader.MAX_OBJECT_BYTES+1)
    finally:
        body.close()
    if len(data)>reader.MAX_OBJECT_BYTES:
        raise ValueError("Archive object too large")
    return data


def archive_one(client,task,*,write_status=None):
    key,dest=task["key"],task["destination"]
    data=get_bytes(client,key)
    if data is None:
        # Retry after deletion is safe only if the matching copy exists.
        archived=get_bytes(client,dest)
        if archived is None or canonical_hash(json.loads(archived))!=task["sha256"]:
            raise ValueError("Source missing without verified archive")
        if write_status is not None:
            write_status(key,json.loads(archived))
        return "already_archived"
    record=json.loads(data)
    events=reader.validate_batch(record,key,"approved")
    if canonical_hash(record)!=task["sha256"] or [reader.digest(e["candidate_id"]) for e in events]!=task["candidate_ids"]:
        raise ValueError("Pending object changed since plan")
    try:
        client.put_object(Bucket=reader.BUCKET,Key=dest,Body=data,ContentType="application/json",IfNoneMatch="*")
    except Exception as exc:
        if error_code(exc) not in {"412","PreconditionFailed","ConditionalRequestConflict","409"}:
            raise
    if get_bytes(client,dest)!=data:
        raise ValueError("Archive copy failed byte comparison")
    # A verified publication receipt must survive the handoff file. Do not
    # remove the active object if the receipt cannot be durably written.
    if write_status is not None:
        write_status(key,record)
    # Intake uses immutable, conditionally created keys; no dashboard or
    # other clients may overwrite these keys. Recheck before deletion.
    if get_bytes(client,key)!=data:
        raise ValueError("Pending source changed before deletion")
    client.delete_object(Bucket=reader.BUCKET,Key=key)
    return "held" if dest.startswith("held/") else "processed"


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--manifest",type=Path,required=True)
    parser.add_argument("--report",type=Path,required=True)
    args=parser.parse_args()
    if (os.environ.get("GITHUB_REPOSITORY")!=reader.REPO or os.environ.get("GITHUB_REF")!="refs/heads/main"
        or os.environ.get("GITHUB_EVENT_NAME")!="workflow_dispatch"):
        parser.error("PROD main only")
    if os.environ.get("PROD_PUBLISH_ENABLED")!="true":
        parser.error("PROD retention requires explicit publication enablement")
    try:
        report=json.loads(args.report.read_text())
        if report.get("mode")!="publish" or ((report.get("csv_staged") or report.get("ledger_staged")) and not report.get("git_push_performed")):
            raise ValueError("Git publication not confirmed")
        if subprocess.check_output(["git","status","--porcelain"],cwd=ROOT).strip():
            raise ValueError("Working tree is not clean")
        committed=json.loads(subprocess.check_output(["git","show","HEAD:.github/events-import-ledger.json"],cwd=ROOT))
        manifest=json.loads(args.manifest.read_text())
        validate_manifest(manifest,committed)
        account=os.environ["EVENTS_R2_ACCOUNT_ID"]
        if not re.fullmatch(r"[a-f0-9]{32}",account):
            raise ValueError("Invalid account")
        import boto3
        from botocore.config import Config
        client=boto3.client("s3",endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
            region_name="auto",aws_access_key_id=os.environ["EVENTS_R2_ARCHIVE_ACCESS_KEY_ID"],
            aws_secret_access_key=os.environ["EVENTS_R2_ARCHIVE_SECRET_ACCESS_KEY"],
            config=Config(signature_version="s3v4",connect_timeout=10,read_timeout=30,retries={"max_attempts":3,"mode":"standard"}))
        from .publication_status import build_receipt, store_receipt
        rows=reader.read_csv(ROOT/"events.csv",reader.EVENT_FIELDS)
        gyms=reader.read_csv(ROOT/"directory.csv",reader.GYM_FIELDS)
        status_counts={"created":0,"existing":0}
        def write_status(key,record):
            receipt=build_receipt(key,record,report,committed,rows,gyms)
            created=store_receipt(client,receipt)
            status_counts["created" if created else "existing"]+=1
        counts={"processed":0,"held":0,"already_archived":0,"failed":0}
        for task in manifest["objects"]:
            try:
                counts[archive_one(client,task,write_status=write_status)]+=1
            except Exception:
                counts["failed"]+=1
        report["retention_result"]=counts
        report["publication_receipts"]=status_counts
        args.report.write_text(json.dumps(report,indent=2)+"\n")
        print(json.dumps({"retention_result":counts,"publication_receipts":status_counts}))
        return int(counts["failed"]>0)
    except Exception as exc:
        print("PROD retention stopped: "+type(exc).__name__+"; inspect the committed ledger and R2 before retrying.")
        return 1


if __name__=="__main__":
    raise SystemExit(main())
