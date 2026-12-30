// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { App } from '../App';
import type { Booking, GoalSummary, Review } from '../lib/types';
import type { ConsoleController } from '../state/useConsoleState';
import {
  TEST_GOAL_ID as GOAL_ID,
  TEST_SUBJECT_ID as SUBJECT_ID,
  TEST_TENANT_ID as TENANT_ID,
  installDialogPolyfill,
  makeCtrl,
  makeGoal as makeBaseGoal,
  stubAbortSignalHelpers,
} from '../test-utils';
import { ApprovalsInbox } from './ApprovalsInbox';
import { ChatPanel } from './ChatPanel';
import { NewGoalDialog } from './NewGoalDialog';
import { ReviewPanel } from './ReviewPanel';

beforeAll(installDialogPolyfill);

const BOOKING_ID = 'ffffffff-ffff-4fff-8fff-fffffffffff1';
const REVIEW_ID = '99999999-9999-4999-8999-999999999991';

function makeGoal(overrides: Partial<GoalSummary> = {}): GoalSummary {
  return makeBaseGoal({
    version: 2,
    outcome: 'Finish distributed systems reading',
    total: 2,
    checks_left: 95,
    ...overrides,
  });
}

function makeBooking(overrides: Partial<Booking> = {}): Booking {
  return {
    booking_id: BOOKING_ID,
    state: 'pending',
    event_id: null,
    start: '2030-03-04T11:30:00.000Z',
    timezone: 'Asia/Kolkata',
    duration_minutes: 60,
    title: 'Study: Consensus lab',
    description: 'Deep-focus block.',
    expires_at: '2030-03-04T10:05:00Z',
    study: { goal_id: GOAL_ID, task_id: 103, version: 2 },
    ...overrides,
  };
}

describe('ReviewPanel', () => {
  it('uses singular grammar for 1 task and 1 calendar conflict', () => {
    const goal = makeGoal();
    const review: Review = {
      review_id: REVIEW_ID,
      goal_version: goal.version,
      state: 'completed',
      recommendation: 'keep',
      tasks: { remaining: 1 },
      calendar: { deadline_conflicts: 1 },
    };
    const ctrl = makeCtrl({ goals: [goal], reviews: new Map([[goal.goal_id, review]]) });
    render(<ReviewPanel ctrl={ctrl} goal={goal} />);
    expect(
      screen.getByText('1 task remaining. 1 calendar conflict near the deadline.'),
    ).toBeInTheDocument();
  });

  it('uses plural grammar for multiple tasks and conflicts and exposes pending actions', async () => {
    const goal = makeGoal();
    const completed: Review = {
      review_id: REVIEW_ID,
      goal_version: goal.version,
      state: 'completed',
      recommendation: 'reschedule',
      tasks: { remaining: 3 },
      calendar: { deadline_conflicts: 2 },
    };
    const { rerender } = render(
      <ReviewPanel
        ctrl={makeCtrl({ goals: [goal], reviews: new Map([[goal.goal_id, completed]]) })}
        goal={goal}
      />,
    );
    expect(
      screen.getByText('3 tasks remaining. 2 calendar conflicts near the deadline.'),
    ).toBeInTheDocument();

    const running: Review = { ...completed, state: 'running' };
    rerender(
      <ReviewPanel
        ctrl={makeCtrl({ goals: [goal], reviews: new Map([[goal.goal_id, running]]) })}
        goal={goal}
      />,
    );
    expect(screen.getByRole('button', { name: 'Check review' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel review' })).toBeInTheDocument();

    // A stale pending review from an older goal version must not hide starting a fresh review.
    const stale: Review = { ...completed, goal_version: goal.version - 1, state: 'running' };
    const setReview = vi.fn();
    const api = vi.fn(async () => ({
      review_id: REVIEW_ID,
      goal_version: goal.version,
      state: 'running',
      recommendation: null,
      tasks: { remaining: null },
      calendar: { deadline_conflicts: null },
    }));
    rerender(
      <ReviewPanel
        ctrl={makeCtrl({
          goals: [goal],
          reviews: new Map([[goal.goal_id, stale]]),
          setReview,
          api: api as unknown as ReturnType<typeof makeCtrl>['api'],
        })}
        goal={goal}
      />,
    );
    expect(screen.queryByRole('button', { name: 'Check review' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Run review' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        'reviews',
        { goal_id: goal.goal_id },
        true,
        expect.any(Function),
        201,
      ),
    );
  });

  it('inspects review status read-only via Refresh status without calling /advance', async () => {
    const goal = makeGoal();
    const current: Review = {
      review_id: REVIEW_ID,
      goal_version: goal.version,
      state: 'running',
      recommendation: null,
      tasks: null,
      calendar: null,
    };
    const api = vi.fn(async () => ({ ...current, state: 'completed', recommendation: 'continue', tasks: { remaining: 1 }, calendar: { deadline_conflicts: 0 } }));
    render(
      <ReviewPanel
        ctrl={makeCtrl({
          goals: [goal],
          reviews: new Map([[goal.goal_id, current]]),
          api: api as unknown as ConsoleController['api'],
        })}
        goal={goal}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Refresh status' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        `reviews/${REVIEW_ID}`,
        undefined,
        false,
        expect.any(Function),
      ),
    );
  });
});

describe('ApprovalsInbox', () => {
  it('formats secondary UTC booking time readably and preserves exact ISO in title', () => {
    const booking = makeBooking();
    const confirmChange = vi.fn();
    const ctrl = makeCtrl({ bookings: [booking], confirmChange });
    render(<ApprovalsInbox ctrl={ctrl} />);

    const detail = screen.getByTitle('2030-03-04T11:30:00.000Z');
    expect(detail.textContent).toContain('UTC');
    expect(detail.textContent).not.toContain('2030-03-04T11:30:00.000Z');
    expect(detail.textContent).not.toContain('Start in UTC');

    fireEvent.click(screen.getByRole('button', { name: 'Book event' }));
    expect(confirmChange).toHaveBeenCalledOnce();
    expect(confirmChange.mock.calls[0][1]).toContain('2030-03-04T11:30:00.000Z');
  });

  it('shows empty and cleared states cleanly', () => {
    const { rerender } = render(<ApprovalsInbox ctrl={makeCtrl()} />);
    expect(screen.getByText('No changes waiting for your approval.')).toBeInTheDocument();
    rerender(<ApprovalsInbox ctrl={makeCtrl({ inboxCleared: true })} />);
    expect(screen.getByText('Refresh to check for pending changes.')).toBeInTheDocument();
  });

  it('groups bookings, task updates, and destructive deletions with resolved target titles', async () => {
    const confirmChange = vi.fn();
    const openSection = vi.fn();
    const submitDecision = vi.fn(async () => ({
      approval_id: '22222222-2222-4222-8222-222222222221',
      state: 'approved',
      operation: 'delete_task',
      ids: [7],
      status: null,
      expires_at: '2030-03-04T10:05:00Z',
    }));
    const ctrl = makeCtrl({
      bookings: [makeBooking()],
      approvals: [
        {
          approval_id: '22222222-2222-4222-8222-222222222222',
          state: 'pending',
          operation: 'update_task_status',
          ids: [5],
          status: 'done',
          expires_at: '2030-03-04T10:05:00Z',
          targets: [{ id: 5, title: 'Read chapter 5', kind: 'task' }],
        },
        {
          approval_id: '22222222-2222-4222-8222-222222222221',
          state: 'pending',
          operation: 'delete_task',
          ids: [7],
          status: null,
          expires_at: '2030-03-04T10:05:00Z',
          targets: [{ id: 7, title: 'Old scratch task', kind: 'task' }],
        },
      ],
      confirmChange,
      openSection,
      submitDecision: submitDecision as unknown as ConsoleController['submitDecision'],
    });
    render(<ApprovalsInbox ctrl={ctrl} />);
    expect(screen.getByRole('group', { name: 'Calendar bookings' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Task updates' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Destructive deletions' })).toBeInTheDocument();
    expect(screen.getByText('Task #5: Read chapter 5')).toBeInTheDocument();
    expect(screen.getByText('Task #7: Old scratch task')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(confirmChange).toHaveBeenCalledOnce();
    await confirmChange.mock.calls[0][3]();
    expect(submitDecision).toHaveBeenCalledWith(
      'approvals/22222222-2222-4222-8222-222222222221/approve',
      { confirmation: 'APPROVE' },
      true,
      expect.any(Function),
    );

    fireEvent.click(screen.getByRole('button', { name: 'Fix missing event time zones' }));
    expect(openSection).toHaveBeenCalledWith('settings', 'calendar');
  });
});

describe('ChatPanel', () => {
  it('renders earlier turns in #chat-history while keeping latest reply exclusively in #reply', () => {
    const ctrl = makeCtrl({
      reply: 'Second answer',
      chatHistory: [
        { id: 1, prompt: 'First question', reply: 'First answer' },
        { id: 2, prompt: 'Second question', reply: 'Second answer' },
      ],
    });
    const { container } = render(<ChatPanel ctrl={ctrl} />);
    const history = container.querySelector('#chat-history');
    expect(history).toBeInTheDocument();
    expect(history?.textContent).toContain('First question');
    expect(history?.textContent).toContain('First answer');
    expect(history?.textContent).not.toContain('Second answer');

    const reply = container.querySelector('#reply');
    expect(reply).toHaveAttribute('aria-live', 'polite');
    expect(reply).toHaveAttribute('aria-atomic', 'true');
    expect(reply?.textContent).toBe('Second answer');
  });

  it('preserves earlier history when latest reply is cleared after an interrupted send', () => {
    const ctrl = makeCtrl({
      reply: '',
      chatHistory: [{ id: 1, prompt: 'Earlier prompt', reply: 'Earlier reply' }],
    });
    const { container } = render(<ChatPanel ctrl={ctrl} />);
    expect(container.querySelector('#chat-history')?.textContent).toContain('Earlier reply');
    expect(container.querySelector('#reply')?.textContent).toBe('');
  });

  it('lazily loads recent chats, resumes turns, and resets with New chat', async () => {
    const replaceChatSession = vi.fn();
    const notice = vi.fn();
    const sessionId = 'session_alpha_1';
    const shortId = 'chat-1';
    const authorized = vi.fn(async (path: string) => {
      if (path.endsWith('/sessions')) {
        return [
          { id: sessionId, lastUpdateTime: 1893456000 },
          { id: shortId, lastUpdateTime: 1893455000 },
        ];
      }
      return {
        id: sessionId,
        events: [
          { content: { role: 'user', parts: [{ text: 'Saved prompt' }] } },
          {
            content: {
              role: 'model',
              parts: [{ thought: true, text: 'secret' }, { text: 'Saved reply' }],
            },
          },
        ],
      };
    });
    render(
      <ChatPanel
        ctrl={makeCtrl({
          authorized: authorized as unknown as ConsoleController['authorized'],
          replaceChatSession,
          notice,
          chatHistory: [{ id: 1, prompt: 'Old', reply: 'Reply' }],
        })}
      />,
    );
    expect(authorized).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Recent chats' }));
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Resume' })).toHaveLength(2));
    expect(screen.getByText(sessionId)).toBeInTheDocument();
    expect(screen.getByText(shortId)).toBeInTheDocument();
    expect(screen.getByTitle(sessionId)).toHaveTextContent(sessionId);
    expect(screen.queryByText(/…/)).not.toBeInTheDocument();

    fireEvent.click(screen.getAllByRole('button', { name: 'Resume' })[0]);
    await waitFor(() =>
      expect(replaceChatSession).toHaveBeenCalledWith(sessionId, [
        { id: 1, prompt: 'Saved prompt', reply: 'Saved reply' },
      ]),
    );

    fireEvent.click(screen.getByRole('button', { name: 'New chat' }));
    expect(replaceChatSession).toHaveBeenCalledWith(null, []);
    expect(notice).toHaveBeenCalledWith('Started a new conversation.');
  });

  it('hides Dictate when Web Speech API is unavailable', () => {
    const win = window as unknown as {
      SpeechRecognition?: unknown;
      webkitSpeechRecognition?: unknown;
    };
    const orig = win.SpeechRecognition;
    const origWebkit = win.webkitSpeechRecognition;
    delete win.SpeechRecognition;
    delete win.webkitSpeechRecognition;
    try {
      render(<ChatPanel ctrl={makeCtrl()} />);
      expect(screen.queryByRole('button', { name: /Dictate|Stop voice/ })).not.toBeInTheDocument();
    } finally {
      if (orig !== undefined) win.SpeechRecognition = orig;
      if (origWebkit !== undefined) win.webkitSpeechRecognition = origWebkit;
    }
  });

  it('dictates interim and final text without auto-sending and aborts on send, reset, and error', async () => {
    const instances: FakeRecognition[] = [];
    class FakeRecognition {
      continuous = false;
      interimResults = false;
      maxAlternatives = 0;
      lang = '';
      onresult: ((e: unknown) => void) | null = null;
      onerror: ((e: unknown) => void) | null = null;
      onend: (() => void) | null = null;
      start = vi.fn();
      stop = vi.fn();
      abort = vi.fn();
      constructor() {
        instances.push(this);
      }
    }
    const win = window as unknown as { SpeechRecognition?: unknown };
    const orig = win.SpeechRecognition;
    win.SpeechRecognition = FakeRecognition;
    const authorized = vi.fn();
    const notice = vi.fn();
    const replaceChatSession = vi.fn();
    try {
      const baseCtrl = makeCtrl({
        authorized: authorized as unknown as ConsoleController['authorized'],
        notice,
        replaceChatSession,
        chatHistory: [{ id: 1, prompt: 'Existing', reply: 'Answer' }],
      });
      const { container, rerender } = render(<ChatPanel ctrl={baseCtrl} />);
      const input = container.querySelector('#message') as HTMLTextAreaElement;
      input.value = 'Plan';

      fireEvent.click(screen.getByRole('button', { name: 'Dictate message' }));
      expect(instances).toHaveLength(1);
      expect(instances[0].start).toHaveBeenCalledOnce();
      expect(instances[0].continuous).toBe(true);
      expect(instances[0].interimResults).toBe(true);
      expect(screen.getByRole('button', { name: 'Stop voice dictation' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );

      act(() => {
        instances[0].onresult?.({
          resultIndex: 0,
          results: [{ isFinal: false, length: 1, 0: { transcript: 'my week' } }],
        });
      });
      await waitFor(() =>
        expect(screen.getByRole('status')).toHaveTextContent('Listening: my week'),
      );
      expect(input.value).toBe('Plan');
      expect(authorized).not.toHaveBeenCalled();

      act(() => {
        instances[0].onresult?.({
          resultIndex: 0,
          results: [{ isFinal: true, length: 1, 0: { transcript: 'my study week' } }],
        });
      });
      expect(input.value).toBe('Plan my study week');
      expect(authorized).not.toHaveBeenCalled();

      fireEvent.click(screen.getByRole('button', { name: 'Stop voice dictation' }));
      expect(instances[0].stop).toHaveBeenCalledOnce();
      expect(screen.getByRole('button', { name: 'Send' })).toBeDisabled();
      act(() => {
        instances[0].onresult?.({
          resultIndex: 0,
          results: [{ isFinal: true, length: 1, 0: { transcript: 'please' } }],
        });
        instances[0].onend?.();
      });
      expect(input.value).toBe('Plan my study week please');
      expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
      expect(screen.getByRole('button', { name: 'Dictate message' })).toHaveAttribute(
        'aria-pressed',
        'false',
      );

      // Error handling surfaces message and stops listening.
      fireEvent.click(screen.getByRole('button', { name: 'Dictate message' }));
      act(() => {
        instances[1].onerror?.({ error: 'not-allowed' });
      });
      expect(instances[1].abort).toHaveBeenCalledOnce();
      expect(notice).toHaveBeenCalledWith(expect.stringMatching(/denied/i), true);

      // New chat aborts active dictation.
      fireEvent.click(screen.getByRole('button', { name: 'Dictate message' }));
      fireEvent.click(screen.getByRole('button', { name: 'New chat' }));
      expect(instances[2].abort).toHaveBeenCalledOnce();

      // Submitting the form aborts active dictation.
      fireEvent.click(screen.getByRole('button', { name: 'Dictate message' }));
      fireEvent.submit(container.querySelector('#chat') as HTMLFormElement);
      expect(instances[3].abort).toHaveBeenCalledOnce();

      // Sign-out / resetEpoch bump aborts active dictation.
      fireEvent.click(screen.getByRole('button', { name: 'Dictate message' }));
      rerender(<ChatPanel ctrl={{ ...baseCtrl, resetEpoch: 1 }} />);
      await waitFor(() => expect(instances[4].abort).toHaveBeenCalledOnce());

      fireEvent.click(screen.getByRole('button', { name: 'Dictate message' }));
      const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
      try {
        fireEvent(document, new Event('visibilitychange'));
        expect(instances[5].abort).toHaveBeenCalledOnce();
        expect(instances[5].onresult).toBeNull();
      } finally {
        hidden.mockRestore();
      }
    } finally {
      if (orig === undefined) delete win.SpeechRecognition;
      else win.SpeechRecognition = orig;
    }
  });
});

describe('NewGoalDialog', () => {
  it('renders pinned footer buttons inside .dialog-footer and validates duplicate task IDs', () => {
    const notice = vi.fn();
    const ctrl = makeCtrl({
      notice,
      picker: {
        open: true,
        beforeId: null,
        nextBeforeId: null,
        tasks: [{ task_id: 101, title: 'Read chapter 5', status: 'in_progress' }],
      },
    });
    const { container } = render(<NewGoalDialog ctrl={ctrl} />);
    const dialog = container.querySelector('#create') as HTMLDialogElement;
    dialog.showModal();
    const footer = container.querySelector('.dialog-footer');
    expect(footer).toBeInTheDocument();
    expect(footer).toContainElement(screen.getByRole('button', { name: 'Cancel' }));
    expect(footer).toContainElement(screen.getByRole('button', { name: 'Create goal' }));

    const outcome = container.querySelector('#outcome') as HTMLTextAreaElement;
    const ids = container.querySelector('#ids') as HTMLInputElement;
    const deadline = container.querySelector('#deadline') as HTMLInputElement;
    outcome.value = 'Finish reading';
    ids.value = '5, 5';
    deadline.value = '2030-06-01T10:00';
    fireEvent.submit(container.querySelector('#new-goal') as HTMLFormElement);

    expect(notice).toHaveBeenCalledWith(
      'Enter a goal and up to 32 distinct, positive task IDs.',
      true,
    );
  });

  it('submits custom source_request and check_interval_seconds from Advanced options', async () => {
    const api = vi.fn(async (_p, body) => ({
      goal_id: GOAL_ID,
      version: 1,
      state: 'active',
      ...(body as object),
    }));
    const { container } = render(
      <NewGoalDialog
        ctrl={makeCtrl({
          api: api as unknown as ConsoleController['api'],
          deadlineZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
        })}
      />,
    );
    (container.querySelector('#outcome') as HTMLTextAreaElement).value = 'Learn Rust';
    (container.querySelector('#ids') as HTMLInputElement).value = '7, 8';
    (container.querySelector('#deadline') as HTMLInputElement).value = '2030-06-01T10:00';
    (container.querySelector('#source-request') as HTMLTextAreaElement).value = 'User original ask';
    (container.querySelector('#check-interval') as HTMLInputElement).value = '1800';
    fireEvent.submit(container.querySelector('#new-goal') as HTMLFormElement);

    await waitFor(() =>
      expect(api).toHaveBeenCalledWith(
        'task-goals',
        expect.objectContaining({
          outcome: 'Learn Rust',
          source_request: 'User original ask',
          task_ids: [7, 8],
          check_interval_seconds: 1800,
        }),
        true,
        expect.any(Function),
        201,
      ),
    );
  });
});

describe('App session chat lifecycle', () => {
  it('appends completed turns across sends and wipes chat history on sign-out', async () => {
    let callCount = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === '/auth/sign-in') {
        return new Response(
          JSON.stringify({
            subject_id: SUBJECT_ID,
            tenant_id: TENANT_ID,
            role: 'member',
            id_token: 'id-tok',
            refresh_token: 'ref-tok',
            expires_in: 3600,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url === '/api/console/overview') {
        return new Response(
          JSON.stringify({ goals: [makeGoal()], updated_at: '2030-01-01T12:00:00Z' }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url === '/api/approvals') {
        return new Response(JSON.stringify({ approvals: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url === '/api/bookings') {
        return new Response(JSON.stringify({ bookings: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.endsWith('/sessions')) {
        return new Response(JSON.stringify({ id: 'session_1' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url === '/run_sse') {
        callCount += 1;
        const text = `Reply ${callCount}`;
        const sse = `data: ${JSON.stringify({ content: { role: 'model', parts: [{ text }] }, partial: false })}\n\n`;
        return new Response(sse, {
          status: 200,
          headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        });
      }
      return new Response('{}', { status: 404 });
    });

    vi.stubGlobal('fetch', fetchMock);
    const restore = stubAbortSignalHelpers();
    try {
      const { container } = render(<App />);
      fireEvent.change(screen.getByLabelText('Email address'), {
        target: { value: 'member@example.test' },
      });
      fireEvent.change(screen.getByLabelText('Password'), {
        target: { value: 'synthetic-password' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));

      await waitFor(() => {
        expect(container.querySelector('#workspace')).not.toHaveAttribute('hidden');
      });
      expect((screen.getByLabelText('Password') as HTMLInputElement).value).toBe('');

      const message = screen.getByLabelText('Ask your assistant') as HTMLTextAreaElement;
      message.value = 'Turn one';
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      await waitFor(() => {
        expect(container.querySelector('#reply')?.textContent).toBe('Reply 1');
      });

      message.value = 'Turn two';
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
      await waitFor(() => {
        expect(container.querySelector('#reply')?.textContent).toBe('Reply 2');
      });
      expect(container.querySelector('#chat-history')?.textContent).toContain('Turn one');
      expect(container.querySelector('#chat-history')?.textContent).toContain('Reply 1');

      fireEvent.click(screen.getByRole('button', { name: 'Account menu (Member)' }));
      fireEvent.click(screen.getByRole('menuitem', { name: 'Sign out' }));
      await waitFor(() => {
        expect(container.querySelector('#workspace')).toHaveAttribute('hidden');
      });
      expect(container.querySelector('#profile-menu')).toHaveAttribute('hidden');
      expect(container.querySelector('#chat-history')).toBeNull();
      expect(container.querySelector('#reply')?.textContent).toBe('');
    } finally {
      restore();
      vi.unstubAllGlobals();
    }
  });
});
