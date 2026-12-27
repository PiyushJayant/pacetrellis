// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { App } from '../App';
import type { Booking, GoalSummary, Review } from '../lib/types';
import type { ConsoleController } from '../state/useConsoleState';
import { ApprovalsInbox } from './ApprovalsInbox';
import { ChatPanel } from './ChatPanel';
import { NewGoalDialog } from './NewGoalDialog';
import { ReviewPanel } from './ReviewPanel';

beforeAll(() => {
  if (!HTMLDialogElement.prototype.showModal) {
    HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
      this.setAttribute('open', '');
    };
  }
  if (!HTMLDialogElement.prototype.close) {
    HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
      this.removeAttribute('open');
      this.dispatchEvent(new Event('close'));
    };
  }
});

const GOAL_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1';
const BOOKING_ID = 'ffffffff-ffff-4fff-8fff-fffffffffff1';
const REVIEW_ID = '99999999-9999-4999-8999-999999999991';
const SUBJECT_ID = '11111111-1111-4111-8111-111111111111';
const TENANT_ID = '22222222-2222-4222-8222-222222222222';

function makeGoal(overrides: Partial<GoalSummary> = {}): GoalSummary {
  return {
    goal_id: GOAL_ID,
    run_id: null,
    version: 2,
    outcome: 'Finish distributed systems reading',
    state: 'active',
    deadline: '2030-01-10T12:00:00Z',
    done_count: 1,
    total: 2,
    blocker: null,
    checks_left: 95,
    ...overrides,
  };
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

function makeCtrl(overrides: Partial<ConsoleController> = {}): ConsoleController {
  return {
    trustedOrigin: true,
    accountRef: {
      current: {
        subject_id: SUBJECT_ID,
        tenant_id: TENANT_ID,
        role: 'member',
        id_token: 'tok',
        refresh_token: 'ref',
        expires_in: 3600,
        until: Date.now() + 3600_000,
      },
    },
    chatIdRef: { current: null },
    busyRef: { current: false },
    bookingsRef: { current: [] },
    focusAfterActionRef: { current: null },
    signedIn: true,
    busy: false,
    goals: [makeGoal()],
    selected: GOAL_ID,
    setSelectedSync: vi.fn(),
    filter: 'all',
    applyFilter: vi.fn(),
    approvals: [],
    bookings: [],
    inboxCleared: false,
    updatedLabel: 'Updated 2:00 PM',
    reply: '',
    setReply: vi.fn(),
    chatHistory: [],
    appendChatTurn: vi.fn(),
    noticeText: '',
    noticeError: false,
    createAlert: '',
    setCreateAlert: vi.fn(),
    deadlineZone: 'UTC',
    setDeadlineZone: vi.fn(),
    confirmState: { title: '', description: '', label: '', alert: '' },
    reviews: new Map(),
    setReview: vi.fn(),
    deleteReview: vi.fn(),
    clearCompletedReviews: vi.fn(),
    plans: new Map(),
    setPlan: vi.fn(),
    deletePlan: vi.fn(),
    goalTasks: new Map(),
    setGoalTasks: vi.fn(),
    workflowRuns: new Map(),
    setWorkflowRun: vi.fn(),
    activeTab: 'goals',
    settingsTab: 'general',
    openSection: vi.fn(),
    setSettingsTab: vi.fn(),
    preferredTimeZone: null,
    setPreferredTimeZone: vi.fn(),
    clockFormat: null,
    setClockFormat: vi.fn(),
    registerRefreshHandler: vi.fn(),
    getActiveRefreshHandler: vi.fn(() => undefined),
    role: 'member',
    timeZoneFixes: { open: false, page: null, beforeId: null },
    setTimeZoneFixes: vi.fn(),
    picker: { open: false, beforeId: null, nextBeforeId: null, tasks: [] },
    setPicker: vi.fn(),
    resetEpoch: 0,
    notice: vi.fn(),
    clear: vi.fn(),
    action: vi.fn(async (run) => {
      await run();
    }),
    authenticate: vi.fn(async () => {}),
    authorized: vi.fn(async () => ({})),
    api: vi.fn(async () => ({})),
    discardDecisions: vi.fn(),
    submitDecision: vi.fn(async () => ({})),
    refresh: vi.fn(async () => {}),
    confirmChange: vi.fn(),
    closeTimeZoneFixes: vi.fn(),
    resetPicker: vi.fn(),
    refs: {
      mainRef: createRef<HTMLElement>(),
      emailRef: createRef<HTMLInputElement>(),
      headingRef: createRef<HTMLHeadingElement>(),
      detailRef: createRef<HTMLElement>(),
      inboxRef: createRef<HTMLDivElement>(),
      messageRef: createRef<HTMLTextAreaElement>(),
      timeZoneFixesRef: createRef<HTMLDivElement>(),
      timeZoneToggleRef: createRef<HTMLButtonElement>(),
      filterSelectRef: createRef<HTMLSelectElement>(),
      createDialogRef: createRef<HTMLDialogElement>(),
      decisionDialogRef: createRef<HTMLDialogElement>(),
      taskListRef: createRef<HTMLDivElement>(),
      idsRef: createRef<HTMLInputElement>(),
    },
    ...overrides,
  } as ConsoleController;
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
    const ctrl = makeCtrl({ reviews: new Map([[goal.goal_id, review]]) });
    render(<ReviewPanel ctrl={ctrl} goal={goal} />);
    expect(
      screen.getByText('1 task remaining. 1 calendar conflict near the deadline.'),
    ).toBeInTheDocument();
  });

  it('uses plural grammar for multiple tasks and conflicts and exposes pending actions', () => {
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
      <ReviewPanel ctrl={makeCtrl({ reviews: new Map([[goal.goal_id, completed]]) })} goal={goal} />,
    );
    expect(
      screen.getByText('3 tasks remaining. 2 calendar conflicts near the deadline.'),
    ).toBeInTheDocument();

    const running: Review = { ...completed, state: 'running' };
    rerender(
      <ReviewPanel ctrl={makeCtrl({ reviews: new Map([[goal.goal_id, running]]) })} goal={goal} />,
    );
    expect(screen.getByRole('button', { name: 'Check review' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel review' })).toBeInTheDocument();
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
    const origAny = Object.getOwnPropertyDescriptor(AbortSignal, 'any');
    const origTimeout = Object.getOwnPropertyDescriptor(AbortSignal, 'timeout');
    Object.defineProperty(AbortSignal, 'any', {
      configurable: true,
      writable: true,
      value: (signals: AbortSignal[]) => signals[0],
    });
    Object.defineProperty(AbortSignal, 'timeout', {
      configurable: true,
      writable: true,
      value: () => new AbortController().signal,
    });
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
      if (origAny) Object.defineProperty(AbortSignal, 'any', origAny);
      else delete (AbortSignal as unknown as Record<string, unknown>).any;
      if (origTimeout) Object.defineProperty(AbortSignal, 'timeout', origTimeout);
      else delete (AbortSignal as unknown as Record<string, unknown>).timeout;
      vi.unstubAllGlobals();
    }
  });
});
