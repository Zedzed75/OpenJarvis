import { useEffect } from 'react';
import { toast } from 'sonner';
import { isMicrophoneOpen } from '../hooks/useSpeech';
import { describeItem, takeNewItems, type FiredItem } from '../lib/reminders';
import { useAppStore } from '../lib/store';
import { useTtsStore } from '../lib/tts';

const POLL_MS = 5000;

const canNotify = () => 'Notification' in window && Notification.permission === 'granted';

function show(item: FiredItem): void {
  const { title, body } = describeItem(item);
  const canAsk = 'Notification' in window && Notification.permission === 'default';
  const notify = item.success ? toast : toast.error;
  notify(title, {
    id: `reminder-${item.id}`,
    description: body,
    duration: Infinity,
    closeButton: true,
    // Browsers only show the permission prompt in response to a click.
    action: canAsk
      ? { label: 'Also notify on desktop', onClick: () => void Notification.requestPermission() }
      : undefined,
  });
  if (canNotify()) {
    try {
      new Notification(title, { body, tag: `reminder-${item.id}` });
    } catch {
      // Chrome on Android only allows this from a service worker. The toast remains.
    }
  }
}

export async function pollReminders(): Promise<void> {
  const { voiceOutputEnabled, voiceAutoplay } = useAppStore.getState().settings;
  const spoken = voiceOutputEnabled && voiceAutoplay;
  // Taking an item marks it as seen, so leave it for a tab the user can notice.
  if (document.hidden && !spoken && !canNotify()) return;

  const items = await takeNewItems();
  items.forEach(show);
  // The microphone would hear the reminder and send it as the user's words.
  if (items.length === 0 || !spoken || isMicrophoneOpen()) return;
  const speech = items.map((item) => describeItem(item).speech).join('. ');
  await useTtsStore.getState().speak(`reminder-${items[0].id}`, speech);
}

/** Shows reminders as they fire, and speaks them when replies are spoken. */
export function ReminderNotifier() {
  useEffect(() => {
    // A failed poll is retried by the next one; Layout reports a lost server.
    const run = () => void pollReminders().catch(() => {});
    run();
    const id = setInterval(run, POLL_MS);
    document.addEventListener('visibilitychange', run);
    return () => {
      clearInterval(id);
      document.removeEventListener('visibilitychange', run);
    };
  }, []);
  return null;
}
