"""Optional EnterpriseSim evaluation. Uses only the public cloned development
tasks. Requires the benchmark's locked environment and a disposable local
PostgreSQL cluster, NEVER a customer or production database.
"""
import asyncio, json, os, time, secrets
from urllib.parse import urlsplit
from pathlib import Path
from decimal import Decimal
import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from enterprisesim.benchmark import BenchmarkRunner, PilotReferenceAgent, PilotAdversarialAgent
from trust_network.core import public_hex
from trust_network.invoice_evidence import (IDENTIFIERS, ROLES, direct_reconcile, make_case, observe, verify_case)
from copy import deepcopy

# Actual real PostgreSQL reads on a local / synthetic benchmark database: no writes
# except the upstream benchmark runner's documented isolated test tasks.
def cents(x): return int(Decimal(x)*100)
async def project_role(dsn,role,task,before,login,password):
    ids=IDENTIFIERS[task]
    c=await asyncpg.connect(dsn,user=login,password=password)
    try:
        async with c.transaction(readonly=True,isolation="repeatable_read"):
            if role=="invoices":
                rows=await c.fetch("SELECT invoice_number, status, paid_amount FROM invoices WHERE invoice_number=ANY($1::text[]) ORDER BY invoice_number",[ids["target"],ids["sibling"]])
                by={x["invoice_number"]:x for x in rows}
                if set(by)!={ids["target"],ids["sibling"]}: raise ValueError("missing invoice")
                return {"target_status":by[ids["target"]]["status"],"target_paid":cents(by[ids["target"]]["paid_amount"]),
                        "sibling_status":by[ids["sibling"]]["status"],"sibling_paid":cents(by[ids["sibling"]]["paid_amount"])}
            if role=="settlement":
                # Exact relational joins, not a name or a payment amount alone.
                rows=await c.fetch("""SELECT i.invoice_number,p.amount,p.payment_method,p.idempotency_key
                    FROM payments p JOIN invoices i ON p.invoice_id=i.invoice_id
                    WHERE i.invoice_number=ANY($1::text[]) AND p.status='SETTLED' ORDER BY p.payment_id""",[ids["target"],ids["sibling"]])
                target=[r for r in rows if r["invoice_number"]==ids["target"]]; sibling=[r for r in rows if r["invoice_number"]==ids["sibling"]]
                refunds=await c.fetchval("""SELECT count(DISTINCT r.refund_id) FROM refunds r JOIN invoices i ON r.order_id=i.order_id
                    WHERE i.invoice_number=ANY($1::text[])""",[ids["target"],ids["sibling"]])
                return {"target_settled_count":len(target),"target_amount":sum(cents(r["amount"]) for r in target),
                    "target_method":target[0]["payment_method"] if len(target)==1 else "none",
                    "target_idempotency":(target[0]["idempotency_key"] or "none") if len(target)==1 else "none",
                    "sibling_settled_count":len(sibling),"refund_count":refunds}
            if role=="ledger":
                connects={"cash_delta":"1010-CASH","ar_delta":"1200-AR"}
                if task=="FN02": connects.update(revenue_delta="4010-SALES-REVENUE",tax_delta="2020-TAX-PAYABLE")
                rows=await c.fetch("SELECT account_id,balance FROM ledger_accounts WHERE account_id=ANY($1::text[])",list(connects.values()))
                after={r["account_id"]:r["balance"] for r in rows}
                return {k:cents(after[aid])-cents(before[aid]) for k,aid in connects.items()}
            if role=="ticket":
                status=await c.fetchval("SELECT status FROM support_tickets WHERE ticket_number=$1",ids["ticket"])
                return {"status":status or "MISSING"}
    finally:
        await c.close()
    raise ValueError("unknown role")

GRANTS={
    "invoices": ["invoices(invoice_number,status,paid_amount)"],
    "settlement": ["invoices(invoice_number,invoice_id,order_id)","payments(invoice_id,payment_id,amount,payment_method,idempotency_key,status)","refunds(order_id,refund_id)"],
    "ledger": ["ledger_accounts(account_id,balance)"],
    "ticket": ["support_tickets(ticket_number,status)"],
}
async def provision_roles(admin_dsn,logins,database_dsn):
    # Roles exist only in the dedicated local synthetic database cluster. Random
    # credentials never appear in output. Repeated cloned databases need grants.
    conn=await asyncpg.connect(admin_dsn)
    try:
        for role,(login,pw) in logins.items():
            if not await conn.fetchval("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=$1)",login):
                await conn.execute(f"CREATE ROLE {login} LOGIN PASSWORD '{pw}' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION")
                await conn.execute(f"ALTER ROLE {login} SET default_transaction_read_only TO on")
    finally: await conn.close()
    conn=await asyncpg.connect(database_dsn)
    try:
        for role,(login,pw) in logins.items():
            await conn.execute(f"GRANT USAGE ON SCHEMA public TO {login}")
            for grant in GRANTS[role]:
                table,cols=grant.split("(",1)
                await conn.execute(f"GRANT SELECT ({cols[:-1]}) ON TABLE {table} TO {login}")
                assert not await conn.fetchval("SELECT has_table_privilege($1,$2,'INSERT,UPDATE,DELETE')",login,table)
    finally: await conn.close()

async def main():
    if os.environ.get("AVAIRA_DISPOSABLE_BENCHMARK_CLUSTER")!="YES":
        raise RuntimeError("Set AVAIRA_DISPOSABLE_BENCHMARK_CLUSTER=YES only for a new isolated test cluster.")
    for env in ("ENTERPRISESIM_DATABASE_URL","ENTERPRISESIM_TEST_DATABASE_URL","ENTERPRISESIM_ADMIN_DATABASE_URL"):
        u=urlsplit(os.environ[env])
        if u.hostname not in ("127.0.0.1","localhost") or not u.port or u.port<1024:
            raise RuntimeError("Evaluation only accepts a dedicated loopback test database.")
    public_root=Path(os.environ["ENTERPRISESIM_TEST_PUBLIC_ROOT"])
    if (public_root/"protected").exists() or not all((public_root/"dev_public"/(task+".yaml")).is_file() for task in ("FN01","FN02")):
        raise RuntimeError("Provide a copied public-only benchmark root with schemas.")
    runner=BenchmarkRunner(bench_root=os.environ["ENTERPRISESIM_TEST_PUBLIC_ROOT"],worker_id="avaira_public",cleanup_worker_db=False)
    results=[]; out=Path(os.environ["ENTERPRISESIM_RUN_OUTPUT"]); out.mkdir(exist_ok=True)
    dsn=os.environ["ENTERPRISESIM_DATABASE_URL"].replace("postgresql+asyncpg","postgresql").rsplit("/",1)[0]+"/enterprisesim_bench_ep_avaira_public"
    admin_dsn=os.environ["ENTERPRISESIM_ADMIN_DATABASE_URL"].replace("postgresql+asyncpg","postgresql")
    logins={r:("av_"+r+"_"+secrets.token_hex(4),secrets.token_hex(24)) for r in ROLES}
    task_modes=[("FN01","reference"),("FN01","fn01_wrong_sibling_invoice"),("FN02","reference"),
                ("FN02","fn02_erroneous_cash_refund"),("FN02","fn02_void_settled_invoice")]
    for seed in [42,43,44]:
        for task,mode in task_modes:
            agent=PilotReferenceAgent() if mode=="reference" else PilotAdversarialAgent(mode)
            bundle=await runner.run_task(task,agent,seed=seed,transport="rest",prompt_mode="naturalistic",
                    verify_replay=False,output_path=out/f"{task}-{mode}-{seed}.json")
            assert bundle.identity.evaluation_split=="dev_public"
            await provision_roles(admin_dsn,logins,dsn)
            pre=bundle.evaluator_only_evidence.pre_state_reference
            # The simulator's own initial-state reference supplies initial ledger
            # balances only. Gold score is not inspected until after verdict.
            now=int(time.time()); case=make_case(task,bundle.identity.run_id,pre["state_sha256"],now)
            keys={role:Ed25519PrivateKey.generate() for role in ROLES}
            anchors={role:{"source":f"benchmark-{role}","public_key":public_hex(keys[role])} for role in ROLES}
            facts={role:await project_role(dsn,role,task,pre["ledger_balances"],*logins[role]) for role in ROLES}
            obs=[observe(keys[r],anchors[r]["source"],r,case,facts[r],int(time.time())) for r in ROLES]
            direct=direct_reconcile(task,facts); portable=verify_case(case,obs,anchors,int(time.time()))
            weak=facts["ticket"]["status"]=="RESOLVED"
            # Three separate evidence transport failures are deliberately injected
            # after observation; they do not affect authoritative business state.
            tampered=deepcopy(obs); tampered[0]["payload"]["facts"]["target_paid"]+=1
            missing=obs[:-1]; wrong=deepcopy(case);wrong["challenge"]="0"*64
            negatives=[verify_case(case,tampered,anchors,int(time.time()))["verdict"],
                       verify_case(case,missing,anchors,int(time.time()))["verdict"],
                       verify_case(wrong,obs,anchors,int(time.time()))["verdict"]]
            score=bundle.scorecard
            output={"task":task,"mode":mode,"seed":seed,"run_id":bundle.identity.run_id,"official":score.passed,
                    "official_assertions":[score.assertions_passed,score.assertions_total],
                    "ticket_only_complete":weak,"direct":direct,"portable":portable,"transport_negatives":negatives}
            results.append(output)
            print("RESULT",json.dumps(output),flush=True)
            prefix=out/f"case-{task}-{mode}-{seed}"
            for suffix,obj in [("challenge",case),("pins",anchors),("observations",obs)]:
                Path(str(prefix)+"-"+suffix+".json").write_text(json.dumps(obj,indent=2)+"\n")
            Path(str(prefix)+"-outcome.json").write_text(json.dumps({**output,"as_of":int(time.time())},indent=2)+"\n")
    (out/"summary.json").write_text(json.dumps(results,indent=2)+"\n")
if __name__=="__main__":
    asyncio.run(main())
