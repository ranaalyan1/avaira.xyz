import copy
import sqlite3
from concurrent.futures import ThreadPoolExecutor
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from trust_network.core import *

@pytest.fixture
def setup(tmp_path):
    buyer, agent, supplier = (Ed25519PrivateKey.generate() for _ in range(3))
    issuers, merchants = {"buyer":public_hex(buyer)}, {"supplier":public_hex(supplier)}
    clock = [1000]
    path = tmp_path/"merchant.db"
    service = Merchant(path,"supplier",supplier,issuers,lambda:clock[0])
    m = sign(buyer,payload("mandate",id="m1",issuer="buyer",agent="agent",agent_key=public_hex(agent),
        audience="supplier",scope="purchase:part",currency="USD",max_total=100,max_order=60,not_before=900,expires=1100))
    def request(id="q1", amount=40, **kw):
        p = payload("request",id=id,mandate=digest(m["payload"]),agent="agent",
            audience="supplier",scope="purchase:part",currency="USD",amount=amount,issued_at=1000)
        p.update(kw)
        return sign(agent,p)
    return service,m,request,issuers,merchants,clock,path,buyer,supplier

def test_accept_and_verify(setup):
    s,m,q,issuers,merchants,_,path,*_=setup
    bundle=s.execute(m,q())
    r=verify_bundle(bundle,issuers,merchants)
    assert r["decision"]=="accepted" and r["total"]==40
    with sqlite3.connect(path) as db: assert db.execute("SELECT SUM(amount) FROM orders").fetchone()==(40,)

def test_atomic_concurrent_spend(setup):
    s,m,q,issuers,merchants,_,path,*_=setup
    with ThreadPoolExecutor(max_workers=12) as pool:
        bundles=list(pool.map(lambda i:s.execute(m,q(f"q{i}",40)),range(30)))
    receipts=[verify_bundle(b,issuers,merchants) for b in bundles]
    assert sum(r["decision"]=="accepted" for r in receipts)==2
    assert sum(r["reason"]=="BUDGET_EXHAUSTED" for r in receipts)==28
    with sqlite3.connect(path) as db: assert db.execute("SELECT count(*),sum(amount) FROM orders").fetchone()==(2,80)

def test_persistent_retry_and_conflict(setup):
    s,m,q,issuers,merchants,clock,path,_,supplier=setup
    first=s.execute(m,q())
    reloaded=Merchant(path,"supplier",supplier,issuers,lambda:clock[0])
    assert reloaded.execute(m,q())==first
    with pytest.raises(TrustError,match="IDEMPOTENCY_CONFLICT"): reloaded.execute(m,q(amount=41))

@pytest.mark.parametrize("override,reason", [({"scope":"purchase:other"},"SCOPE_MISMATCH"),({"currency":"EUR"},"SCOPE_MISMATCH"),({"amount":61},"ORDER_LIMIT"),({"issued_at":899},"OUTSIDE_WINDOW"),({"issued_at":1001},"OUTSIDE_WINDOW")])
def test_signed_policy_refusals(setup,override,reason):
    s,m,q,issuers,merchants,*_=setup
    result=verify_bundle(s.execute(m,q(**override)),issuers,merchants)
    assert result["decision"]=="refused" and result["reason"]==reason and result["total"]==0

def test_expiry_and_revocation(setup):
    s,m,q,issuers,merchants,clock,*_=setup
    clock[0]=1100
    assert verify_bundle(s.execute(m,q()),issuers,merchants)["reason"]=="OUTSIDE_WINDOW"
    clock[0]=1000
    s.revoke("buyer","m1")
    assert verify_bundle(s.execute(m,q("q2")),issuers,merchants)["reason"]=="REVOKED"

@pytest.mark.parametrize("which,field,value",[("mandate","max_total",1000),("request","amount",10),("receipt","total",50),("receipt","decision","refused")])
def test_tampering(setup,which,field,value):
    s,m,q,issuers,merchants,*_=setup
    bundle=s.execute(m,q())
    bundle[which]["payload"][field]=value
    with pytest.raises(TrustError):verify_bundle(bundle,issuers,merchants)

def test_pinned_trust_and_audience(setup):
    s,m,q,issuers,merchants,*_=setup
    with pytest.raises(TrustError,match="WRONG_AUDIENCE"):s.execute(m,q(audience="other"))
    bundle=s.execute(m,q())
    with pytest.raises(TrustError,match="UNKNOWN_ISSUER"):verify_bundle(bundle,{},merchants)
    with pytest.raises(TrustError,match="UNKNOWN_MERCHANT"):verify_bundle(bundle,issuers,{})
    with pytest.raises(TrustError,match="INVALID_SIGNATURE"):verify_bundle(bundle,issuers,{"supplier":public_hex(Ed25519PrivateKey.generate())})

def test_issuer_id_conflict_and_forged_agent(setup):
    s,m,q,issuers,merchants,clock,path,buyer,_=setup
    s.execute(m,q())
    evil=Ed25519PrivateKey.generate()
    forged=sign(evil,q("q2")["payload"])
    with pytest.raises(TrustError,match="INVALID_SIGNATURE"):s.execute(m,forged)
    changed=sign(buyer,{**m["payload"],"max_total":1000,"agent_key":public_hex(evil)})
    request=sign(evil,{**q("q2")["payload"],"mandate":digest(changed["payload"])})
    with pytest.raises(TrustError,match="MANDATE_ID_CONFLICT"):s.execute(changed,request)

def test_malformed_numeric_and_schema(setup):
    s,m,q,*_=setup
    for amount in [-1,0,True,1.5,MAX+1]:
        with pytest.raises(TrustError):q(amount=amount)
    with pytest.raises(TrustError):q(extra="unrecognized")

def test_http_entrypoint(setup):
    from trust_network.server import create_server
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError
    import json
    import threading
    s,m,q,issuers,merchants,*_=setup
    with create_server(s,("127.0.0.1",0)) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        url=f"http://127.0.0.1:{server.server_port}/v1/orders"
        try:
            body=json.dumps({"mandate":m,"request":q()}).encode()
            def send(data):
                return urlopen(Request(url,data=data,headers={"Content-Type":"application/json"}),timeout=5)
            with send(body) as response: bundle=json.load(response)
            assert verify_bundle(bundle,issuers,merchants)["decision"]=="accepted"
            with send(body) as response: assert json.load(response)==bundle
            with pytest.raises(HTTPError) as exc: send(b'{"mandate":{},"mandate":{},"request":{}}')
            assert exc.value.code==400
        finally:
            server.shutdown(); thread.join()

def test_database_identity_binding(setup):
    s,m,q,issuers,merchants,clock,path,*_=setup
    s.execute(m,q())
    with pytest.raises(TrustError,match="MERCHANT_DB_IDENTITY_MISMATCH"):
        Merchant(path,"supplier",Ed25519PrivateKey.generate(),issuers,clock=lambda:clock[0])
