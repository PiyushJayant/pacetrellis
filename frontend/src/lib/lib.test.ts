import { describe, expect, it } from 'vitest';
import { readReply } from './sse';
import { legacyTime, validLegacyZone } from './time';
import { parseSelectedTaskIds, validApproval, validBooking, validTime } from './validators';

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
    expect(validLegacyZone('America/New_York')).toBe(true);
    expect(validLegacyZone('Unknown/City')).toBe(false);
    expect(legacyTime('2030-03-10T02:30:00', 'America/New_York', '-04:00')).toBeUndefined();
    expect(legacyTime('2030-03-10T02:30:00', 'America/New_York', '-05:00')).toBeUndefined();
    expect(legacyTime('2030-11-03T01:30:00.123456', 'America/New_York', '-04:00')).toBe(
      '2030-11-03T05:30:00.123456Z',
    );
    expect(legacyTime('2030-11-03T01:30:00.123456', 'America/New_York', '-05:00')).toBe(
      '2030-11-03T06:30:00.123456Z',
    );
  });

  it('validates booking, approval, and RFC 3339 timestamps', () => {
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
        },
        'pending',
      ),
    ).toBe(true);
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
