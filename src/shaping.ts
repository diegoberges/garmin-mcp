import type { Range } from "./dates";

const MAX_LIST_ITEMS = 120;

function isEmpty(value: unknown): boolean {
  return value == null || (typeof value === "object" && Object.keys(value).length === 0);
}

/** Drops empty fields and evenly downsamples long series, so that answers fit in the model's context. */
export function compact(value: unknown, maxItems = MAX_LIST_ITEMS): unknown {
  if (Array.isArray(value)) {
    if (value.length <= maxItems) return value.map((item) => compact(item, maxItems));
    const step = (value.length - 1) / (maxItems - 1);
    const items = Array.from({ length: maxItems }, (_, i) => compact(value[Math.round(i * step)], maxItems));
    return { downsampled_from: value.length, items };
  }
  if (value === null || typeof value !== "object") return value;
  const out: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) {
    const shrunk = compact(item, maxItems);
    if (!isEmpty(shrunk)) out[key] = shrunk;
  }
  return out;
}

/** Joins the answers of the consecutive ranges a long query was split into. */
export function mergeRanges(ranges: Range[], answers: unknown[]): unknown {
  if (answers.length === 1) return answers[0];
  if (answers.every((answer) => answer == null || Array.isArray(answer))) return answers.flatMap((answer) => answer ?? []);
  return ranges.map(([startDate, endDate], i) => ({ startDate, endDate, data: answers[i] }));
}
