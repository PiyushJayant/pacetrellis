export interface SpeechRecognitionAlternativeLike {
  readonly transcript: string;
}

export interface SpeechRecognitionResultLike {
  readonly isFinal: boolean;
  readonly length: number;
  readonly [index: number]: SpeechRecognitionAlternativeLike;
}

export interface SpeechRecognitionResultListLike {
  readonly length: number;
  readonly [index: number]: SpeechRecognitionResultLike;
}

export interface SpeechRecognitionEventLike {
  readonly resultIndex: number;
  readonly results: SpeechRecognitionResultListLike;
}

export interface SpeechRecognitionErrorEventLike {
  readonly error: string;
}

export interface SpeechRecognitionLike {
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  lang: string;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}

export type SpeechRecognitionConstructor = new () => SpeechRecognitionLike;

interface SpeechWindow extends Window {
  SpeechRecognition?: SpeechRecognitionConstructor;
  webkitSpeechRecognition?: SpeechRecognitionConstructor;
}

export function getSpeechRecognitionConstructor(): SpeechRecognitionConstructor | null {
  if (typeof window === 'undefined') return null;
  const win = window as SpeechWindow;
  const ctor = win.SpeechRecognition ?? win.webkitSpeechRecognition;
  return typeof ctor === 'function' ? ctor : null;
}

export function appendTranscript(
  existing: string,
  transcript: string,
  maxLength = 4000,
): { value: string; truncated: boolean } {
  const cleaned = transcript.replaceAll('\0', '').trim();
  if (!cleaned) {
    return { value: existing.slice(0, maxLength), truncated: existing.length > maxLength };
  }
  const needsSpace = existing.length > 0 && !/\s$/.test(existing);
  const combined = needsSpace ? `${existing} ${cleaned}` : `${existing}${cleaned}`;
  if (combined.length > maxLength) {
    return { value: combined.slice(0, maxLength), truncated: true };
  }
  return { value: combined, truncated: false };
}

export function speechErrorMessage(error: string): string {
  switch (error) {
    case 'aborted':
      return '';
    case 'not-allowed':
    case 'service-not-allowed':
      return 'Microphone access was denied. Allow microphone access in your browser to dictate.';
    case 'audio-capture':
      return 'No microphone was found. Check your audio input device and try again.';
    case 'no-speech':
      return 'No speech was detected. Try dictating again.';
    case 'network':
      return 'Speech recognition could not reach the browser service. Check your connection.';
    case 'language-not-supported':
      return 'Voice dictation is not available for this browser language.';
    default:
      return 'Voice dictation stopped unexpectedly. You can keep typing or try again.';
  }
}
