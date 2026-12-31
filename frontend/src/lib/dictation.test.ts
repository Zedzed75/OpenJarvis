import { describe, expect, it } from 'vitest';
import { dictationOutcome } from './dictation';

describe('dictationOutcome', () => {
  it.each(['', '   \n'])('says which microphone was silent (%j)', (heard) => {
    const outcome = dictationOutcome('', heard, 'Arctis Nova Pro', true);
    expect(outcome.kind).toBe('silent');
    expect(outcome).toHaveProperty('message', expect.stringContaining('Arctis Nova Pro'));
  });

  it('puts the words in the box for review', () => {
    expect(dictationOutcome('', ' hello ', 'Mic', false)).toEqual({ kind: 'insert', text: 'hello' });
  });

  it('sends the words when replies are spoken', () => {
    expect(dictationOutcome('', 'hello', 'Mic', true)).toEqual({ kind: 'send', text: 'hello' });
  });

  it('keeps what was already typed', () => {
    expect(dictationOutcome('Dear', 'Bob', 'Mic', false)).toEqual({ kind: 'insert', text: 'Dear Bob' });
  });
});
