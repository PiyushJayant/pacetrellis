import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from 'react';
import { APP_NAME } from '../config';
import { RequestError } from '../lib/errors';
import { formatDate } from '../lib/time';
import type { SessionDetail, SessionSummary } from '../lib/types';
import { pathId } from '../lib/validators';
import {
  extractChatTurns,
  validSessionDetail,
  validSessionList,
} from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';
import { SendIcon } from './Icons';

export function ChatPanel({ ctrl }: { ctrl: ConsoleController }) {
  const formRef = useRef<HTMLFormElement>(null);
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const [sessions, setSessions] = useState<SessionSummary[] | null>(null);
  const disabled = ctrl.busy || !ctrl.trustedOrigin;

  useEffect(() => {
    setSessionsOpen(false);
    setSessions(null);
  }, [ctrl.resetEpoch, ctrl.signedIn]);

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
        maxLength={4000}
        required
        aria-describedby="chat-help"
        disabled={disabled}
        onKeyDown={onKeyDown}
      />
      <div className="between">
        <small id="chat-help">Ctrl or ⌘ + Enter to send. Review proposed changes in Approvals.</small>
        <button
          id="send"
          type="submit"
          className="primary icon-btn"
          aria-keyshortcuts="Control+Enter Meta+Enter"
          disabled={disabled}
        >
          <SendIcon />
          <span>Send</span>
        </button>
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

