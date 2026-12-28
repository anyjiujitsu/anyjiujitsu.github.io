"""Read-only validation of explicit, single-candidate PROD held recovery."""
from __future__ import annotations

import json
from datetime import timedelta

from . import inspect_inbox as reader

MAX_PARENT_COPIES=25


def archived_parent(client, parent, candidate_hash):
    """Read only the exact prior held prefix. Fail closed on inconsistency.
    Old held deliveries may predate status receipts.
    """
    from .retire_inbox import canonical_hash, get_bytes
    if not reader.HASH.fullmatch(parent) or not reader.HASH.fullmatch(candidate_hash):
        raise ValueError("Invalid recovery identifiers")
    receipt_raw=get_bytes(client,f"status/v2/{parent}.json")
    if receipt_raw is not None:
        receipt=json.loads(receipt_raw)
        if (receipt.get("schema")!=1 or receipt.get("environment")!="prod"
                or receipt.get("delivery_id")!=parent):
            raise ValueError("Invalid parent receipt")
        if receipt.get("candidates",{}).get(candidate_hash,{}).get("state")!="held":
            return []
    prefix=f"held/v2/{parent}/"
    records=[]
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=reader.BUCKET,Prefix=prefix):
        for obj in page.get("Contents",[]):
            key=obj["Key"]
            sig=key[len(prefix):-5]
            if not key.startswith(prefix) or not key.endswith(".json") or not reader.HASH.fullmatch(sig):
                raise ValueError("Invalid held archive key")
            if len(records)>=MAX_PARENT_COPIES:
                raise ValueError("Too many copies of prior delivery")
            raw=get_bytes(client,key)
            if raw is None:
                raise ValueError("Missing held archive")
            record=json.loads(raw)
            if canonical_hash(record)!=sig:
                raise ValueError("Held archive checksum mismatch")
            reader.validate_batch(record,f"approved/v2/{parent}.json","approved")
            records.append(record)
    return records


def recovery_problem(record, cid, held_index, attempts, lookup):
    """Return a safe reason code, or None for a valid authorization to
    *revalidate*. Never grants permission to bypass normalization or dedupe.
    """
    delivery=record["delivery_id"]
    parent=record["payload"]["recovery_of"]
    event=record["payload"]["events"][0]
    if delivery in attempts:
        return "recovery_already_attempted_reapprove"
    if cid not in held_index or lookup is None:
        return "recovery_requires_archived_hold"
    previous=lookup(parent,cid)
    if not previous:
        return "recovery_requires_archived_hold"
    approved=reader.timestamp(event.get("approved_at"))
    received=reader.timestamp(record.get("received_at"))
    # Five minutes of client/server clock skew permitted for the new receipt.
    if approved is None or received is None or approved>received+timedelta(minutes=5):
        return "recovery_requires_new_approval"
    for old in previous:
        old_events=reader.validate_batch(old,f"approved/v2/{parent}.json","approved")
        matching=[e for e in old_events if e["candidate_id"]==event["candidate_id"] and e["source_url"]==event["source_url"]]
        if len(matching)!=1:
            return "recovery_requires_archived_hold"
        old_received=reader.timestamp(old.get("received_at"))
        old_approved=reader.timestamp(matching[0].get("approved_at"))
        if old_received is None or approved<=old_received or (old_approved is not None and approved<=old_approved):
            return "recovery_requires_new_approval"
    return None
