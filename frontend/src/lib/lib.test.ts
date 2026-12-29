import { describe, expect, it, vi } from 'vitest';
import { stubAbortSignalHelpers } from '../test-utils';
import { type ApiContext, authorized } from './api';
import { readReply } from './sse';
import { formatTime, resolveEventTime, setClockPreference, validEventZone, validZone } from './time';
import { parseSelectedTaskIds, validApproval, validBooking, validTime } from './validators';
import {
  validGoalTasks,
  validMemoryRecord,
  validMemoryValue,
  validNoteDetail,
  validPendingInvitation,
  validQuietHours,
  validWatchNotification,
  validWatchSettings,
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
