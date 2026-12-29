"""Reproducible local, independent-source experiment, not a live integration.

Creates separate merchant, billing and receiving DBs; agents cannot supply
observations. Tests concrete mismatch and transport evidence faults. Benchmark
compares against a deliberately strong conventional authenticated-read baseline.
"""
import argparse
from collections import Counter
import copy
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import time
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from .core import Merchant, payload, sign, digest, public_hex
from .reconcile import SourceReader, new_challenge, reconcile, classify_facts, signed_obs

SCENARIOS = {
    "clean": "MATCHED_AT_SOURCES",
    "out_of_order": "MATCHED_AT_SOURCES",
    "identical_retry": "MATCHED_AT_SOURCES",
    "billing_absent": "DELIVERED_PAYMENT_UNCONFIRMED",
    "receiving_absent": "PAID_DELIVERY_UNCONFIRMED",
    "billing_pending": "DELIVERED_PAYMENT_UNCONFIRMED",
    "receiving_pending": "PAID_DELIVERY_UNCONFIRMED",
    "both_absent": "OUTCOME_PENDING",
    "reversed": "SETTLEMENT_REVERSED",
    "duplicate_debit": "DUPLICATE_OR_CONFLICT",
    "wrong_amount": "SOURCE_CONFLICT",
    "wrong_currency": "SOURCE_CONFLICT",
    "wrong_scope": "SOURCE_CONFLICT",
    "wrong_quantity": "SOURCE_CONFLICT",
    "order_deleted": "ORDER_UNCONFIRMED",
    "missing_snapshot": "EVIDENCE_INCOMPLETE",
    "forged_snapshot": "UNVERIFIED_EVIDENCE",
    "stale_snapshot": "UNVERIFIED_EVIDENCE",
    "wrong_challenge": "UNVERIFIED_EVIDENCE",
    "role_swap": "UNVERIFIED_EVIDENCE",
    "authentic_conflict": "CONFLICTING_AUTHENTIC_EVIDENCE",
}
TRANSPORT = {"missing_snapshot","forged_snapshot","stale_snapshot","wrong_challenge","role_swap","authentic_conflict"}
CLEAN = {"clean","out_of_order","identical_retry"}

def records_db(path,records,role):
    with sqlite3.connect(path) as db:
        fields="amount INTEGER,currency TEXT" if role=="billing" else "sku TEXT,quantity INTEGER"
        db.execute("CREATE TABLE records(record_id TEXT PRIMARY KEY,order_id TEXT,state TEXT,"+fields+")")
        db.executemany("INSERT INTO records VALUES (?,?,?,?,?)",records)

def setup_case(path,scenario,seed):
    rng=random.Random(seed)
    now=1798538400
    buyer,agent,merchant,order_key,bill_key,recv_key=(Ed25519PrivateKey.generate() for _ in range(6))
    issuers,merchants={"buyer":public_hex(buyer)},{"supplier":public_hex(merchant)}
    amount=rng.randint(100,50000)
    currency="USD"; qty=rng.randint(1,10); scope=f"purchase:filter:qty-{qty}"
    m=sign(buyer,payload("mandate",id=f"m-{seed}",issuer="buyer",agent="agent",agent_key=public_hex(agent),
        audience="supplier",scope=scope,currency=currency,max_total=amount,max_order=amount,not_before=now-30,expires=now+120))
    q=sign(agent,payload("request",id=f"q-{seed}",mandate=digest(m["payload"]),agent="agent",
        audience="supplier",scope=scope,currency=currency,amount=amount,issued_at=now))
    merchant_path=path/"orders.db"; service=Merchant(merchant_path,"supplier",merchant,issuers,clock=lambda:now)
    bundle=service.execute(m,q); order=bundle["receipt"]["payload"]["order_id"]
    if scenario=="order_deleted":
        with sqlite3.connect(merchant_path) as db: db.execute("DELETE FROM orders WHERE id=?",(order,))
    bill_state={"billing_pending":"pending","reversed":"reversed"}.get(scenario,"settled")
    recv_state="pending" if scenario=="receiving_pending" else "received"
    bill=[("bill-1",order,bill_state,amount+1 if scenario=="wrong_amount" else amount,
        "EUR" if scenario=="wrong_currency" else currency)]
    recv=[("receive-1",order,recv_state,"other" if scenario=="wrong_scope" else "filter",qty+1 if scenario=="wrong_quantity" else qty)]
    if scenario in {"billing_absent","both_absent"}: bill=[]
    if scenario in {"receiving_absent","both_absent"}: recv=[]
    if scenario=="duplicate_debit": bill.append(("bill-2",order,"settled",amount,currency))
    records_db(path/"billing.db",bill,"billing");records_db(path/"receiving.db",recv,"receiving")
    challenge=new_challenge(bundle,issuers,merchants,now+1,ttl=60)
    readers=[SourceReader("order","merchant-db",merchant_path,order_key,lambda:now+2),
        SourceReader("billing","billing-ledger",path/"billing.db",bill_key,lambda:now+2),
        SourceReader("receiving","buyer-receiving",path/"receiving.db",recv_key,lambda:now+2)]
    anchors={r.role:r.anchor for r in readers}
    observations=[r.observe(challenge) for r in readers]
    # The direct conventional baseline gets the same semantic facts, via
    # authenticated access to all three adapters, before evidence transport.
    direct=classify_facts({e["observation"]["role"]:e["observation"] for e in observations},
                          {"amount":amount,"currency":currency,"scope":scope})
    if scenario=="out_of_order": observations.reverse()
    if scenario=="identical_retry": observations.append(copy.deepcopy(observations[1]))
    if scenario=="missing_snapshot": observations.pop()
    if scenario=="forged_snapshot": observations[1]["observation"]["amount"]+=1
    if scenario=="stale_snapshot":
        p={**observations[1]["observation"],"observed_at":now-1}
        observations[1]=signed_obs(bill_key,p)
    if scenario=="wrong_challenge":
        p={**observations[1]["observation"],"challenge":"0"*64}
        observations[1]=signed_obs(bill_key,p)
    if scenario=="role_swap":
        observations[1]=signed_obs(order_key,observations[1]["observation"])
    if scenario=="authentic_conflict":
        p={**observations[1]["observation"],"state":"reversed"}
        observations.append(signed_obs(bill_key,p))
    started=time.perf_counter_ns()
    verdict=reconcile(bundle,challenge,observations,issuers,merchants,anchors,now+3)
    elapsed=time.perf_counter_ns()-started
    return {"scenario":scenario,"seed":seed,"expected":SCENARIOS[scenario],
        "observed":verdict["verdict"],"direct_baseline":direct,"agent_report":"MATCHED_AT_SOURCES",
        "receipt_only":"MATCHED_AT_SOURCES","verify_ms":round(elapsed/1e6,4),
        "source_roles":verdict["observed_roles"],"reasons":verdict["rejected"]}

def evaluate(repetitions=10):
    rows=[]
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(repetitions):
            for j,scenario in enumerate(SCENARIOS):
                path=Path(tmp)/f"{i}-{j}";path.mkdir()
                rows.append(setup_case(path,scenario,i*100+j))
    def false_complete(which):
        return sum(r["expected"]!="MATCHED_AT_SOURCES" and r[which]=="MATCHED_AT_SOURCES" for r in rows)
    # Direct baseline legitimately verifies underlying source state on transport
    # faults: it has live credentials; external verifier must abstain if evidence
    # unavailable. Do not count this as a conventional detection failure.
    source_cases=[r for r in rows if r["scenario"] not in TRANSPORT]
    durations=sorted(r["verify_ms"] for r in rows)
    return {"scope":"Synthetic stores, independently generated local keys, no live payments or service delivery. Not a market or model benchmark.",
        "episodes":len(rows),"scenarios":len(SCENARIOS),"expected_matches":sum(r["observed"]==r["expected"] for r in rows),
        "false_verified_complete":false_complete("observed"),
        "agent_report_false_complete":false_complete("agent_report"),
        "receipt_only_false_complete":false_complete("receipt_only"),
        "clean_cases":sum(r["scenario"] in CLEAN for r in rows),
        "false_hold_clean":sum(r["scenario"] in CLEAN and r["observed"]!="MATCHED_AT_SOURCES" for r in rows),
        "equal_source_evidence_comparison":{"episodes":len(source_cases),
            "direct_correct":sum(r["direct_baseline"]==r["expected"] for r in source_cases),
            "avaira_correct":sum(r["observed"]==r["expected"] for r in source_cases)},
        "transport_fault_cases":len(rows)-len(source_cases),
        "local_verifier_ms_p50":durations[len(durations)//2],"local_verifier_ms_p95":durations[min(len(durations)-1,int(len(durations)*.95))],
        "counts":dict(Counter(r["observed"] for r in rows)),"rows":rows}

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--repetitions",type=int,default=10);p.add_argument("--output",type=Path)
    args=p.parse_args()
    if not 1<=args.repetitions<=100: p.error("repetitions must be 1–100")
    result=evaluate(args.repetitions)
    if args.output: args.output.write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps({k:v for k,v in result.items() if k!="rows"},indent=2))
