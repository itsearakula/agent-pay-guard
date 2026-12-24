/** Canonical hashing helpers shared with the Python package (byte-compatible). */

import { createHash, createHmac } from "node:crypto";

export const GENESIS_HASH = "0".repeat(64);

function pyString(s: string): string {
  let out = '"';
  for (const ch of s) {
    const code = ch.codePointAt(0)!;
    if (ch === '"') out += '\\"';
    else if (ch === "\\") out += "\\\\";
    else if (ch === "\b") out += "\\b";
    else if (ch === "\f") out += "\\f";
    else if (ch === "\n") out += "\\n";
    else if (ch === "\r") out += "\\r";
    else if (ch === "\t") out += "\\t";
    else if (code < 0x20 || code > 0x7e) {
      if (code > 0xffff) {
        const c = code - 0x10000;
        const hi = 0xd800 + (c >> 10);
        const lo = 0xdc00 + (c & 0x3ff);
        out += "\\u" + hi.toString(16).padStart(4, "0") + "\\u" + lo.toString(16).padStart(4, "0");
      } else {
        out += "\\u" + code.toString(16).padStart(4, "0");
      }
    } else out += ch;
  }
  return out + '"';
}

function compareCodePoints(a: string, b: string): number {
  const aa = Array.from(a, (c) => c.codePointAt(0)!);
  const bb = Array.from(b, (c) => c.codePointAt(0)!);
  for (let i = 0; i < Math.min(aa.length, bb.length); i++) {
    if (aa[i] !== bb[i]) return aa[i]! - bb[i]!;
  }
  return aa.length - bb.length;
}

/**
 * Serialize like Python `json.dumps(value, sort_keys=True, separators=(",", ":"),
 * ensure_ascii=True, default=str)`, so keys and receipt hashes match across languages.
 */
export function canonicalDumps(value: unknown): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return value !== value ? "NaN" : value > 0 ? "Infinity" : "-Infinity";
    return String(value);
  }
  if (typeof value === "bigint") return String(value);
  if (typeof value === "string") return pyString(value);
  if (value instanceof Date) return pyString(value.toISOString());
  if (Array.isArray(value)) return "[" + value.map(canonicalDumps).join(",") + "]";
  if (typeof value === "object") {
    const obj = value as Record<string, unknown>;
    if (typeof (obj as { toJSON?: unknown }).toJSON === "function") {
      return canonicalDumps((obj as { toJSON: () => unknown }).toJSON());
    }
    const keys = Object.keys(obj)
      .filter((k) => obj[k] !== undefined)
      .sort(compareCodePoints);
    return "{" + keys.map((k) => pyString(k) + ":" + canonicalDumps(obj[k])).join(",") + "}";
  }
  return pyString(String(value));
}

export function sha256Hex(data: string | Uint8Array): string {
  return createHash("sha256").update(data).digest("hex");
}

export function hmacSha256Hex(secret: string | Uint8Array, data: string | Uint8Array): string {
  return createHmac("sha256", secret).update(data).digest("hex");
}

export function hashMapping(payload: Record<string, unknown>): string {
  return sha256Hex(canonicalDumps(payload));
}

export interface IdempotencyKeyParts {
  actionType: string;
  targetId: string;
  amountCents: number;
  currency: string;
  intentKey: string;
}

/** Deterministic SHA-256 key for (action_type, target_id, amount_cents, currency, intent_key). */
export function idempotencyKey(parts: IdempotencyKeyParts): string {
  return hashMapping({
    action_type: parts.actionType,
    target_id: parts.targetId,
    amount_cents: parts.amountCents,
    currency: parts.currency,
    intent_key: parts.intentKey,
  });
}

export function hashInputs(inputs: Record<string, unknown> | null | undefined): string {
  return hashMapping(inputs ?? {});
}
