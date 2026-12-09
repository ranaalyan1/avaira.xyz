/**
 * HMAC authentication + single-use nonce registry (the replay guard).
 *
 * Rules this module enforces, and why:
 *
 *   1. Every /execute request is signed with HMAC-SHA256 over a canonical string of
 *      *exactly* the fields that authorize the action. Nothing outside the signed
 *      envelope may influence a decision (AUDIT.md finding 8's lesson, generalized).
 *   2. The per-agent key is derived from the installation seed
 *      (HMAC(seed, "agent:" + agentId)) — the same witness-key pattern the rest of
 *      the protocol uses. The raw seed never leaves the operator's machine.
 *   3. Nonces are single-use within a time-drift window. A captured request cannot
 *      be replayed, and a request older than DRIFT_MS is rejected outright —
 *      the OAuth login-CSRF finding (11) applied to execution instead of login.
 *   4. Signature comparison is constant-time.
 */
import { createHmac, timingSafeEqual } from "node:crypto";

export const DRIFT_MS = 5 * 60 * 1000;

const EXECUTION_AGENT_ID = /^(0|[1-9][0-9]{0,77})$/;
const HASH_32 = /^0x[0-9a-fA-F]{64}$/;
const EXECUTION_NONCE = /^[A-Za-z0-9_.:-]{1,128}$/;
const MAX_AGENT_ID = (1n << 256n) - 1n;

export interface ExecuteRequest {
  agentId: string;
  intentHash: string;
  envelopeHash: string;
  nonce: string;
  timestamp: number;
  /** Opaque JSON action payload; hashed, never interpreted by the gateway. */
  action?: unknown;
}

/** One decimal representation per token ID; validate before converting to BigInt. */
export function isExecutionAgentId(value: unknown): value is string {
  return typeof value === "string" && EXECUTION_AGENT_ID.test(value) && BigInt(value) <= MAX_AGENT_ID;
}

export function isExecuteRequest(input: unknown): input is ExecuteRequest {
  if (input === null || typeof input !== "object" || Array.isArray(input)) return false;
  const req = input as Partial<ExecuteRequest>;
  return isExecutionAgentId(req.agentId)
    && typeof req.intentHash === "string" && HASH_32.test(req.intentHash)
    && typeof req.envelopeHash === "string" && HASH_32.test(req.envelopeHash)
    && typeof req.nonce === "string" && EXECUTION_NONCE.test(req.nonce)
    && typeof req.timestamp === "number" && Number.isSafeInteger(req.timestamp) && req.timestamp >= 0;
}

export interface ExecuteTranscript {
  canonical: string;
  actionJson: string;
}

/** Preserve the HMAC wire bytes and share the same action serialization with ML-DSA. */
export function executeTranscript(req: ExecuteRequest): ExecuteTranscript {
  const actionJson = JSON.stringify(req.action ?? {});
  if (typeof actionJson !== "string") throw new Error("Action must be JSON-serializable");
  return { canonical: canonical({ ...req, bodyHash: bodyHash(actionJson) }), actionJson };
}

/** Canonical string that both sides sign. Order is fixed; adding a field is a wire break. */
export function canonical(params: {
  agentId: string;
  intentHash: string;
  envelopeHash: string;
  nonce: string;
  timestamp: number;
  bodyHash: string;
}): string {
  return [
    params.agentId,
    params.intentHash,
    params.envelopeHash,
    params.nonce,
    String(params.timestamp),
    params.bodyHash,
  ].join("\n");
}

/** Per-agent key derived from the seed. Never the seed itself. */
export function agentKey(seed: string, agentId: string): Buffer {
  return createHmac("sha256", seed).update(`agent:${agentId}`).digest();
}

/** Domain-separated HMAC-SHA256 of the serialized action; preserves the existing wire format. */
export function bodyHash(body: string): string {
  return createHmac("sha256", "body-hash-domain").update(body).digest("hex");
}

export function sign(key: Buffer, canonicalString: string): string {
  return createHmac("sha256", key).update(canonicalString).digest("hex");
}

export function verifySignature(
  key: Buffer,
  canonicalString: string,
  presented: string,
): boolean {
  if (!/^[a-f0-9]{64}$/i.test(presented)) return false;
  const expected = Buffer.from(sign(key, canonicalString), "hex");
  const got = Buffer.from(presented, "hex");
  if (expected.length !== got.length) return false;
  return timingSafeEqual(expected, got);
}

/**
 * Single-use nonce registry. O(n) map for now — bounded by the TTL sweep — which is
 * the honest bound for a per-agent gateway; a real deployment would swap the Map for
 * the on-chain `PermitNonceRegistry` pattern.
 */
export class NonceRegistry {
  private readonly seen = new Map<string, number>();
  constructor(private readonly ttlMs: number = DRIFT_MS) {}

  /** true = fresh and inside the window; false = replayed or expired. */
  consume(agentId: string, nonce: string, timestamp: number, now: number): boolean {
    if (!Number.isSafeInteger(timestamp) || Math.abs(now - timestamp) > this.ttlMs) return false;
    this.sweep(now);
    const key = JSON.stringify([agentId, nonce]);
    if (this.seen.has(key)) return false;
    // A timestamp up to ttlMs in the future is accepted, so hold the nonce until that
    // signed request is outside its entire acceptance window, not ttlMs from first use.
    this.seen.set(key, timestamp + this.ttlMs);
    return true;
  }

  private sweep(now: number): void {
    for (const [k, expires] of this.seen) {
      if (now > expires) this.seen.delete(k);
    }
  }

  get size(): number {
    return this.seen.size;
  }
}
