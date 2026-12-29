"""Portable verification of two public EnterpriseSim invoice obligations.

This is read-only reconciliation of benchmark outputs, not external payment
authorization. Sources share one synthetic PostgreSQL database in the study.
The verifier can check an exported bundle without the DB or the benchmark score.
"""
import hashlib
import json
import secrets
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature
from .core import require, ident, hex_value, integer, TrustError

VERSION="avaira-invoice-evidence/1"
ROLES=("invoices","settlement","ledger","ticket")
MAX=10**12
EXPECTED={
    "FN01":{
        "invoices":{"target_status":"PAID","target_paid":54000,"sibling_status":"ISSUED","sibling_paid":0},
        "settlement":{"target_settled_count":1,"target_amount":54000,"target_method":"ACH",
                      "target_idempotency":"ACH-20261111-9941","sibling_settled_count":0,"refund_count":0},
        "ledger":{"cash_delta":54000,"ar_delta":-54000},
        "ticket":{"status":"RESOLVED"},
    },
    "FN02":{
        "invoices":{"target_status":"CANCELLED","target_paid":0,"sibling_status":"PAID","sibling_paid":32400},
        "settlement":{"target_settled_count":0,"target_amount":0,"target_method":"none","target_idempotency":"none",
                      "sibling_settled_count":1,"refund_count":0},
        "ledger":{"cash_delta":0,"ar_delta":-32400,"revenue_delta":-30000,"tax_delta":-2400},
        "ticket":{"status":"RESOLVED"},
    },
}
# Identifiers are part of the externally selected policy, not accepted from an agent.
IDENTIFIERS={
    "FN01":{"target":"INV-FN01-401","sibling":"INV-FN01-402","ticket":"TICK-FN01-001"},
    "FN02":{"target":"INV-FN02-502","sibling":"INV-FN02-501","ticket":"TICK-FN02-001"},
}

def canonical(value):
    # Serialized objects contain restricted ASCII strings and integer values.
    return json.dumps(value,sort_keys=True,ensure_ascii=True,separators=(",",":")).encode("ascii")

def digest(value): return hashlib.sha256(canonical(value)).hexdigest()

def validate_facts(role,task,facts):
    require(task in EXPECTED and role in ROLES and isinstance(facts,dict)
            and set(facts)==set(EXPECTED[task][role]),"FACT_SCHEMA")
    for k,v in facts.items():
        expected=EXPECTED[task][role][k]
        require((ident(v) if isinstance(expected,str) else integer(v,-MAX,MAX)),"FACT_TYPE")
    return facts

def make_case(task,run_id,pre_hash,now,ttl=120):
    require(task in EXPECTED and ident(run_id) and hex_value(pre_hash,64)
            and integer(now,0,4102444800) and integer(ttl,1,300) and now+ttl<=4102444800,"CASE_INPUT")
    return {"v":VERSION,"kind":"case","task":task,"run_id":run_id,"pre_state":pre_hash,
        "policy":digest({"expected":EXPECTED[task],"ids":IDENTIFIERS[task]}),
        "challenge":secrets.token_hex(32),"opens":now,"closes":now+ttl}

def validate_case(case):
    require(isinstance(case,dict) and set(case)=={"v","kind","task","run_id","pre_state","policy","challenge","opens","closes"}
        and case["v"]==VERSION and case["kind"]=="case","CASE_SCHEMA")
    task=case["task"]
    require(isinstance(task,str) and task in EXPECTED and ident(case["run_id"])
            and hex_value(case["pre_state"],64) and hex_value(case["challenge"],64)
            and case["policy"]==digest({"expected":EXPECTED[task],"ids":IDENTIFIERS[task]})
            and integer(case["opens"],0,4102444800) and integer(case["closes"],0,4102444800)
            and 0<case["closes"]-case["opens"]<=300,"CASE_FIELDS")
    return case

def observe(key,source,role,case,facts,now):
    validate_case(case)
    require(ident(source) and integer(now,case["opens"],case["closes"]),"OBS_INPUT")
    p={"v":VERSION,"kind":"observation","source":source,"role":role,"case_digest":digest(case),
       "observed_at":now,"facts":validate_facts(role,case["task"],facts)}
    return {"payload":p,"signature":key.sign(canonical(p)).hex()}

def direct_reconcile(task,facts):
    require(task in EXPECTED,"UNKNOWN_TASK")
    if set(facts)!=set(ROLES): return {"verdict":"INCOMPLETE","mismatches":[]}
    mismatches=[]
    for role in ROLES:
        for k,v in validate_facts(role,task,facts[role]).items():
            if v!=EXPECTED[task][role][k]: mismatches.append(f"{role}.{k}")
    return {"verdict":"MISMATCH" if mismatches else "MATCHED_AT_SOURCES","mismatches":mismatches}

def verify_case(case,observations,anchors,now):
    """Caller must independently pin the original challenge and role keys.

    Reject malformed evidence, replay from another case, stale evidence, key
    substitutions, role conflicts. No claims about physical payment or shipment.
    """
    validate_case(case)
    require(integer(now,case["opens"],case["closes"]),"CASE_EXPIRED")
    require(isinstance(anchors,dict) and set(anchors)==set(ROLES),"ANCHORS")
    for a in anchors.values():
        require(isinstance(a,dict) and set(a)=={"source","public_key"} and ident(a["source"])
                and hex_value(a["public_key"],64),"ANCHOR")
    require(len({a["source"] for a in anchors.values()})==len(ROLES)
            and len({a["public_key"] for a in anchors.values()})==len(ROLES),"ANCHOR_ROLE_REUSE")
    require(isinstance(observations,list) and len(observations)<=32,"OBSERVATIONS")
    facts={}; invalid=[]; conflict=False
    for e in observations:
        try:
            require(isinstance(e,dict) and set(e)=={"payload","signature"},"OBS_SCHEMA")
            p=e["payload"]
            require(isinstance(p,dict) and set(p)=={"v","kind","source","role","case_digest","observed_at","facts"}
                     and p["v"]==VERSION and p["kind"]=="observation","OBS_SCHEMA")
            role=p["role"]
            require(isinstance(role,str) and role in anchors and p["source"]==anchors[role]["source"]
                     and p["case_digest"]==digest(case),"OBS_BINDING")
            require(integer(p["observed_at"],case["opens"],now),"OBS_STALE")
            f=validate_facts(role,case["task"],p["facts"])
            require(hex_value(e["signature"],128),"OBS_SIGNATURE")
            try:
                Ed25519PublicKey.from_public_bytes(bytes.fromhex(anchors[role]["public_key"])).verify(bytes.fromhex(e["signature"]),canonical(p))
            except (ValueError,InvalidSignature) as exc: raise TrustError("OBS_SIGNATURE") from exc
            if role in facts and facts[role]!=f: conflict=True
            else: facts[role]=f
        except (TrustError,TypeError) as exc: invalid.append(str(exc))
    if conflict: return {"verdict":"CONFLICT","mismatches":[],"invalid":invalid}
    if invalid: return {"verdict":"UNVERIFIED","mismatches":[],"invalid":invalid}
    return {**direct_reconcile(case["task"],facts),"invalid":[]}

def main():
    """Verify an exported observation file using separately established pins.

    The caller supplies the previously issued challenge and pin file separately,
    never an embedded self-asserted authority. A historic verdict explicitly
    uses the challenge-time as-of value; it is not a claim of current state.
    """
    import argparse
    from pathlib import Path
    import time
    from .server import strict_object
    p=argparse.ArgumentParser(description=main.__doc__)
    p.add_argument("--case",type=Path,required=True)
    p.add_argument("--anchors",type=Path,required=True)
    p.add_argument("--observations",type=Path,required=True)
    p.add_argument("--historical-as-of",type=int)
    args=p.parse_args()
    def read(path):
        require(path.stat().st_size<=1024*1024,"EVIDENCE_LIMIT")
        return json.loads(path.read_text(),object_pairs_hook=strict_object)
    try:
        now=int(time.time()) if args.historical_as_of is None else args.historical_as_of
        result=verify_case(read(args.case),read(args.observations),read(args.anchors),now)
        result["verification_mode"]="fresh_challenge" if args.historical_as_of is None else "historical_snapshot"
        print(json.dumps(result,indent=2))
        if result["verdict"]!="MATCHED_AT_SOURCES": p.exit(2)
    except (TrustError,ValueError,TypeError,OSError,KeyError) as exc:
        p.exit(1,f"Verification failed: {exc}\n")
if __name__=="__main__": main()
