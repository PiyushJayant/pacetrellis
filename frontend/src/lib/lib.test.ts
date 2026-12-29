import { describe, expect, it, vi } from 'vitest';
import { stubAbortSignalHelpers } from '../test-utils';
import { type ApiContext, authorized } from './api';
import { appendTranscript, speechErrorMessage } from './speech';
import { readReply } from './sse';
import { formatTime, resolveEventTime, setClockPreference, validEventZone, validZone } from './time';
import { createdGoal, parseSelectedTaskIds, validApproval, validBooking, validTime } from './validators';
import {
  extractChatTurns,
  validBatchReceipt,
  validGoalDetail,
  validGoalTasks,
  validMemoryRecord,
  validMemoryValue,
  validNoteDetail,
  validPendingInvitation,
  validQuietHours,
  validSessionDetail,
  validSessionList,
  validWatchNotification,
  validWatchSettings,
  validWorkflowDraft,
  validWorkflowRun,
} from './workspaceValidators';

function sseResponse(chunks: string[], contentType = 'text/event-stream; charset=utf-8'): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(stream, { headers: { 'Content-Type': contentType } });
}

describe('validators and time helpers', () => {
  it('validates task ID ordering, uniqueness, and max 32 limit', () => {
    expect(parseSelectedTaskIds('')).toEqual([]);
    expect(parseSelectedTaskIds('8, 4, 2')).toEqual([8, 4, 2]);
    expect(parseSelectedTaskIds('1, 1')).toBeNull();
    expect(parseSelectedTaskIds('0')).toBeNull();
    expect(parseSelectedTaskIds('9007199254740992')).toBeNull();
    expect(
      parseSelectedTaskIds(Array.from({ length: 33 }, (_, i) => i + 1).join(',')),
    ).toBeNull();
  });

  it('rejects DST gaps and distinguishes repeated-hour folds', () => {
    expect(validEventZone('America/New_York')).toBe(true);
    expect(validEventZone('Unknown/City')).toBe(false);
    expect(resolveEventTime('2030-03-10T02:30:00', 'America/New_York', '-04:00')).toBeUndefined();
    expect(resolveEventTime('2030-03-10T02:30:00', 'America/New_York', '-05:00')).toBeUndefined();
    expect(resolveEventTime('2030-11-03T01:30:00.123456', 'America/New_York', '-04:00')).toBe(
      '2030-11-03T05:30:00.123456Z',
    );
    expect(resolveEventTime('2030-11-03T01:30:00.123456', 'America/New_York', '-05:00')).toBe(
      '2030-11-03T06:30:00.123456Z',
    );
  });

  it('respects 12h and 24h clock preference overrides', () => {
    try {
      setClockPreference('24h');
      expect(formatTime('2030-03-04T15:30:00Z', 'UTC')).toContain('15:30');
      setClockPreference('12h');
      expect(formatTime('2030-03-04T15:30:00Z', 'UTC')).toMatch(/3:30/);
    } finally {
      setClockPreference(null);
    }
  });

  it('validates booking, approval with optional targets, and RFC 3339 timestamps', () => {
    expect(validTime('2030-03-04T11:30:00Z')).toBe(true);
    expect(validTime('2030-02-30T11:30:00Z')).toBe(false);
    expect(
      validBooking(
        {
          booking_id: '11111111-1111-4111-8111-111111111111',
          state: 'pending',
          event_id: null,
          title: 'Study',
          description: '',
          start: '2030-03-04T11:30:00Z',
          timezone: 'Asia/Kolkata',
          duration_minutes: 45,
          study: null,
          expires_at: '2030-03-04T10:05:00Z',
        },
        'pending',
      ),
    ).toBe(true);
    expect(
      validApproval(
        {
          approval_id: '11111111-1111-4111-8111-111111111111',
          state: 'pending',
          operation: 'delete_task',
          ids: [1],
          status: null,
          expires_at: '2030-03-04T10:05:00Z',
          targets: [{ id: 1, title: 'Read chapter 1', kind: 'task' }],
        },
        'pending',
      ),
    ).toBe(true);
    expect(
      validApproval(
        {
          approval_id: '11111111-1111-4111-8111-111111111111',
          state: 'pending',
          operation: 'delete_task',
          ids: [1],
          status: null,
          expires_at: '2030-03-04T10:05:00Z',
          targets: [{ id: 99, title: 'Wrong id', kind: 'task' }],
        },
        'pending',
      ),
    ).toBe(false);
  });
});

describe('readReply SSE parser', () => {
  it('returns final non-tool model text and strips thoughts', async () => {
    const progress: string[] = [];
    const response = sseResponse([
      'data: {"partial":true,"content":{"role":"model","parts":[{"text":"..."}]}}\n\n',
      'data: {"content":{"role":"model","parts":[{"thought":true,"text":"hidden"},{"text":"Final answer"}]}}\n\n',
    ]);
    await expect(readReply(response, () => true, (m) => progress.push(m))).resolves.toBe(
      'Final answer',
    );
    expect(progress.length).toBeGreaterThan(0);
  });

  it('rejects tool events, error frames, wrong finishReason, and trailing partial bytes', async () => {
    const bad = [
      sseResponse(['data: {"error":"boom"}\n\n']),
      sseResponse(['data: {"finishReason":"MAX_TOKENS","content":{"role":"model","parts":[{"text":"hi"}]}}\n\n']),
      sseResponse(['data: {"content":{"role":"model","parts":[{"functionCall":{"name":"x"}}]}}\n\n']),
      sseResponse(['data: {"content":{"role":"model","parts":[{"text":"ok"}]}}\n\ndata: {"partial":true}\n\n']),
      sseResponse(['data: {"content":{"role":"model","parts":[{"text":"ok"}]}}\n\n'], 'application/json'),
    ];
    for (const response of bad) {
      await expect(readReply(response, () => true, () => {})).rejects.toThrow(/interrupted/i);
    }
  });
});

describe('workspaceValidators', () => {
  it('validates watch quiet hours and subscription payloads', () => {
    expect(validQuietHours('', '')).toBe(true);
    expect(validQuietHours('22:00', '')).toBe(false);
    expect(validQuietHours('22:00', '22:00')).toBe(false);
    expect(validQuietHours('22:00', '07:00')).toBe(true);
    expect(
      validWatchSettings({
        source: 'task',
        timezone: 'Asia/Kolkata',
        muted: false,
        quiet_start: '22:00',
        quiet_end: '07:00',
      }),
    ).toBe(true);
  });

  it('validates typed memory values, workflow runs with titles, goal tasks, notes, and invitations', () => {
    expect(validMemoryValue('timezone', 'Asia/Kolkata')).toBe(true);
    expect(validMemoryValue('timezone', 'Not/AZone')).toBe(false);
    expect(validMemoryValue('language', 'hi')).toBe(true);
    expect(validMemoryValue('language', 'zz')).toBe(false);
    expect(validMemoryValue('time_format', '24h')).toBe(true);
    expect(validMemoryValue('work_hours', '09:00-17:30')).toBe(true);
    expect(validMemoryValue('work_hours', '18:00-09:00')).toBe(false);
    expect(
      validWorkflowRun({
        run_id: 'dddddddd-dddd-4ddd-8ddd-ddddddddddd1',
        goal_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
        version: 1,
        state: 'active',
        steps: [{ task_id: 1, depends_on: [], title: 'Draft outline' }],
      }),
    ).toBe(true);
    expect(
      validGoalTasks({
        goal_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
        tasks: [
          { task_id: 1, title: 'Read chapter 1', status: 'done' },
          { task_id: 2, title: null, status: 'missing' },
        ],
      }),
    ).toBe(true);
    expect(
      validNoteDetail({
        note_id: 12,
        title: 'Raft notes',
        content: 'Safety invariants',
        tags: 'systems,consensus',
        created_at: '2030-01-02T09:00:00Z',
      }),
    ).toBe(true);
    expect(
      validPendingInvitation({
        invitation_id: '77777777-7777-4777-8777-777777777777',
        target: '88888888-8888-4888-8888-888888888888',
        actor: '11111111-1111-4111-8111-111111111111',
        role: 'member',
        created_at: '2030-01-01T10:00:00Z',
        expires_at: '2030-01-02T10:00:00Z',
      }),
    ).toBe(true);
  });
});

describe('workspaceValidators negative cases and api refresh deduplication', () => {
  it('rejects invalid titles, bounds, enums, and oversized watch zones', () => {
    expect(validZone('America/Argentina/Buenos_Aires')).toBe(true);
    expect(validZone('A'.repeat(80))).toBe(false);
    expect(validZone('A'.repeat(81))).toBe(false);
    expect(
      validWorkflowRun({
        run_id: 'dddddddd-dddd-4ddd-8ddd-ddddddddddd1',
        goal_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
        version: 1,
        state: 'active',
        steps: [{ task_id: 1, depends_on: [], title: 'x'.repeat(181) }],
      }),
    ).toBe(false);
    expect(
      validGoalTasks({
        goal_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1',
        tasks: [{ task_id: 1, title: 'x'.repeat(181), status: 'done' }],
      }),
    ).toBe(false);
    expect(
      validNoteDetail({
        note_id: 12,
        title: 'x'.repeat(257),
        content: 'Body',
        tags: '',
        created_at: '2030-01-02T09:00:00Z',
      }),
    ).toBe(false);
    expect(
      validPendingInvitation({
        invitation_id: '77777777-7777-4777-8777-777777777777',
        target: '88888888-8888-4888-8888-888888888888',
        actor: '11111111-1111-4111-8111-111111111111',
        role: 'superadmin',
        created_at: '2030-01-01T10:00:00Z',
        expires_at: '2030-01-02T10:00:00Z',
      }),
    ).toBe(false);
    expect(
      validMemoryRecord({
        topic: 'language',
        value: 'hi',
        version: 1,
        kind: 'preference',
        source: 'user_confirmed',
        evidence_days: ['2030-01-01'],
        updated_at: '2030-01-01T10:00:00Z',
        expires_at: '2030-02-01T10:00:00Z',
      }),
    ).toBe(true);
    expect(
      validMemoryRecord({
        topic: 'language',
        value: 'hi',
        version: 1,
        kind: 'unknown',
        source: 'user_confirmed',
        evidence_days: [],
        updated_at: '2030-01-01T10:00:00Z',
        expires_at: '2030-02-01T10:00:00Z',
      }),
    ).toBe(false);
    expect(
      validWatchNotification({
        activity_event_id: 1,
        entity_id: 2,
        source: 'task',
        kind: 'task_completed',
        received_at: '2030-01-01T10:00:00Z',
        delivered_at: 'not-a-timestamp',
      }),
    ).toBe(false);
  });

  it('deduplicates concurrent /auth/refresh calls inside the expiry window', async () => {
    const restore = stubAbortSignalHelpers();
    const subject_id = '11111111-1111-4111-8111-111111111111';
    const tenant_id = '22222222-2222-4222-8222-222222222222';
    let account = {
      subject_id,
      tenant_id,
      role: 'admin' as const,
      id_token: 'old',
      refresh_token: 'ref-1',
      expires_in: 3600,
      until: Date.now() + 5000,
    };
    const ctx: ApiContext = {
      getSession: () => 1,
      getSignal: () => new AbortController().signal,
      getAccount: () => account,
      setAccount: (next) => {
        account = next as typeof account;
      },
      scheduleExpiry: vi.fn(),
      clear: vi.fn(),
      keys: new Map(),
      onProgress: vi.fn(),
    };
    let refreshCount = 0;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === '/auth/refresh') {
          refreshCount += 1;
          await new Promise((resolve) => setTimeout(resolve, 10));
          return Response.json({
            subject_id,
            tenant_id,
            role: 'admin',
            id_token: 'new-tok',
            refresh_token: 'ref-2',
            expires_in: 3600,
          });
        }
        return Response.json({ ok: true });
      }),
    );
    try {
      await Promise.all([
        authorized(ctx, 'tenant/members'),
        authorized(ctx, 'tenant/invitations'),
        authorized(ctx, 'privacy/erasure-requests'),
      ]);
      expect(refreshCount).toBe(1);
      expect(account.id_token).toBe('new-tok');
      expect(ctx.clear).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
      restore();
    }
  });
});

describe('Option 1 validators and helpers', () => {
  it('validates session lists, session details, and extracts safe chat turns', () => {
    expect(validSessionList([{ id: 'abc_123', lastUpdateTime: 1893456000 }])).toBe(true);
    expect(validSessionList([{ id: 'dup' }, { id: 'dup' }])).toBe(false);
    expect(validSessionList([{ id: 'bad id' }])).toBe(false);
    expect(validSessionDetail({ id: 'abc_123', events: [] }, 'abc_123')).toBe(true);
    expect(validSessionDetail({ id: 'other', events: [] }, 'abc_123')).toBe(false);
    expect(
      extractChatTurns([
        { content: { role: 'user', parts: [{ text: 'First?' }] } },
        { partial: true, content: { role: 'model', parts: [{ text: 'partial' }] } },
        {
          content: {
            role: 'model',
            parts: [{ thought: true, text: 'hidden' }, { text: 'Answer 1' }],
          },
        },
        { content: { role: 'user', parts: [{ text: 'Unsafe?' }] } },
        { errorCode: 'REPLY_UNAVAILABLE', errorMessage: 'raw' },
      ]),
    ).toEqual([
      { id: 1, prompt: 'First?', reply: 'Answer 1' },
      {
        id: 2,
        prompt: 'Unsafe?',
        reply: 'This reply is unavailable. Please try asking again.',
      },
    ]);
  });

  it('validates goal details, batch creation receipts, workflow DAGs, and check interval', () => {
    const goalId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1';
    const baseDetail = {
      goal_id: goalId,
      version: 2,
      outcome: 'Ship feature',
      source_request: 'Original prompt',
      state: 'active',
      deadline: '2030-05-01T10:00:00Z',
      task_ids: [1, 2],
      done_ids: [1],
      done_count: 1,
      blocker: null,
      failure_reason: null,
      check_interval_seconds: 3600,
      max_checks: 100,
      checks_used: 3,
      approval_id: null,
      approval_task_id: null,
      approval_expires_at: null,
      next_action: 'check_tasks',
      notifications: [
        { version: 2, kind: 'progress', done_count: 1, created_at: '2030-01-01T10:00:00Z' },
      ],
    };
    expect(validGoalDetail(baseDetail, goalId)).toBe(true);
    expect(validGoalDetail({ ...baseDetail, checks_used: 101 }, goalId)).toBe(false);
    expect(validGoalDetail({ ...baseDetail, approval_id: 'bad-uuid' }, goalId)).toBe(false);

    expect(
      validBatchReceipt(
        {
          items: [
            { operation: 'create_task', id: 1 },
            { operation: 'create_note', id: 2 },
          ],
          replayed: false,
        },
        ['create_task', 'create_note'],
      ),
    ).toBe(true);
    expect(
      validBatchReceipt(
        {
          items: [
            { operation: 'create_note', id: 2 },
            { operation: 'create_task', id: 1 },
          ],
          replayed: false,
        },
        ['create_task', 'create_note'],
      ),
    ).toBe(false);
    expect(
      validBatchReceipt(
        {
          items: [
            { operation: 'create_task', id: 1 },
            { operation: 'create_task', id: 1 },
          ],
          replayed: true,
        },
        ['create_task', 'create_task'],
      ),
    ).toBe(false);

    expect(
      validWorkflowDraft([
        { task_id: 1, depends_on: [] },
        { task_id: 2, depends_on: [1] },
        { task_id: 3, depends_on: [1] },
        { task_id: 4, depends_on: [2, 3] },
      ]),
    ).toBeNull();
    expect(
      validWorkflowDraft([
        { task_id: 1, depends_on: [2] },
        { task_id: 2, depends_on: [1] },
      ]),
    ).toMatch(/cycle/i);
    expect(validWorkflowDraft([{ task_id: 1, depends_on: [9] }])).toMatch(/Dependencies/);
    expect(
      validWorkflowDraft([
        { task_id: 1, depends_on: [] },
        { task_id: 1, depends_on: [] },
      ]),
    ).toMatch(/only once/);

    expect(
      createdGoal(
        {
          goal_id: goalId,
          version: 1,
          state: 'active',
          outcome: 'Ship',
          source_request: 'Ship',
          task_ids: [1],
          max_checks: 50,
          check_interval_seconds: 900,
          deadline: '2030-05-01T10:00:00Z',
        },
        {
          outcome: 'Ship',
          source_request: 'Ship',
          task_ids: [1],
          max_checks: 50,
          check_interval_seconds: 1800,
          deadline: '2030-05-01T10:00:00Z',
        },
      ),
    ).toBe(false);
  });
});

describe('speech helper', () => {
  it('appends transcripts cleanly, strips NULs, and reports truncation at maxLength', () => {
    expect(appendTranscript('', '  hello\0 world  ')).toEqual({
      value: 'hello world',
      truncated: false,
    });
    expect(appendTranscript('Draft', 'more words')).toEqual({
      value: 'Draft more words',
      truncated: false,
    });
    expect(appendTranscript('Line 1\n', 'Line 2')).toEqual({
      value: 'Line 1\nLine 2',
      truncated: false,
    });
    expect(appendTranscript('a'.repeat(8), 'bcde', 10)).toEqual({
      value: 'aaaaaaaa b',
      truncated: true,
    });
    expect(appendTranscript('Keep me', '   \0  ')).toEqual({
      value: 'Keep me',
      truncated: false,
    });
  });

  it('maps speech recognition error codes and suppresses intentional abort', () => {
    expect(speechErrorMessage('aborted')).toBe('');
    expect(speechErrorMessage('not-allowed')).toMatch(/denied/i);
    expect(speechErrorMessage('service-not-allowed')).toMatch(/denied/i);
    expect(speechErrorMessage('audio-capture')).toMatch(/microphone/i);
    expect(speechErrorMessage('no-speech')).toMatch(/no speech/i);
    expect(speechErrorMessage('network')).toMatch(/connection/i);
    expect(speechErrorMessage('language-not-supported')).toMatch(/language/i);
    expect(speechErrorMessage('something-else')).toMatch(/unexpectedly/i);
  });
});
