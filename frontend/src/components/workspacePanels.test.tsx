// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createRef } from 'react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { App } from '../App';
import type { GoalSummary, WorkflowRun } from '../lib/types';
import type { ConsoleController } from '../state/useConsoleState';
import { ActivityFeed } from './ActivityFeed';
import { GoalDetail } from './GoalDetail';
import { MemoryPanel } from './MemoryPanel';
import { NotificationSettingsPanel } from './NotificationSettingsPanel';
import { PrivacyPanel } from './PrivacyPanel';
import { SearchPanel } from './SearchPanel';
import { TeamPanel } from './TeamPanel';
import { WorkflowPanel } from './WorkflowPanel';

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

const SUBJECT_ID = '11111111-1111-4111-8111-111111111111';
const OTHER_SUBJECT_ID = '33333333-3333-4333-8333-333333333333';
const TENANT_ID = '22222222-2222-4222-8222-222222222222';
const GOAL_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1';
const RUN_ID = 'dddddddd-dddd-4ddd-8ddd-ddddddddddd1';
const INV_ID = '77777777-7777-4777-8777-777777777777';
const REQ_ID = '66666666-6666-4666-8666-666666666666';

type ApiArgs = [
  path: string,
  body?: unknown,
  keyed?: boolean,
  verify?: (result: unknown) => boolean,
  status?: number,
  options?: { method?: string; handle403?: (detail: unknown) => string | undefined },
];

function mockApi(fn: (...args: ApiArgs) => Promise<unknown>) {
  const spy = vi.fn<(...args: ApiArgs) => Promise<unknown>>(fn);
  return { spy, api: spy as unknown as ConsoleController['api'] };
}

function makeGoal(overrides: Partial<GoalSummary> = {}): GoalSummary {
  return {
    goal_id: GOAL_ID,
    run_id: null,
    version: 1,
    outcome: 'Ship quarterly milestone',
    state: 'active',
    deadline: '2030-01-10T12:00:00Z',
    done_count: 1,
    total: 3,
    blocker: null,
    checks_left: 90,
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

describe('GoalDetail', () => {
  it('hides checks left on completed goals, links blockers to Settings, and loads tasks lazily', async () => {
    const openSection = vi.fn();
    const setGoalTasks = vi.fn();
    const { api } = mockApi(async () => ({
      goal_id: GOAL_ID,
      tasks: [
        { task_id: 10, title: 'Read chapter 1', status: 'done' },
        { task_id: 11, title: null, status: 'missing' },
      ],
    }));

    const { rerender } = render(
      <GoalDetail
        ctrl={makeCtrl({ api, openSection, setGoalTasks })}
        focus={makeGoal({ state: 'completed', checks_left: 42 })}
      />,
    );
    expect(screen.queryByText(/checks left/)).toBeNull();

    const blockedGoal = makeGoal({ blocker: 'missing_task' });
    rerender(
      <GoalDetail
        ctrl={makeCtrl({
          api,
          openSection,
          setGoalTasks,
          goalTasks: new Map([[GOAL_ID, [{ task_id: 11, title: null, status: 'missing' }]]]),
        })}
        focus={blockedGoal}
      />,
    );
    expect(screen.getByText('Missing task')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Inspect tasks' }));
    await waitFor(() => expect(setGoalTasks).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole('button', { name: 'Refresh tasks' }));
    await waitFor(() =>
      expect(setGoalTasks).toHaveBeenCalledWith(GOAL_ID, [
        { task_id: 10, title: 'Read chapter 1', status: 'done' },
        { task_id: 11, title: null, status: 'missing' },
      ]),
    );
  });
});

describe('WorkflowPanel', () => {
  it('shows human-friendly template names and confirmation-gates launch', async () => {
    const { spy, api } = mockApi(async (path: string) => {
      if (path === 'skills') {
        return {
          templates: [
            { skill: 'learning-sequence/v1', description: 'Follow each task in order.' },
          ],
        };
      }
      return {
        run_id: RUN_ID,
        goal_id: GOAL_ID,
        skill: 'learning-sequence/v1',
        state: 'active',
        version: 1,
        steps: [{ task_id: 1, depends_on: [], title: 'Setup notes' }],
      };
    });
    const confirmChange = vi.fn();
    render(<WorkflowPanel ctrl={makeCtrl({ api, confirmChange })} goal={makeGoal()} />);

    fireEvent.click(screen.getByRole('button', { name: 'Browse templates' }));
    await waitFor(() => expect(screen.getByText('Sequential order')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: 'Launch' }));
    expect(confirmChange).toHaveBeenCalledOnce();
    await confirmChange.mock.calls[0][3]();
    expect(spy).toHaveBeenCalledWith(
      'skills/launch',
      { skill: 'learning-sequence/v1', goal_id: GOAL_ID },
      true,
      expect.any(Function),
      201,
    );
  });

  it('displays semantic failed badges, step titles, and retries with revision number', async () => {
    const failedRun: WorkflowRun = {
      run_id: RUN_ID,
      goal_id: GOAL_ID,
      state: 'failed',
      version: 3,
      batches_used: 2,
      retries: 1,
      failure_reason: 'worker_timeout',
      steps: [
        { task_id: 10, depends_on: [], title: 'Outline', state: 'completed', attempts: 1 },
        { task_id: 11, depends_on: [10], title: 'Benchmark', state: 'failed', attempts: 3 },
      ],
    };
    const { spy, api } = mockApi(async () => ({ ...failedRun, state: 'active', version: 4 }));
    const confirmChange = vi.fn();
    render(
      <WorkflowPanel
        ctrl={makeCtrl({ api, confirmChange, workflowRuns: new Map([[RUN_ID, failedRun]]) })}
        goal={makeGoal({ run_id: RUN_ID })}
      />,
    );

    expect(screen.getByText('Failure: worker timed out')).toBeInTheDocument();
    expect(screen.getByText('Benchmark').closest('strong')?.textContent).toBe(
      'Benchmark · Task #11',
    );
    expect(screen.getAllByText('failed')[0].className).toContain('badge-danger');
    fireEvent.click(screen.getByRole('button', { name: 'Retry workflow' }));
    expect(confirmChange).toHaveBeenCalledOnce();
    await confirmChange.mock.calls[0][3]();
    expect(spy).toHaveBeenCalledWith(
      `workflows/${RUN_ID}/retry`,
      { version: 3 },
      true,
      expect.any(Function),
    );
  });
});

describe('ActivityFeed and NotificationSettingsPanel', () => {
  it('auto-loads delivered notifications on Activity tab and links to notification settings', async () => {
    const openSection = vi.fn();
    const { api } = mockApi(async () => ({
      notifications: [
        {
          activity_event_id: 4,
          event_id: 4,
          entity_id: 99,
          kind: 'task_completed',
          source: 'task',
          received_at: '2030-01-01T10:00:00Z',
          delivered_at: '2030-01-01T10:01:00Z',
        },
      ],
    }));
    render(<ActivityFeed ctrl={makeCtrl({ api, activeTab: 'activity', openSection })} />);
    await waitFor(() => expect(screen.getByText('Task completed')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Notification settings' }));
    expect(openSection).toHaveBeenCalledWith('settings', 'notifications');
  });

  it('auto-loads watch subscriptions, defaults to preferred timezone, validates quiet hours, and saves via PUT', async () => {
    const notice = vi.fn();
    const { spy, api } = mockApi(async () => ({
      subscriptions: [
        {
          source: 'task',
          timezone: 'UTC',
          muted: false,
          quiet_start: '22:00',
          quiet_end: '07:00',
        },
      ],
    }));
    render(
      <NotificationSettingsPanel
        ctrl={makeCtrl({
          api,
          notice,
          activeTab: 'settings',
          settingsTab: 'notifications',
          preferredTimeZone: 'Asia/Kolkata',
        })}
      />,
    );
    await waitFor(() => expect(screen.getByText('active')).toBeInTheDocument());
    expect(
      (screen.getByLabelText('Time zone', { selector: '#watch-zone-calendar' }) as HTMLInputElement)
        .value,
    ).toBe('Asia/Kolkata');

    const startInput = screen.getByLabelText('Quiet start (HH:MM)', {
      selector: '#watch-start-calendar',
    });
    fireEvent.change(startInput, { target: { value: '23:00' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save calendar watch' }));
    expect(notice).toHaveBeenCalledWith(
      'Set two different HH:MM quiet-hour boundaries or leave both empty.',
      true,
    );

    const endInput = screen.getByLabelText('Quiet end (HH:MM)', {
      selector: '#watch-end-calendar',
    });
    fireEvent.change(endInput, { target: { value: '06:00' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save calendar watch' }));
    await waitFor(() =>
      expect(spy).toHaveBeenCalledWith(
        'watches/calendar',
        expect.objectContaining({
          confirmation: 'SUBSCRIBE',
          quiet_start: '23:00',
          quiet_end: '06:00',
        }),
        false,
        expect.any(Function),
        200,
        { method: 'PUT' },
      ),
    );
  });
});

describe('SearchPanel (Notes)', () => {
  it('renders note matches, keeps options inside details, and opens read-only note dialog', async () => {
    const { spy, api } = mockApi(async (path: string) => {
      if (path === 'console/notes/12') {
        return {
          note_id: 12,
          title: 'Raft reading note',
          content: 'Full safety invariants and term rules.',
          tags: 'systems,consensus',
          created_at: '2030-01-02T09:00:00Z',
        };
      }
      return {
        matches: [
          {
            note_id: 12,
            title: 'Raft reading note',
            excerpt: 'Leader election safety invariants.',
            created_at: '2030-01-02T09:00:00Z',
            score: 0.84,
            source: 'lexical',
          },
        ],
      };
    });
    render(<SearchPanel ctrl={makeCtrl({ api })} />);

    fireEvent.change(screen.getByLabelText('Search notes'), { target: { value: 'Raft' } });
    fireEvent.click(screen.getByLabelText('Include semantic search'));
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));

    await waitFor(() => expect(screen.getByText('Raft reading note')).toBeInTheDocument());
    expect(screen.getByText('lexical · 84%')).toBeInTheDocument();
    const options = spy.mock.calls[0][5];
    expect(options?.handle403?.('Semantic context search is disabled.')).toContain('disabled');
    expect(options?.handle403?.('Access denied')).toBeUndefined();

    fireEvent.click(screen.getByRole('button', { name: 'Open note' }));
    await waitFor(() =>
      expect(screen.getByText('Full safety invariants and term rules.')).toBeInTheDocument(),
    );
    expect(screen.getByText('consensus')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  });
});

describe('MemoryPanel (General & scheduling)', () => {
  it('auto-loads preferences, syncs timezone/clock format, saves via PUT, and forgets via confirmation', async () => {
    const savedRecord = {
      topic: 'language' as const,
      value: 'hi',
      version: 2,
      kind: 'preference' as const,
      source: 'user_confirmed' as const,
      evidence_days: [],
      updated_at: '2030-01-01T10:00:00Z',
      expires_at: '2030-02-01T10:00:00Z',
    };
    const { spy, api } = mockApi(async (_p, _b, _k, _v, _s, opts) => {
      if (opts?.method === 'PUT') return { memories: [savedRecord] };
      if (opts?.method === 'DELETE') return { deleted: true };
      return {
        memories: [
          savedRecord,
          {
            ...savedRecord,
            topic: 'timezone',
            value: 'Asia/Kolkata',
          },
          {
            ...savedRecord,
            topic: 'time_format',
            value: '24h',
          },
        ],
      };
    });
    const confirmChange = vi.fn();
    const setPreferredTimeZone = vi.fn();
    const setClockFormat = vi.fn();
    render(
      <MemoryPanel
        ctrl={makeCtrl({
          api,
          confirmChange,
          activeTab: 'settings',
          settingsTab: 'general',
          setPreferredTimeZone,
          setClockFormat,
        })}
      />,
    );

    await waitFor(() => expect(setPreferredTimeZone).toHaveBeenCalledWith('Asia/Kolkata'));
    expect(setClockFormat).toHaveBeenCalledWith('24h');

    fireEvent.click(screen.getByRole('button', { name: 'Save language' }));
    await waitFor(() =>
      expect(spy).toHaveBeenCalledWith(
        'memories/language',
        { value: 'hi', version: 2, confirmation: 'SAVE_MEMORY', ttl_days: 30 },
        false,
        expect.any(Function),
        200,
        { method: 'PUT' },
      ),
    );

    fireEvent.click(screen.getAllByRole('button', { name: 'Forget' })[0]);
    expect(confirmChange).toHaveBeenCalledOnce();
    await confirmChange.mock.calls[0][3]();
    expect(spy).toHaveBeenCalledWith(
      'memories/timezone',
      { version: 2, confirmation: 'FORGET_MEMORY' },
      false,
      expect.any(Function),
      200,
      { method: 'DELETE' },
    );
  });
});

describe('PrivacyPanel', () => {
  it('stays strictly self-service even for owners and auto-loads own requests', async () => {
    const { spy, api } = mockApi(async (_p, body) => {
      if (body) {
        return {
          request_id: REQ_ID,
          subject_id: SUBJECT_ID,
          status: 'pending',
          requested_at: '2030-01-01T10:00:00Z',
        };
      }
      return {
        requests: [
          {
            request_id: REQ_ID,
            subject_id: SUBJECT_ID,
            status: 'pending',
            requested_at: '2030-01-01T10:00:00Z',
          },
          {
            request_id: '55555555-5555-4555-8555-555555555555',
            subject_id: OTHER_SUBJECT_ID,
            status: 'completed',
            requested_at: '2030-01-01T09:00:00Z',
          },
        ],
      };
    });
    const confirmChange = vi.fn();
    render(
      <PrivacyPanel
        ctrl={makeCtrl({
          api,
          confirmChange,
          role: 'owner',
          activeTab: 'settings',
          settingsTab: 'privacy',
        })}
      />,
    );
    expect(screen.queryByLabelText(/Subject ID/)).toBeNull();
    await waitFor(() => expect(screen.getByText(REQ_ID)).toBeInTheDocument());
    expect(screen.queryByText('55555555-5555-4555-8555-555555555555')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Request erasure' }));
    expect(confirmChange).toHaveBeenCalledOnce();
    await confirmChange.mock.calls[0][3]();
    expect(spy).toHaveBeenCalledWith(
      'privacy/erasure-requests',
      { confirmation: 'ERASE_SUBJECT_DATA' },
      false,
      expect.any(Function),
      202,
    );
  });
});

describe('TeamPanel (Admin)', () => {
  it('auto-loads members, pending invitations, and admin erasure requests with self-protection', async () => {
    const members = [
      {
        subject_id: SUBJECT_ID,
        external_subject: 'owner@example.test',
        role: 'admin' as const,
        status: 'active',
        created_at: '2030-01-01T10:00:00Z',
        updated_at: '2030-01-01T10:00:00Z',
      },
      {
        subject_id: OTHER_SUBJECT_ID,
        external_subject: 'alice@example.test',
        role: 'member' as const,
        status: 'active',
        created_at: '2030-01-01T10:00:00Z',
        updated_at: '2030-01-01T10:00:00Z',
      },
    ];
    const { spy, api } = mockApi(async (path: string, body, _k, _v, _s, opts) => {
      if (path === 'tenant/members') return { members };
      if (path === 'tenant/invitations' && !body) {
        return {
          invitations: [
            {
              invitation_id: INV_ID,
              target: '88888888-8888-4888-8888-888888888888',
              actor: SUBJECT_ID,
              role: 'viewer',
              created_at: '2030-01-01T10:00:00Z',
              expires_at: '2030-01-02T10:00:00Z',
            },
          ],
        };
      }
      if (path === 'privacy/erasure-requests' && !body) {
        return {
          requests: [
            {
              request_id: REQ_ID,
              subject_id: OTHER_SUBJECT_ID,
              status: 'pending',
              requested_at: '2030-01-01T10:00:00Z',
            },
          ],
        };
      }
      if (path === 'privacy/erasure-requests' && body) {
        return {
          request_id: '44444444-4444-4444-8444-444444444444',
          subject_id: OTHER_SUBJECT_ID,
          status: 'pending',
          requested_at: '2030-01-01T11:00:00Z',
        };
      }
      if (opts?.method === 'DELETE' && path === `tenant/invitations/${INV_ID}`) {
        return { status: 'cancelled' };
      }
      return { status: 'ok' };
    });
    const confirmChange = vi.fn();
    render(
      <TeamPanel
        ctrl={makeCtrl({
          api,
          confirmChange,
          role: 'admin',
          activeTab: 'settings',
          settingsTab: 'admin',
        })}
      />,
    );

    await waitFor(() => expect(screen.getAllByText('alice@example.test').length).toBe(2));
    expect(screen.getByText('You')).toBeInTheDocument();
    const revokeButtons = screen.getAllByRole('button', { name: 'Revoke' });
    expect(revokeButtons[0]).toBeDisabled();
    expect(revokeButtons[1]).not.toBeDisabled();

    fireEvent.change(screen.getByLabelText('Identity Platform user ID (UID)'), {
      target: { value: 'firebase-uid-bob' },
    });
    expect(screen.getByText(INV_ID)).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'Cancel' })[0]);
    await confirmChange.mock.calls[0][3]();
    expect(spy).toHaveBeenCalledWith(
      `tenant/invitations/${INV_ID}`,
      undefined,
      false,
      expect.any(Function),
      200,
      { method: 'DELETE' },
    );

    fireEvent.click(screen.getAllByRole('button', { name: 'Request erasure' })[1]);
    await confirmChange.mock.calls[1][3]();
    expect(spy).toHaveBeenCalledWith(
      'privacy/erasure-requests',
      { subject_id: OTHER_SUBJECT_ID, confirmation: 'ERASE_SUBJECT_DATA' },
      false,
      expect.any(Function),
      202,
    );
  });
});

describe('App 4-section navigation and role-gated Admin', () => {
  it('shows Goals, Notes, Activity, Settings and hides Admin sub-tab for members', async () => {
    const stubFetch = vi.fn(async (input: RequestInfo | URL) => {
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
      if (url === '/api/approvals') return new Response(JSON.stringify({ approvals: [] }));
      if (url === '/api/bookings') return new Response(JSON.stringify({ bookings: [] }));
      if (url === '/api/memories') return new Response(JSON.stringify({ memories: [] }));
      return new Response('{}', { status: 404 });
    });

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
    vi.stubGlobal('fetch', stubFetch);
    try {
      render(<App />);
      fireEvent.change(screen.getByLabelText('Email address'), {
        target: { value: 'm@example.test' },
      });
      fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'pw' } });
      fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
      await waitFor(() => expect(screen.getByRole('tab', { name: 'Notes' })).toBeInTheDocument());
      expect(screen.getByRole('tab', { name: 'Goals' })).toBeInTheDocument();
      expect(screen.getByRole('tab', { name: 'Activity' })).toBeInTheDocument();
      expect(screen.queryByRole('tab', { name: 'Settings' })).toBeNull();
      expect(screen.queryByRole('button', { name: 'Team' })).toBeNull();

      const profileTrigger = screen.getByRole('button', { name: 'Account menu (Member)' });
      fireEvent.click(profileTrigger);
      expect(screen.getByText(SUBJECT_ID)).toBeInTheDocument();
      expect(screen.getByText(TENANT_ID)).toBeInTheDocument();
      expect(
        screen.getByRole('menuitem', { name: 'Refresh goals and approvals' }),
      ).toBeInTheDocument();
      expect(screen.getByRole('menuitem', { name: 'Sign out' })).toBeInTheDocument();

      fireEvent.keyDown(document, { key: 'Escape' });
      expect(profileTrigger).toHaveAttribute('aria-expanded', 'false');
      expect(document.activeElement).toBe(profileTrigger);

      fireEvent.click(profileTrigger);
      fireEvent.click(screen.getByRole('menuitem', { name: 'Settings' }));
      expect(screen.getByRole('heading', { level: 1, name: 'Settings' })).toBeInTheDocument();
      expect(profileTrigger).toHaveAttribute('aria-expanded', 'false');
      expect(screen.queryByRole('button', { name: 'New goal' })).toBeNull();
      expect(screen.getByRole('button', { name: 'Calendar time zones' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Admin' })).toBeNull();

      fireEvent.click(profileTrigger);
      expect(screen.getByRole('menuitem', { name: 'Settings' })).toHaveAttribute(
        'aria-current',
        'page',
      );
    } finally {
      if (origAny) Object.defineProperty(AbortSignal, 'any', origAny);
      else delete (AbortSignal as unknown as Record<string, unknown>).any;
      if (origTimeout) Object.defineProperty(AbortSignal, 'timeout', origTimeout);
      else delete (AbortSignal as unknown as Record<string, unknown>).timeout;
      vi.unstubAllGlobals();
    }
  });
});
