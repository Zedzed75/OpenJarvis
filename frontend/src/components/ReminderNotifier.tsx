import { useEffect } from 'react';
import { toast } from 'sonner';
import { describeItem, takeNewItems, type FiredItem } from '../lib/reminders';
import { useAppStore } from '../lib/store';
import { useTtsStore } from '../lib/tts';

const POLL_MS = 5000;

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
  if ('Notification' in window && Notification.permission === 'granted') {
    new Notification(title, { body, tag: `reminder-${item.id}` });
  }
}

async function poll(): Promise<void> {
  const items = await takeNewItems();
  items.forEach(show);

  const { voiceOutputEnabled, voiceAutoplay } = useAppStore.getState().settings;
  if (items.length === 0 || !voiceOutputEnabled || !voiceAutoplay) return;
  const speech = items.map((item) => describeItem(item).speech).join('. ');
  await useTtsStore.getState().speak(`reminder-${items[0].id}`, speech);
}

/** Shows reminders as they fire, and speaks them when replies are spoken. */
export function ReminderNotifier() {
  useEffect(() => {
    // A failed poll is retried by the next one; Layout reports a lost server.
    const run = () => void poll().catch(() => {});
    run();
    const id = setInterval(run, POLL_MS);
    return () => clearInterval(id);
  }, []);
  return null;
}
