import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  toast: Object.assign(vi.fn(), { error: vi.fn() }),
  takeNewItems: vi.fn(),
  speak: vi.fn(async () => {}),
  settings: { voiceOutputEnabled: true, voiceAutoplay: true },
  microphoneOpen: false,
}));
vi.mock('sonner', () => ({ toast: mocks.toast }));
vi.mock('../hooks/useSpeech', () => ({ isMicrophoneOpen: () => mocks.microphoneOpen }));
vi.mock('../lib/store', () => ({ useAppStore: { getState: () => ({ settings: mocks.settings }) } }));
vi.mock('../lib/tts', () => ({ useTtsStore: { getState: () => ({ speak: mocks.speak }) } }));
vi.mock('../lib/reminders', async (original) => ({
  ...(await original<typeof import('../lib/reminders')>()),
  takeNewItems: mocks.takeNewItems,
}));

import { pollReminders } from './ReminderNotifier';

const reminder = (id: number, text: string) => ({
  id,
  prompt: text,
  finished_at: '2026-12-31T16:00:00+00:00',
  success: true,
  result: text,
  error: '',
  reminder: true,
});

function stubNotification(permission: string, notify: () => void = () => {}) {
  const Notification = Object.assign(vi.fn(function () { notify(); }), { permission });
  vi.stubGlobal('window', { Notification });
  vi.stubGlobal('Notification', Notification);
  return Notification;
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.takeNewItems.mockResolvedValue([reminder(1, 'Call the vet'), reminder(2, 'Lock up')]);
  mocks.settings = { voiceOutputEnabled: true, voiceAutoplay: true };
  mocks.microphoneOpen = false;
  vi.stubGlobal('document', { hidden: false });
  stubNotification('default');
});

const shown = () => mocks.toast.mock.calls.map((call) => call[0]);

describe('pollReminders', () => {
  it('shows and speaks every reminder', async () => {
    await pollReminders();
    expect(shown()).toEqual(['Call the vet', 'Lock up']);
    expect(mocks.speak).toHaveBeenCalledWith('reminder-1', 'Reminder: Call the vet. Reminder: Lock up');
  });

  it('is silent when replies are not spoken', async () => {
    mocks.settings = { voiceOutputEnabled: true, voiceAutoplay: false };
    await pollReminders();
    expect(shown()).toHaveLength(2);
    expect(mocks.speak).not.toHaveBeenCalled();
  });

  it('does not talk into an open microphone', async () => {
    mocks.microphoneOpen = true;
    await pollReminders();
    expect(shown()).toHaveLength(2);
    expect(mocks.speak).not.toHaveBeenCalled();
  });

  it('shows every reminder even if desktop notifications throw', async () => {
    const notification = stubNotification('granted', () => {
      throw new TypeError('Illegal constructor');
    });
    await pollReminders();
    expect(notification).toHaveBeenCalledTimes(2);
    expect(shown()).toHaveLength(2);
  });

  it('leaves reminders for a visible tab when it could only show a toast', async () => {
    vi.stubGlobal('document', { hidden: true });
    mocks.settings = { voiceOutputEnabled: false, voiceAutoplay: false };
    await pollReminders();
    expect(mocks.takeNewItems).not.toHaveBeenCalled();
  });
});
