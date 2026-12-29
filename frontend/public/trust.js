const by = id => document.getElementById(id);
const enc = new TextEncoder();
const canonical = payload => enc.encode(JSON.stringify(Object.fromEntries(Object.keys(payload).sort().map(k => [k,payload[k]]))));
const bytes = hex => {
  if (typeof hex !== "string" || hex.length % 2 || !/^[0-9a-f]+$/.test(hex)) throw Error("Malformed hex");
  return Uint8Array.from(hex.match(/../g), v => parseInt(v,16));
};
const sha = async p => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", canonical(p))), v => v.toString(16).padStart(2,"0")).join("");
const fields = {
  mandate: "v kind id issuer agent agent_key audience scope currency max_total max_order not_before expires",
  request: "v kind id mandate agent audience scope currency amount issued_at",
  receipt: "v kind issuer mandate request request_id decision reason amount currency total at order_id"
};
const id = v => typeof v === "string" && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(v);
function schema(p,kind) {
  if (!p || typeof p !== "object" || Array.isArray(p) || Object.keys(p).sort().join(" ") !== fields[kind].split(" ").sort().join(" ")) throw Error("Unexpected schema");
  for (const [k,v] of Object.entries(p)) {
    if(k==="v" || k==="kind")continue;
    if(["amount","total","max_order","max_total","at","issued_at","expires","not_before"].includes(k)) {
      const hi = ["at","issued_at","expires","not_before"].includes(k) ? 4102444800 : 1e12;
      if(!Number.isSafeInteger(v)||v<0||v>hi)throw Error("Invalid integer");
    } else if(["agent_key","mandate","request"].includes(k)) {
      if(typeof v!=="string"||!/^[0-9a-f]{64}$/.test(v))throw Error("Invalid digest or key");
    } else if(k==="currency") {if(typeof v!=="string"||!/^[A-Z]{3}$/.test(v))throw Error("Invalid currency");}
    else if(!id(v))throw Error("Invalid identifier");
  }
  if(kind==="mandate"&&!(p.max_order>0&&p.max_order<=p.max_total&&p.not_before<p.expires&&p.issuer!==p.audience))throw Error("Invalid mandate");
  if(kind==="request"&&p.amount<=0)throw Error("Invalid request amount");
}
function reason(m,q,total,at){
  if(!(m.not_before<=q.issued_at&&q.issued_at<=at&&at<m.expires))return "OUTSIDE_WINDOW";
  if(q.scope!==m.scope||q.currency!==m.currency)return "SCOPE_MISMATCH";
  if(q.amount>m.max_order)return "ORDER_LIMIT";
  if(total+q.amount>m.max_total)return "BUDGET_EXHAUSTED";
  return "OK";
}
async function check(envelope, trustedKey, kind) {
  if(!envelope||Object.keys(envelope).sort().join(" ")!=="payload signature")throw Error("Invalid envelope");
  schema(envelope.payload,kind);
  if(typeof trustedKey!=="string"||!/^[0-9a-f]{64}$/.test(trustedKey)||typeof envelope.signature!=="string"||!/^[0-9a-f]{128}$/.test(envelope.signature))throw Error("Missing trust anchor or invalid signature");
  if (envelope.payload.kind !== kind || envelope.payload.v !== "avaira-trust/1") throw Error("Wrong envelope");
  const key = await crypto.subtle.importKey("raw", bytes(trustedKey), {name:"Ed25519"}, false, ["verify"]);
  if (!await crypto.subtle.verify("Ed25519",key,bytes(envelope.signature),canonical(envelope.payload))) throw Error("Signature does not match");
  return envelope.payload;
}
export async function verifyEvidence(b, trusted) {
  const m = await check(b.mandate, trusted.issuers[b.mandate.payload.issuer], "mandate");
  const q = await check(b.request, m.agent_key, "request");
  const r = await check(b.receipt, trusted.merchants[b.receipt.payload.issuer], "receipt");
  if (m.audience!==q.audience || r.issuer!==m.audience || m.agent!==q.agent || q.mandate!==await sha(m) ||
      r.mandate!==q.mandate || r.request!==await sha(q) || r.request_id!==q.id || r.amount!==q.amount || r.currency!==q.currency)
    throw Error("Receipt binding mismatch");
  if (r.decision==="accepted" && (r.reason!=="OK" || r.order_id!=="order-"+r.request || q.amount<=0 || q.amount>m.max_order ||
      r.total<q.amount || r.total>m.max_total || q.currency!==m.currency || q.scope!==m.scope ||
      !(m.not_before<=q.issued_at && q.issued_at<=r.at && r.at<m.expires))) throw Error("Acceptance conflicts with mandate");
  if (r.decision==="refused" && (r.order_id!=="none" || r.reason==="OK" || r.total>m.max_total || (r.reason!=="REVOKED" && r.reason!==reason(m,q,r.total,r.at)))) throw Error("Invalid refusal");
  if (!["accepted","refused"].includes(r.decision)) throw Error("Unknown decision");
  return r;
}
const money = n => new Intl.NumberFormat("en-US",{style:"currency",currency:"USD",maximumFractionDigits:0}).format(n/100);
let fixture, current, index=0, revision=0;
function show() {
  const r=current.receipt.payload;
  by("detail").replaceChildren();
  const title=document.createElement("h3");title.className="decision";title.textContent=r.decision==="accepted"?"Order accepted":"Order refused";
  const reason=document.createElement("p");reason.className="reason";reason.textContent=r.reason+" / "+money(r.amount)+" / "+money(r.total)+" recorded";
  by("detail").append(title,reason);
  by("json").textContent=JSON.stringify(current,null,2);
}
async function verify() {
  const token=++revision;by("status").textContent="Verifying…";by("status").classList.remove("invalid");
  try { await verifyEvidence(current,fixture); if(token!==revision)return;by("status").textContent="3 signatures verified"; }
  catch(e) { if(token!==revision)return;by("status").textContent="Verification failed: "+e.message;by("status").classList.add("invalid"); }
}
function select(i) {
  index=i;current=structuredClone(fixture.bundles[i]);by("requests").querySelectorAll("button").forEach((b,j)=>b.setAttribute("aria-pressed",String(i===j)));
  show();verify();
}
async function init(){
  try{
    const response=await fetch("/trust-demo.json");if(!response.ok)throw Error("Fixture unavailable");
    fixture=await response.json();
    fixture.bundles.forEach((bundle,i)=>{
      const r=bundle.receipt.payload,b=document.createElement("button");b.className="request";
      const name=document.createElement("span");name.textContent="REQUEST 0"+(i+1);
      const price=document.createElement("b");price.textContent=money(r.amount);
      const outcome=document.createElement("small");outcome.textContent=r.decision.toUpperCase()+" / "+r.reason;
      b.append(name,price,outcome);b.addEventListener("click",()=>select(i));by("requests").append(b);
    });
    by("verify").addEventListener("click",verify);
    by("tamper").addEventListener("click",()=>{current.request.payload.amount+=100;show();verify()});
    by("reset").addEventListener("click",()=>select(index));
    by("download").addEventListener("click",()=>{const u=URL.createObjectURL(new Blob([JSON.stringify(current,null,2)],{type:"application/json"}));const a=document.createElement("a");a.href=u;a.download="avaira-receipt.json";a.click();setTimeout(()=>URL.revokeObjectURL(u),1000)});
    select(0);
  }catch(e){by("status").textContent="Demo unavailable: "+e.message;by("status").classList.add("invalid");document.querySelectorAll(".actions button").forEach(b=>b.disabled=true);}
}
if(typeof document!=="undefined") init();
