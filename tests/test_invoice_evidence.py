from copy import deepcopy
import json
import subprocess
import sys
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest
from trust_network.core import public_hex, TrustError
from trust_network.invoice_evidence import *

@pytest.fixture
def sample():
    case=make_case("FN01","research-run","a"*64,1000)
    keys={r:Ed25519PrivateKey.generate() for r in ROLES}
    anchors={r:{"source":"source-"+r,"public_key":public_hex(keys[r])} for r in ROLES}
    obs=[observe(keys[r],anchors[r]["source"],r,case,deepcopy(EXPECTED["FN01"][r]),1001) for r in ROLES]
    return case,keys,anchors,obs

def test_matches_reordering_retry(sample):
    c,k,a,o=sample
    assert verify_case(c,o[::-1]+[o[0]],a,1001)["verdict"]=="MATCHED_AT_SOURCES"

def test_signed_wrong_invoice(sample):
    c,k,a,o=sample
    wrong={**EXPECTED["FN01"]["invoices"],"sibling_paid":32400}
    o[0]=observe(k["invoices"],a["invoices"]["source"],"invoices",c,wrong,1001)
    assert verify_case(c,o,a,1001)["mismatches"]==["invoices.sibling_paid"]

def test_conflicting_authentic(sample):
    c,k,a,o=sample
    wrong={**EXPECTED["FN01"]["invoices"],"target_paid":0}
    o.append(observe(k["invoices"],a["invoices"]["source"],"invoices",c,wrong,1001))
    assert verify_case(c,o,a,1001)["verdict"]=="CONFLICT"

@pytest.mark.parametrize("fault",["tamper","wrong_challenge","wrong_key","source_substitution"])
def test_unverified(sample,fault):
    c,k,a,o=sample
    if fault=="tamper": o[0]["payload"]["facts"]["target_paid"]=0
    if fault=="wrong_challenge": c["challenge"]="0"*64
    if fault=="wrong_key": a["invoices"]["public_key"]=public_hex(Ed25519PrivateKey.generate())
    if fault=="source_substitution": a["invoices"]["source"]="untrusted-source"
    assert verify_case(c,o,a,1001)["verdict"]=="UNVERIFIED"

def test_stale_incomplete_and_missing_role(sample):
    c,k,a,o=sample
    assert verify_case(c,o[:-1],a,1001)["verdict"]=="INCOMPLETE"
    with pytest.raises(TrustError,match="CASE_EXPIRED"): verify_case(c,o,a,1300)
    with pytest.raises(TrustError,match="ANCHORS"): verify_case(c,o,{},1001)

def test_bad_policy_and_anchor_alias(sample):
    c,k,a,o=sample
    a["ticket"]["public_key"]=a["ledger"]["public_key"]
    with pytest.raises(TrustError,match="ANCHOR_ROLE_REUSE"): verify_case(c,o,a,1001)
    c["policy"]="1"*64
    with pytest.raises(TrustError,match="CASE_FIELDS"): verify_case(c,o,a,1001)

def test_evidence_only_cli(tmp_path,sample):
    c,k,a,o=sample
    for n,v in [("challenge",c),("pins",a),("observations",o)]:
        (tmp_path/n).write_text(json.dumps(v))
    cmd=[sys.executable,"-m","trust_network.invoice_evidence","--case",str(tmp_path/"challenge"),
         "--anchors",str(tmp_path/"pins"),"--observations",str(tmp_path/"observations"),"--historical-as-of","1001"]
    r=subprocess.run(cmd,capture_output=True,text=True)
    assert r.returncode==0 and json.loads(r.stdout)["verification_mode"]=="historical_snapshot"
    o[0]["payload"]["facts"]["target_paid"]+=1
    (tmp_path/"observations").write_text(json.dumps(o));r=subprocess.run(cmd,capture_output=True,text=True)
    assert r.returncode==2 and json.loads(r.stdout)["verdict"]=="UNVERIFIED"

def test_external_benchmark_portable_examples():
    from pathlib import Path
    examples=json.loads((Path(__file__).parents[1]/"trust_network/research/enterprise-examples.json").read_text())
    for specimen in examples["samples"].values():
        verdict=verify_case(specimen["challenge"],specimen["observations"],specimen["pins"],specimen["outcome"]["as_of"])
        assert verdict==specimen["outcome"]["portable"]
