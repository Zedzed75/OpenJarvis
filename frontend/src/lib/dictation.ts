/** What to do with the text that came back from a microphone recording. */
export type DictationOutcome =
  | { kind: 'silent'; message: string }
  | { kind: 'send'; text: string }
  | { kind: 'insert'; text: string };

/**
 * `handsFree` is on when replies are spoken automatically: the user is talking
 * with the assistant, so their words are sent without another click.
 */
export function dictationOutcome(
  draft: string,
  heard: string,
  microphone: string,
  handsFree: boolean,
): DictationOutcome {
  const words = heard.trim();
  if (!words) {
    const source = microphone ? ` from “${microphone}”` : '';
    return {
      kind: 'silent',
      message: `No speech heard${source}. Check that the browser uses the right microphone.`,
    };
  }
  const text = draft.trim() ? `${draft.trim()} ${words}` : words;
  return { kind: handsFree ? 'send' : 'insert', text };
}
