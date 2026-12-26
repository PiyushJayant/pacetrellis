import { type FormEvent, type KeyboardEvent, useRef } from 'react';
import { APP_NAME } from '../config';
import { RequestError } from '../lib/errors';
import { pathId } from '../lib/validators';
import type { ConsoleController } from '../state/useConsoleState';

export function ChatPanel({ ctrl }: { ctrl: ConsoleController }) {
  const formRef = useRef<HTMLFormElement>(null);
  const disabled = ctrl.busy || !ctrl.trustedOrigin;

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
      ctrl.setReply(replyText);
      if (messageEl) messageEl.value = '';
      await ctrl.refresh();
    });
  };

  return (
    <form ref={formRef} id="chat" autoComplete="off" onSubmit={onSubmit}>
      <label htmlFor="message">Ask your assistant</label>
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
          className="primary"
          aria-keyshortcuts="Control+Enter Meta+Enter"
          disabled={disabled}
        >
          Send
        </button>
      </div>
      <p id="reply" aria-live="polite" aria-atomic="true">
        {ctrl.reply}
      </p>
    </form>
  );
}
