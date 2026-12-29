import {readFile} from 'node:fs/promises';
import {test} from 'node:test';
import assert from 'node:assert/strict';
const fixture=JSON.parse(await readFile(new URL('../frontend/public/trust-demo.json',import.meta.url)));
const source=await readFile(new URL('../frontend/public/trust.js',import.meta.url),'utf8');
const {verifyEvidence}=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
test('Python signed fixture verifies using native WebCrypto', async()=>{
  const results=await Promise.all(fixture.bundles.map(b=>verifyEvidence(b,fixture)));
  assert.deepEqual(results.map(r=>[r.decision,r.total]),[['accepted',4000],['accepted',8000],['refused',8000]]);
});
test('modified request has invalid signature', async()=>{
  const b=structuredClone(fixture.bundles[0]);b.request.payload.amount+=100;await assert.rejects(verifyEvidence(b,fixture));
});
test('untrusted merchant key fails', async()=>{
  await assert.rejects(verifyEvidence(fixture.bundles[0],{...fixture,merchants:{}}));
});
