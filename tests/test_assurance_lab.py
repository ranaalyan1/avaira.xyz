import pytest
from trust_network.assurance_lab import SCENARIOS,setup_case,evaluate

@pytest.mark.parametrize("scenario",SCENARIOS)
def test_different_independent_sources(tmp_path,scenario):
    row=setup_case(tmp_path,scenario,1)
    assert row["observed"]==SCENARIOS[scenario],row

def test_strong_baseline_and_adversarial_experiment():
    result=evaluate(2)
    assert result["episodes"]==42
    assert result["expected_matches"]==42
    assert result["false_verified_complete"]==result["false_hold_clean"]==0
    equal=result["equal_source_evidence_comparison"]
    assert equal["avaira_correct"]==equal["direct_correct"]==equal["episodes"]
    assert result["agent_report_false_complete"]>0

def test_separate_processes_portable_case(tmp_path):
    import json, sys, subprocess, time, sqlite3
    from dataclasses import asdict
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
    from trust_network.core import Merchant,payload,sign,digest,public_hex
    from trust_network.reconcile import Anchor
    from trust_network.assurance_lab import records_db
    now=int(time.time()); scope="purchase:filter:qty-2"
    buyer,agent,merchant,order_key,billing_key,receiving_key=(Ed25519PrivateKey.generate() for _ in range(6))
    issuers={"buyer":public_hex(buyer)};merchants={"supplier":public_hex(merchant)}
    m=sign(buyer,payload("mandate",id="m1",issuer="buyer",agent="agent",agent_key=public_hex(agent),
        audience="supplier",scope=scope,currency="USD",max_total=5000,max_order=5000,not_before=now-60,expires=now+120))
    q=sign(agent,payload("request",id="q1",mandate=digest(m["payload"]),agent="agent",audience="supplier",
         scope=scope,currency="USD",amount=5000,issued_at=now))
    order_db=tmp_path/"order.db";s=Merchant(order_db,"supplier",merchant,issuers)
    bundle=s.execute(m,q);oid=bundle["receipt"]["payload"]["order_id"]
    bill_db=tmp_path/"bill.db";recv_db=tmp_path/"recv.db"
    records_db(bill_db,[("bill-1",oid,"settled",5000,"USD")],"billing")
    records_db(recv_db,[("recv-1",oid,"received","filter",2)],"receiving")
    roles=[("order","merchant-db",order_db,order_key),("billing","billing-db",bill_db,billing_key),("receiving","receiving-db",recv_db,receiving_key)]
    anchors={role:asdict(Anchor(name,public_hex(key))) for role,name,_,key in roles}
    def write(name,obj):
        path=tmp_path/name;path.write_text(json.dumps(obj));return path
    trust=write("trust.json",{"issuers":issuers,"merchants":merchants,"anchors":anchors})
    receipt=write("receipt.json",bundle);challenge=tmp_path/"challenge.json"
    def command(*args):
        result=subprocess.run([sys.executable,"-m","trust_network.casefile",*map(str,args)],capture_output=True,text=True,timeout=10)
        assert result.returncode==0,result.stderr
        return result.stdout
    command("challenge","--receipt",receipt,"--trust",trust,"--out",challenge)
    files=[]
    for role,name,db,key in roles:
        cfg=write(role+"-private.json",{"role":role,"source":name,"db":str(db),"private_key":key.private_bytes(Encoding.Raw,PrivateFormat.Raw,NoEncryption()).hex()})
        record=tmp_path/(role+"-obs.json")
        command("observe","--config",cfg,"--challenge",challenge,"--out",record)
        files.extend(["--observation",record])
        # The portable verifier has no source configuration or source DB.
        cfg.unlink();db.unlink()
    result=json.loads(command("verify","--receipt",receipt,"--trust",trust,"--challenge",challenge,*files))
    assert result["verdict"]=="MATCHED_AT_SOURCES" and result["verification_mode"]=="fresh_challenge"
