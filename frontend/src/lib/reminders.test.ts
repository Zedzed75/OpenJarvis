import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./api', () => ({ apiFetch: vi.fn() }));

import { apiFetch } from './api';
import { describeItem, readCursor, takeNewItems, type FiredItem } from './reminders';

const item = (id: number, extra: Partial<FiredItem> = {}): FiredItem => ({
  id,
  prompt: 'Call the vet',
  finished_at: '2026-12-31T16:00:00+00:00',
  success: true,
  result: 'Call the vet',
  error: '',
  reminder: true,
  ...extra,
});

function reply(latest: number, items: FiredItem[] = [], available = true) {
  vi.mocked(apiFetch).mockResolvedValueOnce(
    new Response(JSON.stringify({ available, latest, items })),
  );
}

beforeEach(() => {
  const data = new Map<string, string>();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => data.set(key, value),
  });
  vi.mocked(apiFetch).mockReset();
});

async function visitedAt(latest: number) {
  reply(latest);
  await takeNewItems();
}

describe('takeNewItems', () => {
  it('starts from now on a first visit, without replaying history', async () => {
    reply(7);
    expect(await takeNewItems()).toEqual([]);
    expect(apiFetch).toHaveBeenLastCalledWith('/v1/reminders/fired');
    expect(readCursor()).toBe(7);
  });

  it('returns each item once', async () => {
    await visitedAt(7);
    reply(8, [item(8)]);
    expect((await takeNewItems()).map((i) => i.id)).toEqual([8]);
    reply(8);
    expect(await takeNewItems()).toEqual([]);
    expect(apiFetch).toHaveBeenLastCalledWith('/v1/reminders/fired?after=8');
  });

  it('continues after a page that was cut short', async () => {
    await visitedAt(1);
    reply(90, [item(2), item(3)]);
    await takeNewItems();
    expect(readCursor()).toBe(3);
  });

  it('skips what another tab showed during the request', async () => {
    await visitedAt(7);
    vi.mocked(apiFetch).mockImplementationOnce(async () => {
      localStorage.setItem('openjarvis-reminders-seen', '8');
      return new Response(JSON.stringify({ available: true, latest: 8, items: [item(8)] }));
    });
    expect(await takeNewItems()).toEqual([]);
  });

  it('ignores a late answer from an earlier poll', async () => {
    await visitedAt(7);
    vi.mocked(apiFetch).mockImplementationOnce(async () => {
      localStorage.setItem('openjarvis-reminders-seen', '8');
      return new Response(JSON.stringify({ available: true, latest: 7, items: [] }));
    });
    await takeNewItems();
    expect(readCursor()).toBe(8);
  });

  it('recovers when the server database was reset', async () => {
    await visitedAt(50);
    reply(2);
    await takeNewItems();
    expect(readCursor()).toBe(2);
  });

  it('keeps its place when the scheduler is off', async () => {
    await visitedAt(7);
    reply(0, [], false);
    await takeNewItems();
    expect(readCursor()).toBe(7);
  });
});

describe('describeItem', () => {
  it('leads with the reminder text', () => {
    expect(describeItem(item(1))).toMatchObject({
      title: 'Call the vet',
      speech: 'Reminder: Call the vet',
    });
  });

  it('shows why a scheduled task failed', () => {
    const shown = describeItem(item(1, { reminder: false, success: false, result: '', error: 'boom' }));
    expect(shown.title).toContain('failed');
    expect(shown.body).toContain('boom');
  });
});
