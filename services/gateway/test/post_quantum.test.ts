import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { generateKeyPairSync, randomUUID } from "node:crypto";
import { once } from "node:events";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { agentKey, DRIFT_MS, NonceRegistry, type ExecuteRequest } from "../src/auth.js";
import { gatewayExecuteHeaders } from "../src/client.js";
import { StubGateClient } from "../src/gate.js";
import { createGatewayHttpServer } from "../src/index.js";
import { GatewayPostQuantumPolicy, loadGatewayPostQuantumPolicy } from "../src/post_quantum.js";
import { Gateway } from "../src/server.js";

const SEED = "unit-test-installation-seed";
const AUDIENCE = "gateway-test.robinhood.46630";
const pq = generateKeyPairSync("ml-dsa-65");
const other = generateKeyPairSync("ml-dsa-65");
const publicPem = pq.publicKey.export({ type: "spki", format: "pem" }).toString();

function request(overrides: Partial<ExecuteRequest> = {}): ExecuteRequest {
  return {
    agentId: "12",
    intentHash: `0x${"ab".repeat(32)}`,
    envelopeHash: `0x${"cd".repeat(32)}`,
    nonce: randomUUID(),
    timestamp: Date.now(),
    action: { task: "local-synthetic" },
    ...overrides,
  };
}

test("required PQ mode checks both proofs on the real /execute HTTP handler", async (t) => {
  let gateCalls = 0;
  const gate = new StubGateClient([]);
  const check = gate.check.bind(gate);
  gate.check = () => {
    gateCalls += 1;
    return check();
  };
  const postQuantum = new GatewayPostQuantumPolicy(AUDIENCE, { "12": publicPem });
  const gateway = new Gateway({ seed: SEED, adminSeed: "unit-test-admin", gate, postQuantum });
  const server = createGatewayHttpServer(gateway);
  const listening = once(server, "listening");
  server.listen(0, "127.0.0.1");
  await listening;
  t.after(() => new Promise<void>((resolve, reject) => server.close((error) => error ? reject(error) : resolve())));
  const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const original = request();
  const hmac = agentKey(SEED, original.agentId);
  const good = gatewayExecuteHeaders(original, hmac, { audience: AUDIENCE, privateKey: pq.privateKey });
  const call = async (body: unknown, headers: Record<string, string>, expected: number) => {
    const response = await fetch(`${url}/execute`, { method: "POST", headers, body: JSON.stringify(body) });
    assert.equal(response.status, expected, await response.text());
  };

  await call(original, gatewayExecuteHeaders(original, hmac), 401);
  await call(original, { ...good, "x-avaira-signature": "" }, 401);
  await call(original, gatewayExecuteHeaders(original, hmac, { audience: AUDIENCE, privateKey: other.privateKey }), 401);
  await call(original, gatewayExecuteHeaders(original, hmac, { audience: "different-deployment", privateKey: pq.privateKey }), 401);
  await call(original, { ...good, "x-avaira-pq-signature": "not-a-signature" }, 401);
  // Re-sign only the HMAC after changing context; the original PQ proof must not pass.
  for (const changed of [
    { ...original, action: { task: "different-synthetic" } },
    { ...original, envelopeHash: `0x${"11".repeat(32)}` },
    { ...original, intentHash: `0x${"22".repeat(32)}` },
    { ...original, timestamp: original.timestamp + 1 },
    { ...original, nonce: randomUUID() },
  ]) {
    await call(changed, { ...good, ...gatewayExecuteHeaders(changed, hmac) }, 401);
  }
  const unregistered = request({ agentId: "13" });
  await call(unregistered, gatewayExecuteHeaders(unregistered, agentKey(SEED, "13"), { audience: AUDIENCE, privateKey: pq.privateKey }), 401);
  for (const invalid of [null, [], { ...original, timestamp: "NaN" }, { ...original, agentId: "012" }, { ...original, intentHash: "bad-hash" }, { ...original, nonce: "line\nbreak" }]) {
    await call(invalid, good, 400);
  }
  assert.equal(gateCalls, 0);

  await call(original, good, 200); // Earlier invalid requests did not burn the nonce.
  await call(original, good, 409);
  assert.equal(gateCalls, 1);
  const health = await (await fetch(`${url}/health`)).json() as { reason: string };
  assert.match(health.reason, /execute_auth=hmac\+ml-dsa-65/);
});

test("nonce retained for the entire acceptance window even when signed timestamp is in the future", () => {
  const registry = new NonceRegistry();
  const now = 1_000_000;
  const future = now + DRIFT_MS;
  assert.equal(registry.consume("12", "nonce", future, now), true);
  assert.equal(registry.consume("12", "nonce", future, now + DRIFT_MS + 1), false);
  assert.equal(registry.consume("12", "nonce", future, future + DRIFT_MS), false);
  assert.equal(registry.consume("12", "nonce", future, future + DRIFT_MS + 1), false);
  assert.equal(registry.consume("12", "nonce", future + DRIFT_MS + 1, future + DRIFT_MS + 1), true);
});

test("configuration is explicit and keyed only to distinct valid public ML-DSA-65 keys", () => {
  const directory = mkdtempSync(join(tmpdir(), "avaira-pq-test-"));
  try {
    const keysFile = join(directory, "keys.json");
    const env = { GATEWAY_PQ_MODE: "required", GATEWAY_PQ_AUDIENCE: AUDIENCE, GATEWAY_PQ_PUBLIC_KEYS_FILE: keysFile };
    assert.equal(loadGatewayPostQuantumPolicy({}), undefined);
    assert.throws(() => loadGatewayPostQuantumPolicy({ ...env, GATEWAY_PQ_MODE: "typo" }), /off or required/);
    assert.throws(() => loadGatewayPostQuantumPolicy({ ...env, GATEWAY_PQ_MODE: "off" }), /require GATEWAY_PQ_MODE=required/);
    assert.throws(() => loadGatewayPostQuantumPolicy({ GATEWAY_PQ_MODE: "required" }), /deployment audience/);
    writeFileSync(keysFile, "not JSON");
    assert.throws(() => loadGatewayPostQuantumPolicy(env), /readable JSON/);
    writeFileSync(keysFile, "{}");
    assert.throws(() => loadGatewayPostQuantumPolicy(env), /at least one/);
    writeFileSync(keysFile, JSON.stringify({ "12": publicPem }));
    assert.ok(loadGatewayPostQuantumPolicy(env) instanceof GatewayPostQuantumPolicy);
    assert.throws(() => new GatewayPostQuantumPolicy(AUDIENCE, { "012": publicPem }), /invalid agent ID/);
    assert.throws(() => new GatewayPostQuantumPolicy(AUDIENCE, { "12": publicPem, "13": publicPem }), /unique per agent/);
    assert.throws(() => new GatewayPostQuantumPolicy(AUDIENCE, {
      "12": pq.privateKey.export({ type: "pkcs8", format: "pem" }).toString(),
    }), /invalid agent ID or public PEM/);
    assert.throws(() => new GatewayPostQuantumPolicy(AUDIENCE, {
      "12": generateKeyPairSync("ed25519").publicKey.export({ type: "spki", format: "pem" }).toString(),
    }), /must be ML-DSA-65/);
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("the serve CLI exits instead of opening a legacy listener on incomplete required-mode config", () => {
  const cwd = fileURLToPath(new URL("..", import.meta.url));
  const result = spawnSync(process.execPath, ["--import", "tsx", "./src/index.ts", "serve"], {
    cwd,
    env: { ...process.env, GATEWAY_PQ_MODE: "required", GATEWAY_PQ_AUDIENCE: "", GATEWAY_PQ_PUBLIC_KEYS_FILE: "" },
    encoding: "utf8",
    timeout: 10_000,
  });
  assert.equal(result.status, 1, result.error?.message ?? result.stderr);
  assert.match(result.stderr, /needs a deployment audience and public keys file/);
});
