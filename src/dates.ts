import { GarminError } from "./errors";

const DAY_MS = 86_400_000;
const MAX_RANGE_DAYS = 366;
const DAYS_AGO: Record<string, number> = { today: 0, hoy: 0, yesterday: 1, ayer: 1 };

/** ISO calendar day, YYYY-MM-DD. */
export type Day = string;
export type Range = [start: Day, end: Day];

export function addDays(day: Day, days: number): Day {
  return new Date(Date.parse(day) + days * DAY_MS).toISOString().slice(0, 10);
}

export function today(timeZone: string): Day {
  try {
    // The sv-SE locale formats dates as YYYY-MM-DD.
    return new Intl.DateTimeFormat("sv-SE", { timeZone }).format(new Date());
  } catch {
    throw new GarminError(`TIMEZONE is not a valid IANA time zone: ${timeZone}`);
  }
}

/** Parses YYYY-MM-DD, today/hoy, yesterday/ayer or -N (N days ago). Empty means today. */
export function parseDay(value: string | undefined, timeZone: string): Day {
  const text = value?.trim().toLowerCase() || "today";
  const daysAgo = DAYS_AGO[text] ?? (/^-\d{1,5}$/.test(text) ? Number(text.slice(1)) : undefined);
  if (daysAgo !== undefined) return addDays(today(timeZone), -daysAgo);
  // The round trip rejects days that do not exist, such as 2026-02-30.
  if (/^\d{4}-\d{2}-\d{2}$/.test(text) && !Number.isNaN(Date.parse(text)) && addDays(text, 0) === text) return text;
  throw new GarminError(`Invalid date '${value}': use YYYY-MM-DD, 'today' or 'yesterday'.`);
}

export function parseRange(start: string | undefined, end: string | undefined, defaultDays: number, timeZone: string): Range {
  const last = parseDay(end, timeZone);
  const first = start?.trim() ? parseDay(start, timeZone) : addDays(last, 1 - defaultDays);
  if (first > last) throw new GarminError(`start_date (${first}) is after end_date (${last}).`);
  if (addDays(first, MAX_RANGE_DAYS) <= last) {
    throw new GarminError(`Date range too long: maximum ${MAX_RANGE_DAYS} days per request.`);
  }
  return [first, last];
}

/** Splits an inclusive range into consecutive inclusive ranges of at most `maxDays`. */
export function splitRange([start, end]: Range, maxDays: number): Range[] {
  const ranges: Range[] = [];
  for (let first = start; first <= end; first = addDays(first, maxDays)) {
    const last = addDays(first, maxDays - 1);
    ranges.push([first, last < end ? last : end]);
  }
  return ranges;
}
