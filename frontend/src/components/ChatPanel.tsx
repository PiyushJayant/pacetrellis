import { type FormEvent, type KeyboardEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { APP_NAME } from '../config';
import { RequestError } from '../lib/errors';
import {
  type SpeechRecognitionLike,
  appendTranscript,
  getSpeechRecognitionConstructor,
  speechErrorMessage,
} from '../lib/speech';
import { formatDate } from '../lib/time';
import type { SessionDetail, SessionSummary } from '../lib/types';
import { pathId } from '../lib/validators';
import {
  extractChatTurns,
  validSessionDetail,
  validSessionList,
} from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';
import { MicIcon, SendIcon, SquareIcon } from './Icons';

const MESSAGE_MAX_LENGTH = 4000;

export function ChatPanel({ ctrl }: { ctrl: ConsoleController }) {
  const formRef = useRef<HTMLFormElement>(null);
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const speechCtor = useMemo(() => getSpeechRecognitionConstructor(), []);
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const [sessions, setSessions] = useState<SessionSummary[] | null>(null);
  const [voice, setVoice] = useState<'idle' | 'listening' | 'stopping'>('idle');
  const listening = voice === 'listening';
  const [interimText, setInterimText] = useState('');
  const disabled = ctrl.busy || !ctrl.trustedOrigin;

  const stopDictation = useCallback((mode: 'stop' | 'abort') => {
    const active = recognitionRef.current;
    if (active && mode === 'stop') {
      // stop() can deliver one last final result before the end event.
      setVoice('stopping');
      try {
        active.stop();
        return;
      } catch {
        // If the browser has already stopped, release the recognizer below.
      }
    }
    recognitionRef.current = null;
    if (active) {
      active.onresult = null;
      active.onerror = null;
      active.onend = null;
      try {
        active.abort();
      } catch {
        // Ignore browser state errors when recognition has already ended.
      }
    }
    setVoice('idle');
    setInterimText('');
  }, []);

  useEffect(() => {
    setSessionsOpen(false);
    setSessions(null);
    stopDictation('abort');
  }, [ctrl.resetEpoch, ctrl.signedIn, stopDictation]);

  useEffect(() => {
    if (disabled || ctrl.activeTab !== 'goals') stopDictation('abort');
  }, [disabled, ctrl.activeTab, stopDictation]);

  useEffect(() => {
    const onVisibilityChange = () => {
      if (document.hidden) stopDictation('abort');
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      stopDictation('abort');
    };
  }, [stopDictation]);

  const startDictation = () => {
    const activeCtor = getSpeechRecognitionConstructor();
    if (!activeCtor || disabled || document.hidden || ctrl.activeTab !== 'goals') return;
    if (recognitionRef.current) {
      stopDictation('stop');
      return;
    }
    let recognition: SpeechRecognitionLike;
    try {
      recognition = new activeCtor();
    } catch {
      ctrl.notice('Unable to start voice dictation. Check microphone permissions and try again.', true);
      return;
    }
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.maxAlternatives = 1;
    recognition.lang = navigator.language || document.documentElement.lang || 'en-US';
    recognition.onresult = (event) => {
      if (recognitionRef.current !== recognition) return;
      const finals: string[] = [];
      const interims: string[] = [];
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const result = event.results[i];
        const text = result?.[0]?.transcript ?? '';
        if (!text) continue;
        if (result.isFinal) finals.push(text);
        else interims.push(text);
      }
      if (finals.length > 0 && ctrl.refs.messageRef.current) {
        const messageEl = ctrl.refs.messageRef.current;
        const appended = appendTranscript(
          messageEl.value,
          finals.join(' '),
          MESSAGE_MAX_LENGTH,
        );
        messageEl.value = appended.value;
        if (appended.truncated) {
          stopDictation('abort');
          ctrl.notice('Message reached the 4,000-character limit.', true);
          return;
        }
      }
      setInterimText(interims.join(' ').replaceAll('\0', '').trim());
    };
    recognition.onerror = (event) => {
      if (recognitionRef.current !== recognition) return;
      const msg = speechErrorMessage(event.error);
      stopDictation('abort');
      if (msg) ctrl.notice(msg, true);
    };
    recognition.onend = () => {
      if (recognitionRef.current !== recognition) return;
      recognitionRef.current = null;
      setVoice('idle');
      setInterimText('');
    };
    recognitionRef.current = recognition;
    setInterimText('');
    try {
      recognition.start();
      setVoice('listening');
    } catch {
      stopDictation('abort');
      ctrl.notice('Unable to start voice dictation. Check microphone permissions and try again.', true);
    }
  };

  const loadSessions = () => {
    const account = ctrl.accountRef.current;
    if (!account) return;
    void ctrl.action(async () => {
      const list = await ctrl.authorized<SessionSummary[]>(
        '/apps/' + APP_NAME + '/users/' + pathId(account.subject_id) + '/sessions',
        undefined,
        false,
        false,
        validSessionList,
      );
      const sorted = [...list].sort(
        (a, b) => (b.lastUpdateTime ?? 0) - (a.lastUpdateTime ?? 0),
      );
      setSessions(sorted);
      setSessionsOpen(true);
      return sorted.length
        ? `Loaded ${sorted.length} saved conversation${sorted.length === 1 ? '' : 's'}.`
        : 'No saved conversations yet.';
    });
  };

  const resumeSession = (sessionId: string) => {
    const account = ctrl.accountRef.current;
    if (!account) return;
    stopDictation('abort');
    void ctrl.action(async () => {
      const detail = await ctrl.authorized<SessionDetail>(
        '/apps/' +
          APP_NAME +
          '/users/' +
          pathId(account.subject_id) +
          '/sessions/' +
          pathId(sessionId),
        undefined,
        false,
        false,
        (res) => validSessionDetail(res, sessionId),
      );
      const turns = extractChatTurns(detail.events);
      ctrl.replaceChatSession(sessionId, turns);
      setSessionsOpen(false);
      return turns.length
        ? `Loaded ${turns.length} conversation turn${turns.length === 1 ? '' : 's'}.`
        : 'Resumed conversation.';
    });
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.nativeEvent.isComposing && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      formRef.current?.requestSubmit();
    }
  };

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (voice === 'stopping') return;
    stopDictation('abort');
    const messageEl = ctrl.refs.messageRef.current;
    const account = ctrl.accountRef.current;
    const text = messageEl?.value.trim() ?? '';
    if (!text || !account) return;
    void ctrl.action(async () => {
      ctrl.setReply('');
      const userId = account.subject_id;
      if (!ctrl.chatIdRef.current) {
        const result = await ctrl.authorized<{ id?: unknown }>(
          '/apps/' + APP_NAME + '/users/' + pathId(userId) + '/sessions',
          {},
        );
        if (typeof result?.id !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(result.id)) {
          throw new RequestError('Unable to start your conversation.');
        }
        ctrl.chatIdRef.current = result.id;
      }
      const replyText = await ctrl.authorized<string>(
        '/run_sse',
        {
          appName: APP_NAME,
          userId,
          sessionId: ctrl.chatIdRef.current,
          streaming: true,
          newMessage: { role: 'user', parts: [{ text }] },
        },
        true,
        true,
      );
      ctrl.appendChatTurn(text, replyText);
      if (messageEl) messageEl.value = '';
      await ctrl.refresh();
    });
  };

  const latest = ctrl.reply ? ctrl.chatHistory[ctrl.chatHistory.length - 1] : undefined;
  const earlier = ctrl.reply ? ctrl.chatHistory.slice(0, -1) : ctrl.chatHistory;
  const hasSession = Boolean(ctrl.chatIdRef.current || ctrl.chatHistory.length);

  return (
    <form ref={formRef} id="chat" autoComplete="off" onSubmit={onSubmit}>
      <div className="between">
        <label htmlFor="message">Ask your assistant</label>
        <div className="row">
          <button
            type="button"
            className="plain"
            aria-expanded={sessionsOpen}
            disabled={disabled}
            onClick={() => {
              if (sessionsOpen) setSessionsOpen(false);
              else loadSessions();
            }}
          >
            {sessionsOpen ? 'Hide chats' : 'Recent chats'}
          </button>
          {hasSession && (
            <button
              type="button"
              className="plain"
              disabled={disabled}
              onClick={() => {
                stopDictation('abort');
                ctrl.replaceChatSession(null, []);
                ctrl.notice('Started a new conversation.');
              }}
            >
              New chat
            </button>
          )}
        </div>
      </div>
      {sessionsOpen && sessions && (
        <div className="chat-sessions" aria-label="Saved conversations">
          {!sessions.length ? (
            <small>No saved conversations yet.</small>
          ) : (
            <ul className="data-list">
              {sessions.map((session) => (
                <li key={session.id} className="data-item">
                  <div className="between">
                    <span className="id-text" title={session.id}>
                      <bdi>{session.id}</bdi>
                    </span>
                    <button
                      type="button"
                      className="plain"
                      disabled={disabled}
                      onClick={() => resumeSession(session.id)}
                    >
                      Resume
                    </button>
                  </div>
                  {session.lastUpdateTime !== undefined && (
                    <small>
                      Updated {formatDate(new Date(session.lastUpdateTime * 1000).toISOString())}
                    </small>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <textarea
        ref={ctrl.refs.messageRef}
        id="message"
        rows={2}
        maxLength={MESSAGE_MAX_LENGTH}
        required
        aria-describedby="chat-help"
        disabled={disabled}
        onKeyDown={onKeyDown}
      />
      {voice !== 'idle' && (
        <small className="voice-status" role="status" aria-live="polite">
          {voice === 'stopping' ? (
            'Finishing dictation\u2026'
          ) : interimText ? (
            <>
              Listening: <bdi>{interimText}</bdi>
            </>
          ) : (
            'Listening…'
          )}
        </small>
      )}
      <div className="between">
        <small id="chat-help">
          {speechCtor
            ? 'Ctrl or ⌘ + Enter to send. Dictate fills this box for review using browser speech recognition. Review proposed changes in Approvals.'
            : 'Ctrl or ⌘ + Enter to send. Review proposed changes in Approvals.'}
        </small>
        <div className="row chat-actions">
          {speechCtor && (
            <button
              type="button"
              id="dictate"
              className={listening ? 'voice-active icon-only' : 'icon-only'}
              aria-label={listening ? 'Stop voice dictation' : 'Dictate message'}
              aria-pressed={listening}
              title={
                listening
                  ? 'Stop listening'
                  : 'Dictate into message box (uses browser speech recognition)'
              }
              disabled={voice === 'stopping' || (disabled && !listening)}
              onClick={startDictation}
            >
              {listening ? <SquareIcon /> : <MicIcon />}
            </button>
          )}
          <button
            id="send"
            type="submit"
            className="primary icon-only"
            aria-label="Send"
            title="Send (Ctrl or ⌘ + Enter)"
            aria-keyshortcuts="Control+Enter Meta+Enter"
            disabled={disabled || voice === 'stopping'}
          >
            <SendIcon />
          </button>
        </div>
      </div>
      {earlier.length > 0 && (
        <ol id="chat-history" className="chat-history" aria-label="Conversation history">
          {earlier.map((turn) => (
            <li key={turn.id} className="chat-turn">
              {turn.prompt && (
                <p className="chat-prompt">
                  <bdi>{turn.prompt}</bdi>
                </p>
              )}
              <p className="chat-reply-text">
                <bdi>{turn.reply}</bdi>
              </p>
            </li>
          ))}
        </ol>
      )}
      {latest && (
        <p className="chat-prompt chat-latest-prompt">
          <bdi>{latest.prompt}</bdi>
        </p>
      )}
      <p id="reply" aria-live="polite" aria-atomic="true">
        {ctrl.reply}
      </p>
    </form>
  );
}

