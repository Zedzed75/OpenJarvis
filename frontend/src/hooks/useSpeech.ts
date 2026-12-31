import { useState, useCallback, useRef, useEffect } from 'react';
import { transcribeAudio, fetchSpeechHealth } from '../lib/api';

export type SpeechState = 'idle' | 'recording' | 'transcribing';

let microphoneOpen = false;

export const isMicrophoneOpen = () => microphoneOpen;

export function useSpeech() {
  const [state, setState] = useState<SpeechState>('idle');
  const [error, setError] = useState<string | null>(null);
  const [available, setAvailable] = useState(false);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const microphoneRef = useRef('');
  const startingRef = useRef(false);
  const mountedRef = useRef(true);

  const closeMicrophone = useCallback(() => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    microphoneOpen = false;
  }, []);

  // Leaving the chat page must not leave the microphone recording.
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      closeMicrophone();
    };
  }, [closeMicrophone]);

  // Check if speech backend is available on mount
  useEffect(() => {
    fetchSpeechHealth()
      .then((health) => setAvailable(health.available))
      .catch(() => setAvailable(false));
  }, []);

  const startRecording = useCallback(async (): Promise<void> => {
    if (startingRef.current) return;
    setError(null);

    if (!navigator.mediaDevices?.getUserMedia) {
      setError('Microphone not supported in this browser');
      return;
    }

    startingRef.current = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      if (!mountedRef.current) {
        closeMicrophone();
        return;
      }
      microphoneOpen = true;
      microphoneRef.current = stream.getAudioTracks()[0]?.label ?? '';

      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data);
      };

      // Runs when the microphone is unplugged. What was said is kept, and the
      // next click transcribes it.
      recorder.onstop = closeMicrophone;

      recorder.start();
      mediaRecorderRef.current = recorder;
      setState('recording');
    } catch (err) {
      closeMicrophone();
      setError('Microphone access denied');
      setState('idle');
    } finally {
      startingRef.current = false;
    }
  }, [closeMicrophone]);

  const stopRecording = useCallback(async (): Promise<{ text: string; microphone: string }> => {
    return new Promise((resolve, reject) => {
      const recorder = mediaRecorderRef.current;
      if (!recorder) {
        reject(new Error('Not recording'));
        return;
      }
      mediaRecorderRef.current = null;

      const finish = async () => {
        setState('transcribing');
        closeMicrophone();
        const microphone = microphoneRef.current;

        const blob = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' });
        chunksRef.current = [];
        if (blob.size === 0) {
          setState('idle');
          resolve({ text: '', microphone });
          return;
        }

        try {
          const result = await transcribeAudio(blob);
          setState('idle');
          resolve({ text: result.text, microphone });
        } catch (err) {
          setState('idle');
          const msg = err instanceof Error ? err.message : 'Transcription failed';
          setError(msg);
          reject(err);
        }
      };

      if (recorder.state === 'inactive') {
        void finish();
      } else {
        recorder.onstop = finish;
        recorder.stop();
      }
    });
  }, [closeMicrophone]);

  return {
    state,
    error,
    available,
    startRecording,
    stopRecording,
    isRecording: state === 'recording',
    isTranscribing: state === 'transcribing',
  };
}
