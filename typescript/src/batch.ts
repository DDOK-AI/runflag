import type { Attributes } from "./index.js";

function validId(id: unknown): id is string {
  return typeof id === "string" && !!id && id.trim() === id &&
    id.length <= 256 && Array.from(id).length <= 128 && !/[\x00-\x1f\x7f]/.test(id);
}

function itemId(value: unknown) {
  if (Number.isSafeInteger(value)) return String(value);
  return validId(value) ? value : undefined;
}

function count(n: unknown): n is number {
  return typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= 2147483647;
}

export interface BatchOptions {
  maxConcurrency?: number;
  batchAttempt?: number;
  batchSize?: number;
}

export function batchConfigs(batchId: string, ids: readonly (number | string)[], options: BatchOptions = {}) {
  if (!validId(batchId)) throw new TypeError("Invalid batch ID");
  const { maxConcurrency, batchAttempt = 1, batchSize = ids.length } = options;
  if (!count(batchAttempt) || !count(batchSize) || batchSize < ids.length ||
      (maxConcurrency !== undefined && !count(maxConcurrency))) {
    throw new RangeError("Invalid attempt, batch size or concurrency");
  }
  const seen = new Set<string>();
  return Array.from(ids, value => {
    const id = itemId(value);
    if (!id || seen.has(id)) throw new TypeError("Supply a distinct item ID per batch input");
    seen.add(id);
    return {
      ...(maxConcurrency !== undefined ? { maxConcurrency } : {}),
      metadata: { batch_id: batchId, batch_item_id: id, batch_size: batchSize, batch_attempt: batchAttempt },
    };
  });
}

// Ignore malformed metadata from external frameworks instead of failing user work.
export function batchAttributes(metadata?: Attributes): Attributes {
  if (!metadata || !validId(metadata.batch_id)) return {};
  return {
    "runflag.batch.id": metadata.batch_id,
    "runflag.batch.item_id": itemId(metadata.batch_item_id),
    "runflag.batch.size": count(metadata.batch_size) ? metadata.batch_size : undefined,
    "runflag.batch.attempt": count(metadata.batch_attempt) ? metadata.batch_attempt : undefined,
  };
}
