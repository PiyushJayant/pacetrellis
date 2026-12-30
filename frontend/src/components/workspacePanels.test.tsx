// @vitest-environment jsdom
import { fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { App } from '../App';
import type { WorkflowRun } from '../lib/types';
import { useConsoleState } from '../state/useConsoleState';
import {
  TEST_GOAL_ID as GOAL_ID,
  TEST_OTHER_SUBJECT_ID as OTHER_SUBJECT_ID,
  TEST_SUBJECT_ID as SUBJECT_ID,
  TEST_TENANT_ID as TENANT_ID,
  installDialogPolyfill,
  makeCtrl,
  makeGoal,
  mockApi,
  stubAbortSignalHelpers,
} from '../test-utils';
import { ActivityFeed } from './ActivityFeed';
import { EventTimeZoneFixes } from './EventTimeZoneFixes';
import { GoalDetail } from './GoalDetail';
import { MemoryPanel } from './MemoryPanel';
import { NotificationSettingsPanel } from './NotificationSettingsPanel';
import { PrivacyPanel } from './PrivacyPanel';
import { SearchPanel } from './SearchPanel';
import { TeamPanel } from './TeamPanel';
import { WorkflowPanel } from './WorkflowPanel';

beforeAll(installDialogPolyfill);

const RUN_ID = 'dddddddd-dddd-4ddd-8ddd-ddddddddddd1';
const INV_ID = '77777777-7777-4777-8777-777777777777';
const REQ_ID = '66666666-6666-4666-8666-666666666666';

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

  it('retries failed auto-load panels via the inline Retry button', async () => {
    let attempts = 0;
    const { api } = mockApi(async () => {
      attempts += 1;
      if (attempts === 1) throw new Error('Network down');
      return { notifications: [] };
    });
    render(<ActivityFeed ctrl={makeCtrl({ api, activeTab: 'activity' })} />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(attempts).toBe(2));
    await waitFor(() =>
      expect(screen.getByText(/No delivered notifications yet/i)).toBeInTheDocument(),
    );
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

  it('shows provenance, hides Record observation for confirmed records, and supports observations and Confirm', async () => {
    const confirmChange = vi.fn();
    const { spy, api } = mockApi(async (_p, body, _k, _v, _s, opts) => {
      if (opts?.method === 'PUT') {
        const payload = body as { value: string; confirmation: string };
        return {
          memories: [
            {
              topic: 'language',
              value: payload.value,
              version: 1,
              kind: 'observation',
              source: 'user_observations',
              evidence_days: ['2030-01-01'],
              updated_at: '2030-01-01T10:00:00Z',
              expires_at: '2030-02-01T10:00:00Z',
            },
          ],
        };
      }
      return {
        memories: [
          {
            topic: 'timezone',
            value: 'Asia/Kolkata',
            version: 2,
            kind: 'inference',
            source: 'user_observations',
            evidence_days: ['2030-01-01', '2030-01-02', '2030-01-03'],
            updated_at: '2030-01-03T10:00:00Z',
            expires_at: '2030-02-03T10:00:00Z',
          },
          {
            topic: 'time_format',
            value: '24h',
            version: 1,
            kind: 'preference',
            source: 'user_confirmed',
            evidence_days: [],
            updated_at: '2030-01-01T10:00:00Z',
            expires_at: '2030-02-01T10:00:00Z',
          },
        ],
      };
    });
    render(
      <MemoryPanel
        ctrl={makeCtrl({
          api,
          confirmChange,
          activeTab: 'settings',
          settingsTab: 'general',
        })}
      />,
    );
    await waitFor(() =>
      expect(screen.getByText(/Observed on 2030-01-01, 2030-01-02, 2030-01-03/)).toBeInTheDocument(),
    );
    expect(screen.getByRole('button', { name: 'Confirm time zone' })).toBeInTheDocument();
    // Only unset language and work_hours allow RECORD_OBSERVATION (not inference/preference).
    const observeButtons = screen.getAllByRole('button', { name: 'Record observation' });
    expect(observeButtons).toHaveLength(2);

    fireEvent.click(observeButtons[0]);
    expect(confirmChange).toHaveBeenCalledOnce();
    await confirmChange.mock.calls[0][3]();
    expect(spy).toHaveBeenCalledWith(
      'memories/language',
      { value: 'en', version: 0, confirmation: 'RECORD_OBSERVATION', ttl_days: 30 },
      false,
      expect.any(Function),
      200,
      { method: 'PUT' },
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
  it('shares one token refresh across all three concurrent admin requests', async () => {
    const account = {
      subject_id: SUBJECT_ID,
      tenant_id: TENANT_ID,
      role: 'admin' as const,
      id_token: 'old',
      refresh_token: 'original',
      expires_in: 20,
    };
    const fetchMock = vi.fn(async (url: string, init: RequestInit) => {
      if (url === '/auth/refresh') {
        return Response.json({ ...account, id_token: 'renewed', refresh_token: 'next', expires_in: 3600 });
      }
      expect(init.headers).toMatchObject({ Authorization: 'Bearer renewed' });
      if (url === '/api/tenant/members') return Response.json({ members: [] });
      if (url === '/api/tenant/invitations') return Response.json({ invitations: [] });
      if (url === '/api/privacy/erasure-requests') return Response.json({ requests: [] });
      throw new Error('Unexpected request');
    });
    const restore = stubAbortSignalHelpers();
    vi.stubGlobal('fetch', fetchMock);
    try {
      const { result } = renderHook(useConsoleState);
      result.current.accountRef.current = { ...account, until: Date.now() + 20_000 };
      render(
        <TeamPanel
          ctrl={{ ...result.current, activeTab: 'settings', settingsTab: 'admin', signedIn: true, role: 'admin' }}
        />,
      );
      expect(await screen.findByText('No active pending invitations.')).toBeInTheDocument();
      expect(fetchMock.mock.calls.filter(([url]) => url === '/auth/refresh')).toHaveLength(1);
      expect(result.current.accountRef.current?.refresh_token).toBe('next');
    } finally {
      restore();
      vi.unstubAllGlobals();
    }
  });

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

  it('submits invitations, updates roles, revokes members, and cancels by invitation ID', async () => {
    const newInviteId = '99999999-9999-4999-8999-999999999999';
    const members = [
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
      if (path === 'tenant/members' && !opts?.method) return { members };
      if (path === 'tenant/invitations' && !body) return { invitations: [] };
      if (path === 'privacy/erasure-requests' && !body) return { requests: [] };
      if (path === 'tenant/invitations' && body) {
        return {
          invitation_id: newInviteId,
          role: 'viewer',
          expires_at: '2030-01-02T10:00:00Z',
        };
      }
      if (opts?.method === 'PATCH') {
        return { subject_id: OTHER_SUBJECT_ID, role: 'viewer', status: 'active' };
      }
      if (opts?.method === 'DELETE' && path.endsWith('/revoke')) {
        return { subject_id: OTHER_SUBJECT_ID, status: 'revoked' };
      }
      if (opts?.method === 'DELETE') return { status: 'cancelled' };
      return { status: 'ok' };
    });
    const confirmChange = vi.fn();
    render(
      <TeamPanel
        ctrl={makeCtrl({
          api,
          confirmChange,
          role: 'owner',
          activeTab: 'settings',
          settingsTab: 'admin',
        })}
      />,
    );
    await waitFor(() => expect(screen.getAllByText('alice@example.test').length).toBeGreaterThan(0));

    fireEvent.change(screen.getByLabelText('Identity Platform user ID (UID)'), {
      target: { value: 'firebase-uid-bob' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Issue invitation' }));
    await waitFor(() =>
      expect(spy).toHaveBeenCalledWith(
        'tenant/invitations',
        { external_subject: 'firebase-uid-bob', role: 'member' },
        false,
        expect.any(Function),
        201,
      ),
    );
    await waitFor(() => expect(screen.getByText(newInviteId)).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText('Invitation UUID'), { target: { value: INV_ID } });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(confirmChange).toHaveBeenCalledTimes(1);
    await confirmChange.mock.calls[0][3]();
    expect(spy).toHaveBeenCalledWith(
      `tenant/invitations/${INV_ID}`,
      undefined,
      false,
      expect.any(Function),
      200,
      { method: 'DELETE' },
    );

    fireEvent.change(screen.getByLabelText('Role for alice@example.test'), {
      target: { value: 'viewer' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Update role' }));
    await confirmChange.mock.calls[1][3]();
    expect(spy).toHaveBeenCalledWith(
      `tenant/members/${OTHER_SUBJECT_ID}`,
      { role: 'viewer' },
      false,
      expect.any(Function),
      200,
      { method: 'PATCH' },
    );

    fireEvent.click(screen.getByRole('button', { name: 'Revoke' }));
    await confirmChange.mock.calls[2][3]();
    expect(spy).toHaveBeenCalledWith(
      `tenant/members/${OTHER_SUBJECT_ID}?confirm=true`,
      undefined,
      false,
      expect.any(Function),
      200,
      { method: 'DELETE' },
    );
  });
});

describe('EventTimeZoneFixes', () => {
  it('registers a settings:calendar refresh handler and lazily loads unzoned events', async () => {
    const registerRefreshHandler = vi.fn();
    const setTimeZoneFixes = vi.fn();
    const { spy, api } = mockApi(async () => ({
      events: [
        {
          event_id: 5,
          version: 1,
          title: 'Legacy standup',
          wall_time: '2030-03-04T09:00:00',
          duration_minutes: 30,
        },
      ],
      next_before_id: null,
    }));
    render(
      <EventTimeZoneFixes
        ctrl={makeCtrl({ api, registerRefreshHandler, setTimeZoneFixes })}
      />,
    );
    expect(registerRefreshHandler).toHaveBeenCalledWith('settings:calendar', expect.any(Function));
    expect(spy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Review missing time zones' }));
    await waitFor(() => expect(spy).toHaveBeenCalledWith('bookings/legacy'));
    await waitFor(() =>
      expect(setTimeZoneFixes).toHaveBeenCalledWith(expect.objectContaining({ open: true })),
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

    const restore = stubAbortSignalHelpers();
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
      restore();
      vi.unstubAllGlobals();
    }
  });
});

describe('Option 1 console flows', () => {
  it('loads goal details, edits outcome/deadline, proposes task done, and approves MARK_TASK_DONE', async () => {
    const approvalId = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1';
    const goal = makeGoal({ version: 2, outcome: 'Ship v2', total: 2, done_count: 0 });
    const detail = {
      ...goal,
      source_request: 'Ship it fast',
      task_ids: [10, 11],
      done_ids: [],
      check_interval_seconds: 3600,
      max_checks: 100,
      checks_used: 4,
      failure_reason: 'worker_timeout',
      approval_id: approvalId,
      approval_task_id: 10,
      approval_expires_at: '2099-05-01T10:00:00Z',
      next_action: 'review_mark_done',
      notifications: [
        { version: 2, kind: 'progress' as const, done_count: 0, created_at: '2030-01-01T10:00:00Z' },
      ],
    };
    const setGoalDetail = vi.fn();
    const confirmChange = vi.fn();
    const { spy, api } = mockApi(async (path: string, body) => {
      if (path === `task-goals/${GOAL_ID}`) return detail;
      if (path === `task-goals/${GOAL_ID}/commands`) {
        const payload = body as { action: string; outcome?: string; deadline?: string };
        return {
          ...detail,
          version: 3,
          outcome: payload.outcome ?? goal.outcome,
          deadline: payload.deadline ?? goal.deadline,
        };
      }
      return {};
    });

    render(
      <GoalDetail
        ctrl={makeCtrl({
          api,
          confirmChange,
          setGoalDetail,
          goals: [goal],
          goalDetails: new Map([[GOAL_ID, detail]]),
          goalTasks: new Map([[GOAL_ID, [{ task_id: 10, title: 'Write docs', status: 'in_progress' }]]]),
        })}
        focus={goal}
      />,
    );
    expect(screen.getByText('Ship it fast')).toBeInTheDocument();
    expect(screen.getByText('Failure: worker timed out')).toBeInTheDocument();
    expect(screen.getByText('4 of 100 used · Every hour')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Mark task done' }));
    expect(confirmChange).toHaveBeenCalledTimes(1);
    await confirmChange.mock.calls[0][3]();
    expect(spy).toHaveBeenCalledWith(
      `task-goals/${GOAL_ID}/commands`,
      {
        action: 'approve',
        version: 2,
        task_id: 10,
        approval_id: approvalId,
        confirmation: 'MARK_TASK_DONE',
      },
      true,
      expect.any(Function),
    );

    fireEvent.click(screen.getByRole('button', { name: 'Refresh details' }));
    await waitFor(() => expect(setGoalDetail).toHaveBeenCalledWith(GOAL_ID, detail));

    fireEvent.change(screen.getByLabelText('Outcome'), { target: { value: 'Ship v2 updated' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() =>
      expect(spy).toHaveBeenCalledWith(
        `task-goals/${GOAL_ID}/commands`,
        expect.objectContaining({ action: 'update', version: 2, outcome: 'Ship v2 updated' }),
        true,
        expect.any(Function),
      ),
    );
  });

  it('rejects cyclic custom workflow DAGs and submits valid graphs via POST /api/workflows', async () => {
    const confirmChange = vi.fn();
    const { spy, api } = mockApi(async () => ({
      run_id: RUN_ID,
      goal_id: GOAL_ID,
      state: 'active',
      version: 1,
      steps: [
        { task_id: 10, depends_on: [] },
        { task_id: 11, depends_on: [10] },
      ],
    }));
    render(
      <WorkflowPanel
        ctrl={makeCtrl({
          api,
          confirmChange,
          goalTasks: new Map([
            [
              GOAL_ID,
              [
                { task_id: 10, title: 'Step A', status: 'pending' },
                { task_id: 11, title: 'Step B', status: 'pending' },
              ],
            ],
          ]),
        })}
        goal={makeGoal()}
      />,
    );
    const deps10 = screen.getByRole('group', { name: 'Dependencies for task 10' });
    const deps11 = screen.getByRole('group', { name: 'Dependencies for task 11' });
    const box10 = deps10.querySelector('input[type="checkbox"]') as HTMLInputElement;
    const box11 = deps11.querySelector('input[type="checkbox"]') as HTMLInputElement;

    fireEvent.click(box10);
    fireEvent.click(box11);
    fireEvent.click(screen.getByRole('button', { name: 'Start custom workflow' }));
    expect(screen.getByText('Task dependencies contain a cycle.')).toBeInTheDocument();
    expect(confirmChange).not.toHaveBeenCalled();

    fireEvent.click(box10);
    fireEvent.click(screen.getByRole('button', { name: 'Start custom workflow' }));
    expect(confirmChange).toHaveBeenCalledOnce();
    await confirmChange.mock.calls[0][3]();
    expect(spy).toHaveBeenCalledWith(
      'workflows',
      {
        goal_id: GOAL_ID,
        steps: [
          { task_id: 10, depends_on: [] },
          { task_id: 11, depends_on: [10] },
        ],
        max_parallel: 2,
        max_attempts: 3,
      },
      true,
      expect.any(Function),
      201,
    );
  });

  it('creates mixed task and note batches and surfaces replayed receipts in SearchPanel', async () => {
    const { spy, api } = mockApi(async () => ({
      items: [
        { operation: 'create_note', id: 21 },
        { operation: 'create_task', id: 22 },
      ],
      replayed: true,
    }));
    const { container } = render(<SearchPanel ctrl={makeCtrl({ api })} />);
    fireEvent.click(screen.getByRole('button', { name: 'Create tasks & notes' }));

    const dialog = container.querySelector('.batch-dialog') as HTMLDialogElement;
    expect(dialog).toHaveAttribute('open');
    const footer = dialog.querySelector('.dialog-footer');
    expect(footer).toBeInTheDocument();
    expect(footer).toContainElement(screen.getByRole('button', { name: 'Add task' }));
    expect(footer).toContainElement(screen.getByRole('button', { name: 'Add note' }));
    expect(footer).toContainElement(screen.getByRole('button', { name: 'Close' }));
    expect(footer).toContainElement(screen.getByRole('button', { name: 'Create batch' }));

    fireEvent.change(dialog.querySelector('input[id^="batch-title-"]')!, {
      target: { value: 'Study note' },
    });
    fireEvent.change(dialog.querySelector('textarea[id^="batch-content-"]')!, {
      target: { value: 'Notes body' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Add task' }));
    const titles = dialog.querySelectorAll('input[id^="batch-title-"]');
    expect(titles[1]).toHaveFocus();
    fireEvent.change(titles[1], { target: { value: 'Practice task' } });
    fireEvent.change(dialog.querySelector('input[type="date"]')!, {
      target: { value: '2027-12-31' },
    });
    fireEvent.change(dialog.querySelector('input[type="datetime-local"]')!, {
      target: { value: '2027-12-31T23:30' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Create batch' }));

    await waitFor(() => expect(screen.getByText('Replayed previous receipt.')).toBeInTheDocument());
    expect(screen.getByText('Note #21')).toBeInTheDocument();
    expect(screen.getByText('Task #22')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create batch' })).toBeDisabled();
    fireEvent.submit(dialog.querySelector('form')!);
    expect(spy).toHaveBeenCalledOnce();
    expect(spy).toHaveBeenCalledWith(
      'creations',
      {
        items: [
          { operation: 'create_note', args: { title: 'Study note', content: 'Notes body', tags: '' } },
          {
            operation: 'create_task',
            args: {
              title: 'Practice task',
              description: '',
              priority: 'medium',
              due_date: '',
              due_at: new Date('2027-12-31T23:30').toISOString(),
            },
          },
        ],
      },
      true,
      expect.any(Function),
      200,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    fireEvent.click(screen.getByRole('button', { name: 'Create tasks & notes' }));
    expect(screen.getByRole('button', { name: 'Create batch' })).toBeEnabled();
    expect(screen.getByLabelText('Title')).toHaveValue('');
  });
});
