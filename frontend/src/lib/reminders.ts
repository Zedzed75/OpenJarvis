import { apiFetch } from './api';

/** A reminder that fired, or a scheduled task that finished. */
export interface FiredItem {
  id: number;
  prompt: string;
  finished_at: string;
  success: boolean;
  result: string;
  error: string;
  reminder: boolean;
}

export interface FiredResponse {
  available: boolean;
  latest: number;
  items: FiredItem[];
}

const CURSOR_KEY = 'openjarvis-reminders-seen';

/** Last item already shown in this browser, or null on a first visit. */
export function readCursor(): number | null {
  const raw = localStorage.getItem(CURSOR_KEY);
  const value = raw === null ? NaN : Number(raw);
  return Number.isInteger(value) && value >= 0 ? value : null;
}

export async function fetchFired(after: number | null): Promise<FiredResponse> {
  const res = await apiFetch(`/v1/reminders/fired${after === null ? '' : `?after=${after}`}`);
  if (!res.ok) throw new Error(`Failed: ${res.status}`);
  return res.json();
}

/**
 * Fetch what fired since the last call and mark it as seen.
 *
 * The position is kept in localStorage and read on every call, so a reminder
 * that fired while the page was closed appears on the next visit, and one shown
 * in another tab is not shown again here.
 */
export async function takeNewItems(): Promise<FiredItem[]> {
  const cursor = readCursor();
  const { available, latest, items } = await fetchFired(cursor);
  if (!available) return [];
  // Another tab may have taken these items while the request was in flight.
  const seen = readCursor();
  const fresh = cursor === null ? [] : items.filter((item) => seen === null || item.id > seen);
  // A position beyond the newest item means that the database was reset.
  const next = items.length > 0 ? items[items.length - 1].id : latest;
  if (seen === null || next > seen || (cursor !== null && latest < cursor)) localStorage.setItem(CURSOR_KEY, String(next));
  return fresh;
}

export function describeItem(item: FiredItem): { title: string; body: string; speech: string } {
  const time = new Date(item.finished_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  if (item.reminder) {
    return { title: item.result, body: `Reminder, ${time}`, speech: `Reminder: ${item.result}` };
  }
  if (!item.success) {
    const title = `Scheduled task failed: ${item.prompt}`;
    return { title, body: `${item.error} (${time})`, speech: title };
  }
  return { title: item.prompt, body: `${item.result} (${time})`, speech: item.result };
}
