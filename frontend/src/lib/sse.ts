import { RequestError, SessionClosed } from './errors';

interface StreamEvent {
  error?: unknown;
  errorCode?: unknown;
  errorMessage?: unknown;
  error_code?: unknown;
  error_message?: unknown;
  partial?: unknown;
  finishReason?: unknown;
  finish_reason?: unknown;
  content?: {
    role?: unknown;
    parts?: Array<{
      thought?: unknown;
      text?: unknown;
      functionCall?: unknown;
      functionResponse?: unknown;
      executableCode?: unknown;
      codeExecutionResult?: unknown;
      function_call?: unknown;
      function_response?: unknown;
      executable_code?: unknown;
      code_execution_result?: unknown;
    }>;
  };
}

export async function readReply(
  response: Response,
  isCurrentSession: () => boolean,
  onProgress: (message: string) => void,
): Promise<string> {
  // ADK sends partial text, tool events and the complete model answer. Show
  // progress while streaming and publish only the final, non-tool response.
  const interrupted = new RequestError(
    'Reply interrupted. Refresh to verify changes before retrying.',
  );
  if (
    !response.body ||
    !/^text\/event-stream(?:;|$)/i.test(response.headers.get('Content-Type') ?? '')
  ) {
    throw interrupted;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let bytes = 0;
  let pending = '';
  let reply = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (!isCurrentSession()) throw new SessionClosed();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > 1024 * 1024) throw interrupted;
      const frames = (pending + decoder.decode(value, { stream: true })).split(/\r?\n\r?\n/);
      pending = frames.pop() ?? '';
      for (const frame of frames) {
        const data = frame
          .split(/\r?\n/)
          .filter((line) => line.startsWith('data:'))
          .map((line) => line.slice(5))
          .join('\n');
        if (!data) continue;
        const event = JSON.parse(data) as StreamEvent;
        if (
          event.error ||
          event.errorCode ||
          event.errorMessage ||
          event.error_code ||
          event.error_message
        ) {
          throw interrupted;
        }
        // The HTTP filter replaces model deltas with content-free progress markers.
        // A marker starts a new reply even if the stream ends before its final text.
        reply = '';
        if (event.partial) {
          onProgress('Receiving reply…');
          continue;
        }
        if (
          [event.finishReason, event.finish_reason].some(
            (reason) => reason != null && reason !== 'STOP',
          )
        ) {
          throw interrupted;
        }
        const parts = event.content?.parts;
        if (event.content?.role !== 'model' || !Array.isArray(parts)) continue;
        onProgress('Receiving reply…');
        if (
          parts.some(
            (p) =>
              p.functionCall ||
              p.functionResponse ||
              p.executableCode ||
              p.codeExecutionResult ||
              p.function_call ||
              p.function_response ||
              p.executable_code ||
              p.code_execution_result,
          )
        ) {
          continue;
        }
        reply = parts
          .filter((p) => !p.thought && typeof p.text === 'string')
          .map((p) => p.text as string)
          .join('')
          .trim();
      }
    }
    if ((pending + decoder.decode()).trim() || !reply) throw interrupted;
    return reply;
  } catch (error) {
    await reader.cancel().catch(() => {});
    if (error instanceof SessionClosed) throw error;
    throw interrupted;
  } finally {
    reader.releaseLock();
  }
}
