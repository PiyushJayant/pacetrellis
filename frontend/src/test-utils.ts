import { createRef } from 'react';
import { vi } from 'vitest';
import type { GoalSummary } from './lib/types';
import type { ConsoleController } from './state/useConsoleState';

export const TEST_SUBJECT_ID = '11111111-1111-4111-8111-111111111111';
export const TEST_OTHER_SUBJECT_ID = '33333333-3333-4333-8333-333333333333';
export const TEST_TENANT_ID = '22222222-2222-4222-8222-222222222222';
export const TEST_GOAL_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1';

export function installDialogPolyfill(): void {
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
}

export function stubAbortSignalHelpers(): () => void {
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
  return () => {
    if (origAny) Object.defineProperty(AbortSignal, 'any', origAny);
    else delete (AbortSignal as unknown as Record<string, unknown>).any;
    if (origTimeout) Object.defineProperty(AbortSignal, 'timeout', origTimeout);
    else delete (AbortSignal as unknown as Record<string, unknown>).timeout;
  };
}

export type ApiArgs = [
  path: string,
  body?: unknown,
  keyed?: boolean,
  verify?: (result: unknown) => boolean,
  status?: number,
  options?: { method?: string; handle403?: (detail: unknown) => string | undefined },
];

export function mockApi(fn: (...args: ApiArgs) => Promise<unknown>) {
  const spy = vi.fn<(...args: ApiArgs) => Promise<unknown>>(fn);
  return { spy, api: spy as unknown as ConsoleController['api'] };
}

export function makeGoal(overrides: Partial<GoalSummary> = {}): GoalSummary {
  return {
    goal_id: TEST_GOAL_ID,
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

export function makeCtrl(overrides: Partial<ConsoleController> = {}): ConsoleController {
  return {
    trustedOrigin: true,
    accountRef: {
      current: {
        subject_id: TEST_SUBJECT_ID,
        tenant_id: TEST_TENANT_ID,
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
    selected: TEST_GOAL_ID,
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
    goalDetails: new Map(),
    setGoalDetail: vi.fn(),
    replaceChatSession: vi.fn(),
    workflowRuns: new Map(),
    setWorkflowRun: vi.fn(),
    activeTab: 'goals',
    settingsTab: 'general',
    openSection: vi.fn(),
    setSettingsTab: vi.fn(),
    preferredTimeZone: null,
    setPreferredTimeZone: vi.fn(),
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
