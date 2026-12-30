import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import {
  type ApiContext,
  type AuthorizedOptions,
  authenticate as authenticateRequest,
  authorized as authorizedRequest,
  isTrustedOrigin,
} from '../lib/api';
import { RequestError, SessionClosed } from '../lib/errors';
import { setClockPreference, formatTime } from '../lib/time';
import type {
  Account,
  Approval,
  ApprovalsResponse,
  Booking,
  BookingsResponse,
  ChatTurn,
  ClockFormat,
  Credentials,
  GoalDetailRecord,
  GoalSummary,
  GoalTaskItem,
  OverviewResponse,
  Review,
  Role,
  SettingsTab,
  StudyPlan,
  UnzonedEventPage,
  WorkflowRun,
  WorkspaceTab,
} from '../lib/types';
import { validApproval, validBooking, validId, validPending } from '../lib/validators';

export interface ConfirmDialogState {
  title: string;
  description: string;
  label: string;
  alert: string;
}

export interface TimeZoneFixesState {
  open: boolean;
  page: UnzonedEventPage | null;
  beforeId: number | null;
}

export interface PickerState {
  open: boolean;
  beforeId: number | null;
  nextBeforeId: number | null;
  tasks: Array<{ task_id: number; title: string; status: string }>;
}

const SECTION_TITLES: Record<WorkspaceTab, string> = {
  goals: 'Goals',
  notes: 'Notes',
  activity: 'Activity',
  settings: 'Settings',
};

export function useConsoleState() {
  const trustedOrigin = isTrustedOrigin();

  const [signedIn, setSignedIn] = useState(false);
  const [busy, setBusyState] = useState(false);
  const [goals, setGoals] = useState<GoalSummary[]>([]);
  const [selected, setSelected] = useState<string | undefined>(undefined);
  const [filter, setFilter] = useState('all');
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [bookings, setBookings] = useState<Booking[]>([]);
  const [inboxCleared, setInboxCleared] = useState(false);
  const [updatedLabel, setUpdatedLabel] = useState('');
  const [reply, setReply] = useState('');
  const [chatHistory, setChatHistory] = useState<ChatTurn[]>([]);
  const [noticeText, setNoticeText] = useState('');
  const [noticeError, setNoticeError] = useState(false);
  const [createAlert, setCreateAlert] = useState('');
  const [deadlineZone, setDeadlineZone] = useState('');
  const [confirmState, setConfirmState] = useState<ConfirmDialogState>({
    title: '',
    description: '',
    label: '',
    alert: '',
  });
  const [reviews, setReviews] = useState<Map<string, Review>>(() => new Map());
  const [plans, setPlans] = useState<Map<string, StudyPlan>>(() => new Map());
  const [goalTasks, setGoalTasksMap] = useState<Map<string, GoalTaskItem[]>>(() => new Map());
  const [goalDetails, setGoalDetailsMap] = useState<Map<string, GoalDetailRecord>>(
    () => new Map(),
  );
  const [workflowRuns, setWorkflowRuns] = useState<Map<string, WorkflowRun>>(() => new Map());
  const [activeTab, setActiveTabState] = useState<WorkspaceTab>('goals');
  const [settingsTab, setSettingsTabState] = useState<SettingsTab>('general');
  const [preferredTimeZone, setPreferredTimeZoneState] = useState<string | null>(null);
  const [, setClockFormatState] = useState<ClockFormat | null>(null);
  const [role, setRole] = useState<Role | null>(null);
  const [timeZoneFixes, setTimeZoneFixes] = useState<TimeZoneFixesState>({
    open: false,
    page: null,
    beforeId: null,
  });
  const [picker, setPicker] = useState<PickerState>({
    open: false,
    beforeId: null,
    nextBeforeId: null,
    tasks: [],
  });
  const [resetEpoch, setResetEpoch] = useState(0);

  const sessionRef = useRef(0);
  const controllerRef = useRef(new AbortController());
  const expiresRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const accountRef = useRef<Account | null>(null);
  const chatIdRef = useRef<string | null>(null);
  const busyRef = useRef(false);
  const selectedRef = useRef<string | undefined>(undefined);
  const goalsRef = useRef<GoalSummary[]>([]);
  const filterRef = useRef('all');
  const signedInRef = useRef(false);
  const bookingsRef = useRef<Booking[]>([]);
  const decisionRef = useRef<(() => Promise<string | void>) | null>(null);
  const focusAfterActionRef = useRef<(() => void) | null>(null);
  const chatSeqRef = useRef(0);
  const keysRef = useRef<Map<string, string>>(new Map());
  const reviewsRef = useRef<Map<string, Review>>(new Map());
  const plansRef = useRef<Map<string, StudyPlan>>(new Map());
  const refreshHandlersRef = useRef<Map<string, () => Promise<string | void>>>(new Map());

  const mainRef = useRef<HTMLElement>(null);
  const emailRef = useRef<HTMLInputElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const detailRef = useRef<HTMLElement>(null);
  const inboxRef = useRef<HTMLDivElement>(null);
  const messageRef = useRef<HTMLTextAreaElement>(null);
  const timeZoneFixesRef = useRef<HTMLDivElement>(null);
  const timeZoneToggleRef = useRef<HTMLButtonElement>(null);
  const filterSelectRef = useRef<HTMLSelectElement>(null);
  const createDialogRef = useRef<HTMLDialogElement>(null);
  const decisionDialogRef = useRef<HTMLDialogElement>(null);
  const taskListRef = useRef<HTMLDivElement>(null);
  const idsRef = useRef<HTMLInputElement>(null);

  const setSelectedSync = useCallback((id: string | undefined) => {
    selectedRef.current = id;
    flushSync(() => setSelected(id));
  }, []);

  const notice = useCallback((message: string, error = false) => {
    const dialog = document.querySelector('dialog[open]');
    if (dialog === createDialogRef.current) {
      flushSync(() => setCreateAlert(message));
      return;
    }
    if (dialog === decisionDialogRef.current) {
      flushSync(() => setConfirmState((prev) => ({ ...prev, alert: message })));
      return;
    }
    flushSync(() => {
      setNoticeText(message);
      setNoticeError(error);
    });
  }, []);

  const setBusy = useCallback((value: boolean) => {
    busyRef.current = value;
    flushSync(() => setBusyState(value));
  }, []);

  const closeTimeZoneFixes = useCallback(() => {
    flushSync(() => setTimeZoneFixes({ open: false, page: null, beforeId: null }));
  }, []);

  const resetPicker = useCallback(() => {
    flushSync(() =>
      setPicker({ open: false, beforeId: null, nextBeforeId: null, tasks: [] }),
    );
  }, []);

  const openSection = useCallback((tab: WorkspaceTab, nextSettingsTab?: SettingsTab) => {
    document.title = `${SECTION_TITLES[tab]} | PaceTrellis`;
    flushSync(() => {
      setActiveTabState(tab);
      if (nextSettingsTab) setSettingsTabState(nextSettingsTab);
      setNoticeText('');
      setNoticeError(false);
    });
  }, []);

  const setSettingsTab = useCallback((nextSettingsTab: SettingsTab) => {
    flushSync(() => {
      setSettingsTabState(nextSettingsTab);
      setNoticeText('');
      setNoticeError(false);
    });
  }, []);

  const setClockFormat = useCallback((format: ClockFormat | null) => {
    setClockPreference(format);
    flushSync(() => setClockFormatState(format));
  }, []);

  const setPreferredTimeZone = useCallback((zone: string | null) => {
    flushSync(() => setPreferredTimeZoneState(zone));
  }, []);

  const setGoalTasks = useCallback((goalId: string, tasks: GoalTaskItem[]) => {
    flushSync(() =>
      setGoalTasksMap((prev) => {
        const next = new Map(prev);
        next.set(goalId, tasks);
        return next;
      }),
    );
  }, []);

  const setGoalDetail = useCallback((goalId: string, detail: GoalDetailRecord) => {
    flushSync(() =>
      setGoalDetailsMap((prev) => {
        const next = new Map(prev);
        next.set(goalId, detail);
        return next;
      }),
    );
  }, []);

  const replaceChatSession = useCallback((sessionId: string | null, turns: ChatTurn[]) => {
    chatIdRef.current = sessionId;
    chatSeqRef.current = turns.length;
    flushSync(() => {
      setChatHistory(turns);
      setReply(turns.length ? turns[turns.length - 1].reply : '');
    });
  }, []);

  const registerRefreshHandler = useCallback(
    (key: string, handler: (() => Promise<string | void>) | null) => {
      if (handler) refreshHandlersRef.current.set(key, handler);
      else refreshHandlersRef.current.delete(key);
    },
    [],
  );

  const getActiveRefreshHandler = useCallback((): (() => Promise<string | void>) | undefined => {
    if (activeTab === 'goals') return undefined;
    const key = activeTab === 'settings' ? `settings:${settingsTab}` : activeTab;
    return refreshHandlersRef.current.get(key);
  }, [activeTab, settingsTab]);

  const clear = useCallback(
    (message = '') => {
      sessionRef.current += 1;
      controllerRef.current.abort();
      controllerRef.current = new AbortController();
      if (expiresRef.current !== undefined) clearTimeout(expiresRef.current);
      expiresRef.current = undefined;
      accountRef.current = null;
      chatIdRef.current = null;
      signedInRef.current = false;
      selectedRef.current = undefined;
      goalsRef.current = [];
      filterRef.current = 'all';
      bookingsRef.current = [];
      decisionRef.current = null;
      focusAfterActionRef.current = null;
      keysRef.current.clear();
      reviewsRef.current = new Map();
      plansRef.current = new Map();
      refreshHandlersRef.current.clear();
      setClockPreference(null);
      document.title = 'Goals | PaceTrellis';
      createDialogRef.current?.close();
      decisionDialogRef.current?.close();
      document.querySelectorAll('form').forEach((form) => form.reset());
      if (filterSelectRef.current) filterSelectRef.current.value = 'all';
      if (idsRef.current) idsRef.current.value = '';
      busyRef.current = false;
      flushSync(() => {
        setSignedIn(false);
        setBusyState(false);
        setGoals([]);
        setSelected(undefined);
        setFilter('all');
        setApprovals([]);
        setBookings([]);
        setInboxCleared(false);
        setUpdatedLabel('');
        setReply('');
        setChatHistory([]);
        setCreateAlert('');
        setConfirmState({ title: '', description: '', label: '', alert: '' });
        setReviews(new Map());
        setPlans(new Map());
        setGoalTasksMap(new Map());
        setGoalDetailsMap(new Map());
        setWorkflowRuns(new Map());
        setActiveTabState('goals');
        setSettingsTabState('general');
        setPreferredTimeZoneState(null);
        setClockFormatState(null);
        setRole(null);
        setTimeZoneFixes({ open: false, page: null, beforeId: null });
        setPicker({ open: false, beforeId: null, nextBeforeId: null, tasks: [] });
        setNoticeText(message);
        setNoticeError(Boolean(message));
        setResetEpoch((n) => n + 1);
      });
      emailRef.current?.focus();
    },
    [],
  );

  // Concurrent requests share one refresh per session, keyed by context identity.
  const apiContext = useMemo<ApiContext>(
    () => ({
      getSession: () => sessionRef.current,
      getSignal: () => controllerRef.current.signal,
      getAccount: () => accountRef.current,
      setAccount: (next) => {
        accountRef.current = next;
      },
      scheduleExpiry: (ms) => {
        if (expiresRef.current !== undefined) clearTimeout(expiresRef.current);
        expiresRef.current = setTimeout(() => clear('Session expired. Sign in again.'), ms);
      },
      clear,
      keys: keysRef.current,
      onProgress: (msg) => notice(msg),
    }),
    [clear, notice],
  );

  const authenticate = useCallback(
    (credentials?: Credentials) => authenticateRequest(apiContext, credentials),
    [apiContext],
  );

  const authorized = useCallback(
    <T = unknown>(
      path: string,
      body?: unknown,
      keyed = false,
      stream = false,
      verify?: (result: unknown) => boolean,
      expectedStatus = 200,
      options?: AuthorizedOptions,
    ) =>
      authorizedRequest<T>(
        apiContext,
        path,
        body,
        keyed,
        stream,
        verify,
        expectedStatus,
        options,
      ),
    [apiContext],
  );

  const api = useCallback(
    <T = unknown>(
      path: string,
      body?: unknown,
      keyed = false,
      verify?: (result: unknown) => boolean,
      status = 200,
      options?: AuthorizedOptions,
    ) => authorized<T>('/api/' + path, body, keyed, false, verify, status, options),
    [authorized],
  );

  const action = useCallback(
    async (run: () => Promise<string | void>) => {
      if (busyRef.current) return;
      const started = sessionRef.current;
      const origin = document.activeElement as HTMLElement | null;
      focusAfterActionRef.current = null;
      notice('Working…');
      setBusy(true);
      try {
        const message = await run();
        if (started === sessionRef.current) notice(message || '');
      } catch (error) {
        if (started === sessionRef.current && !(error instanceof SessionClosed)) {
          const message =
            error instanceof RequestError
              ? error.message
              : 'Unable to load this view. Refresh to check the latest state.';
          if (!signedInRef.current) clear(message);
          else notice(message, true);
        }
      } finally {
        if (started === sessionRef.current) {
          setBusy(false);
          const pendingFocus = focusAfterActionRef.current as (() => void) | null;
          focusAfterActionRef.current = null;
          if (pendingFocus) {
            pendingFocus();
          } else if (
            origin === messageRef.current ||
            origin === document.getElementById('send')
          ) {
            messageRef.current?.focus();
          } else if (document.activeElement === document.body) {
            const modal = document.querySelector('dialog[open]');
            if (modal) (modal.querySelector('button') as HTMLElement | null)?.focus();
            else if (
              origin &&
              origin.isConnected &&
              origin !== document.body &&
              !origin.closest('dialog, [hidden]')
            ) {
              origin.focus();
            } else {
              detailRef.current?.focus({ preventScroll: true });
            }
          }
        }
      }
    },
    [clear, notice, setBusy],
  );

  const discardDecisions = useCallback(() => {
    decisionRef.current = null;
    decisionDialogRef.current?.close();
    bookingsRef.current = [];
    plansRef.current = new Map();
    reviewsRef.current = new Map();
    flushSync(() => {
      setTimeZoneFixes({ open: false, page: null, beforeId: null });
      setBookings([]);
      setApprovals([]);
      setReviews(new Map());
      setPlans(new Map());
      setInboxCleared(true);
    });
    inboxRef.current?.focus();
  }, []);

  const submitDecision = useCallback(
    async <T = unknown>(
      path: string,
      body: unknown,
      keyed: boolean,
      verify: (result: unknown) => boolean,
    ): Promise<T> => {
      try {
        return await api<T>(path, body, keyed, verify);
      } catch (error) {
        if (error instanceof RequestError && (error.status === 404 || error.status === 409)) {
          discardDecisions();
        }
        throw error;
      }
    },
    [api, discardDecisions],
  );

  const refresh = useCallback(
    async (preferred = selectedRef.current) => {
      const snapshot = await api<OverviewResponse>('console/overview');
      const inbox = await api<ApprovalsResponse>('approvals');
      const proposals = await api<BookingsResponse>('bookings');
      if (
        !Array.isArray(snapshot?.goals) ||
        snapshot.goals.length > 100 ||
        !snapshot.goals.every((goal) => validId(goal?.version)) ||
        !validPending(inbox?.approvals, 'approval_id', validApproval) ||
        !validPending(proposals?.bookings, 'booking_id', validBooking)
      ) {
        discardDecisions();
        throw new RequestError('Cannot verify pending changes. Refresh the workspace.');
      }
      plansRef.current = new Map();
      const activeFilter = filterSelectRef.current?.value ?? filterRef.current;
      const filtered = snapshot.goals.filter(
        (g) => activeFilter === 'all' || activeFilter === g.state,
      );
      const focus = filtered.find((g) => g.goal_id === preferred) || filtered[0];
      selectedRef.current = focus?.goal_id;
      goalsRef.current = snapshot.goals;
      bookingsRef.current = proposals.bookings;
      signedInRef.current = true;
      flushSync(() => {
        setGoals(snapshot.goals);
        setApprovals(inbox.approvals);
        setBookings(proposals.bookings);
        setInboxCleared(false);
        setSelected(focus?.goal_id);
        setPlans(new Map());
        setGoalTasksMap(new Map());
        setGoalDetailsMap(new Map());
        setWorkflowRuns(new Map());
        setUpdatedLabel('Updated ' + formatTime(snapshot.updated_at));
        setRole(accountRef.current?.role ?? null);
        setSignedIn(true);
      });
    },
    [api, discardDecisions],
  );

  const confirmChange = useCallback(
    (
      title: string,
      description: string,
      label: string,
      perform: () => Promise<string | void>,
    ) => {
      if (busyRef.current) return;
      decisionRef.current = perform;
      flushSync(() => {
        setConfirmState({ title, description, label, alert: '' });
      });
      decisionDialogRef.current?.showModal();
    },
    [],
  );

  const setReview = useCallback((goalId: string, review: Review) => {
    const next = new Map(reviewsRef.current);
    next.set(goalId, review);
    reviewsRef.current = next;
    flushSync(() => setReviews(next));
  }, []);

  const deleteReview = useCallback((goalId: string) => {
    if (!reviewsRef.current.has(goalId)) return;
    const next = new Map(reviewsRef.current);
    next.delete(goalId);
    reviewsRef.current = next;
    flushSync(() => setReviews(next));
  }, []);

  const clearCompletedReviews = useCallback(() => {
    const next = new Map(reviewsRef.current);
    next.forEach((r, id) => {
      if (r.state === 'completed') next.delete(id);
    });
    reviewsRef.current = next;
    flushSync(() => setReviews(next));
  }, []);

  const setPlan = useCallback((goalId: string, plan: StudyPlan) => {
    const next = new Map(plansRef.current);
    next.set(goalId, plan);
    plansRef.current = next;
    flushSync(() => setPlans(next));
  }, []);

  const deletePlan = useCallback((goalId: string) => {
    if (!plansRef.current.has(goalId)) return;
    const next = new Map(plansRef.current);
    next.delete(goalId);
    plansRef.current = next;
    flushSync(() => setPlans(next));
  }, []);

  const applyFilter = useCallback(
    (nextFilter: string) => {
      filterRef.current = nextFilter;
      const list = goalsRef.current.filter((g) => nextFilter === 'all' || nextFilter === g.state);
      const focus = list.find((g) => g.goal_id === selectedRef.current) || list[0];
      selectedRef.current = focus?.goal_id;
      flushSync(() => {
        setFilter(nextFilter);
        setSelected(focus?.goal_id);
      });
    },
    [],
  );

  useEffect(() => {
    const onPageHide = () => clear();
    window.addEventListener('pagehide', onPageHide);
    return () => {
      window.removeEventListener('pagehide', onPageHide);
      if (expiresRef.current !== undefined) clearTimeout(expiresRef.current);
    };
  }, [clear]);

  useEffect(() => {
    document.title = `${SECTION_TITLES[activeTab]} | PaceTrellis`;
  }, [activeTab]);

  useEffect(() => {
    if (!trustedOrigin) {
      notice('Open the secure HTTPS address to sign in.', true);
    }
  }, [notice, trustedOrigin]);

  return {
    trustedOrigin,
    signedIn,
    busy,
    busyRef,
    accountRef,
    bookingsRef,
    chatIdRef,
    decisionRef,
    focusAfterActionRef,
    goals,
    selected,
    setSelectedSync,
    filter,
    applyFilter,
    approvals,
    bookings,
    inboxCleared,
    updatedLabel,
    reply,
    setReply: (value: string) => flushSync(() => setReply(value)),
    chatHistory,
    appendChatTurn: (prompt: string, replyText: string) => {
      const id = ++chatSeqRef.current;
      flushSync(() => {
        setChatHistory((prev) => [...prev, { id, prompt, reply: replyText }]);
        setReply(replyText);
      });
    },
    noticeText,
    noticeError,
    createAlert,
    setCreateAlert: (value: string) => flushSync(() => setCreateAlert(value)),
    deadlineZone,
    setDeadlineZone: (value: string) => flushSync(() => setDeadlineZone(value)),
    confirmState,
    reviews,
    setReview,
    deleteReview,
    clearCompletedReviews,
    plans,
    setPlan,
    deletePlan,
    goalTasks,
    setGoalTasks,
    goalDetails,
    setGoalDetail,
    replaceChatSession,
    workflowRuns,
    setWorkflowRun: (run: WorkflowRun) =>
      flushSync(() =>
        setWorkflowRuns((prev) => {
          const next = new Map(prev);
          next.set(run.run_id, run);
          return next;
        }),
      ),
    activeTab,
    settingsTab,
    openSection,
    setSettingsTab,
    preferredTimeZone,
    setPreferredTimeZone,
    setClockFormat,
    registerRefreshHandler,
    getActiveRefreshHandler,
    role,
    timeZoneFixes,
    setTimeZoneFixes: (value: TimeZoneFixesState) => flushSync(() => setTimeZoneFixes(value)),
    picker,
    setPicker: (value: PickerState) => flushSync(() => setPicker(value)),
    resetEpoch,
    notice,
    clear,
    action,
    authenticate,
    authorized,
    api,
    discardDecisions,
    submitDecision,
    refresh,
    confirmChange,
    closeTimeZoneFixes,
    resetPicker,
    refs: {
      mainRef,
      emailRef,
      headingRef,
      detailRef,
      inboxRef,
      messageRef,
      timeZoneFixesRef,
      timeZoneToggleRef,
      filterSelectRef,
      createDialogRef,
      decisionDialogRef,
      taskListRef,
      idsRef,
    },
  };
}

export type ConsoleController = ReturnType<typeof useConsoleState>;
