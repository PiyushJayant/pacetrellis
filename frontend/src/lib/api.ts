import { RequestError, SessionClosed } from './errors';
import { readReply } from './sse';
import type { Account, AuthResponse, Credentials, HttpMethod } from './types';
import { validUuid } from './validators';

export function isTrustedOrigin(): boolean {
  return (
    location.protocol === 'https:' ||
    (location.protocol === 'http:' &&
      ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname))
  );
}

export interface ApiContext {
  getSession: () => number;
  getSignal: () => AbortSignal;
  getAccount: () => Account | null;
  setAccount: (next: Account) => void;
  scheduleExpiry: (ms: number) => void;
  clear: (message?: string) => void;
  keys: Map<string, string>;
  onProgress: (message: string) => void;
}

export interface AuthorizedOptions {
  method?: HttpMethod;
  handle403?: (detail: unknown) => string | undefined;
}

export async function rawRequest(
  ctx: ApiContext,
  path: string,
  headers: Record<string, string>,
  body?: string,
  timeout = 30000,
  method?: HttpMethod,
): Promise<Response> {
  const started = ctx.getSession();
  const finalHeaders = body ? { ...headers, 'Content-Type': 'application/json' } : headers;
  let response: Response;
  try {
    response = await fetch(path, {
      method: method ?? (body ? 'POST' : 'GET'),
      headers: finalHeaders,
      body,
      mode: 'same-origin',
      redirect: 'error',
      credentials: 'omit',
      cache: 'no-store',
      signal: AbortSignal.any([ctx.getSignal(), AbortSignal.timeout(timeout)]),
    });
  } catch {
    if (started !== ctx.getSession()) throw new SessionClosed();
    throw new RequestError(
      'Connection interrupted. Refresh to check the result before retrying.',
    );
  }
  // A response that outlives pagehide must never repopulate the restored page.
  if (started !== ctx.getSession()) throw new SessionClosed();
  return response;
}

const inFlightRefreshes = new WeakMap<
  ApiContext,
  { session: number; promise: Promise<void> }
>();

export async function authenticate(ctx: ApiContext, credentials?: Credentials): Promise<void> {
  const started = ctx.getSession();
  if (!credentials) {
    const existing = inFlightRefreshes.get(ctx);
    if (existing && existing.session === started) return existing.promise;
  }
  const run = async (): Promise<void> => {
    const current = ctx.getAccount();
    try {
      const response = await rawRequest(
        ctx,
        credentials ? '/auth/sign-in' : '/auth/refresh',
        {},
        JSON.stringify(credentials || { refresh_token: current?.refresh_token }),
      );
      if (!response.ok) {
        throw new RequestError(
          response.status === 503
            ? 'Sign-in is temporarily unavailable.'
            : 'Check your account and invitation, then sign in again.',
        );
      }
      const result = (await response.json()) as Partial<AuthResponse>;
      if (started !== ctx.getSession()) throw new SessionClosed();
      if (
        ![result.subject_id, result.tenant_id].every(validUuid) ||
        !['viewer', 'member', 'admin', 'owner'].includes(String(result.role)) ||
        ![result.id_token, result.refresh_token].every(
          (t) => typeof t === 'string' && t.length <= 8192 && !/\s/.test(t) && t.length > 0,
        ) ||
        !Number.isInteger(result.expires_in) ||
        (result.expires_in as number) <= 0 ||
        (result.expires_in as number) > 86400 ||
        (current &&
          (current.subject_id !== result.subject_id || current.tenant_id !== result.tenant_id))
      ) {
        throw new RequestError('Sign in with an active workspace account.');
      }
      if (result.role === 'viewer') {
        throw new RequestError('The console requires member, admin or owner access.');
      }
      const valid = result as AuthResponse;
      const lifetime = valid.expires_in * 1000;
      ctx.setAccount({ ...valid, until: Date.now() + lifetime });
      ctx.scheduleExpiry(lifetime);
    } catch (error) {
      if (started === ctx.getSession()) {
        ctx.clear(
          error instanceof RequestError
            ? error.message
            : 'Unable to verify this account. Sign in again.',
        );
      }
      throw new SessionClosed();
    }
  };
  if (credentials) return run();
  const promise = run().finally(() => {
    const active = inFlightRefreshes.get(ctx);
    if (active && active.promise === promise) inFlightRefreshes.delete(ctx);
  });
  inFlightRefreshes.set(ctx, { session: started, promise });
  return promise;
}

export async function authorized<T = unknown>(
  ctx: ApiContext,
  path: string,
  body?: unknown,
  keyed = false,
  stream = false,
  verify?: (result: unknown) => boolean,
  expectedStatus = 200,
  options?: AuthorizedOptions,
): Promise<T> {
  const started = ctx.getSession();
  const initial = ctx.getAccount();
  if (!initial) throw new SessionClosed();
  if (Date.now() >= initial.until) {
    ctx.clear('Session expired. Sign in again.');
    throw new SessionClosed();
  }
  // Refresh before sending. Never replay a rejected command with a new credential.
  if (Date.now() + 30000 >= initial.until) await authenticate(ctx);
  if (started !== ctx.getSession()) throw new SessionClosed();
  const active = ctx.getAccount();
  if (!active) throw new SessionClosed();
  const headers: Record<string, string> = { Authorization: 'Bearer ' + active.id_token };
  const json = body === undefined ? undefined : JSON.stringify(body);
  const method = options?.method ?? (json ? 'POST' : 'GET');
  const operation = method + ' ' + path + ' ' + json;
  if (keyed) {
    if (!ctx.keys.has(operation)) ctx.keys.set(operation, crypto.randomUUID());
    headers['Idempotency-Key'] = ctx.keys.get(operation) as string;
  }
  const response = await rawRequest(ctx, path, headers, json, stream ? 120000 : 30000, method);
  if (response.status === 403 && options?.handle403) {
    const failure = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    if (started !== ctx.getSession()) throw new SessionClosed();
    const handled = options.handle403(failure?.detail);
    if (handled) throw new RequestError(handled, 403);
  }
  if (response.status === 401 || response.status === 403) {
    ctx.clear('Access denied. Check your account and sign in again.');
    throw new SessionClosed();
  }
  if (!response.ok) {
    if (response.status === 409 && path === '/api/learning/plan') {
      const failure = (await response.json().catch(() => null)) as {
        detail?: { code?: string };
      } | null;
      if (started !== ctx.getSession()) throw new SessionClosed();
      if (failure?.detail?.code === 'unresolved_calendar') {
        throw new RequestError(
          'Open Settings → Calendar time zones to review missing time zones, then preview the schedule again.',
          409,
        );
      }
    }
    const messages: Record<number, string> = {
      400: 'The request could not be processed. Check your entries and try again.',
      404: 'This item is no longer available. Refresh the workspace.',
      409: 'The item changed or expired. Refresh before trying again.',
      413: 'The request is too large. Shorten your input and try again.',
      422: path.startsWith('/api/bookings/legacy/')
        ? 'Check the event time zone and UTC offset.'
        : path.startsWith('/api/task-goals') || path.startsWith('/api/console/goals')
          ? 'Check your entries and use IDs for tasks you own.'
          : 'Check your entries and try again.',
    };
    throw new RequestError(
      messages[response.status] ||
        'The service is unavailable. Refresh to verify the result before retrying.',
      response.status,
    );
  }
  let result: unknown;
  if (stream) {
    result = await readReply(response, () => started === ctx.getSession(), ctx.onProgress);
  } else {
    try {
      result = await response.json();
    } catch {
      if (started !== ctx.getSession()) throw new SessionClosed();
      throw new RequestError(
        'Unexpected response from the server. Refresh to verify the result before retrying.',
      );
    }
  }
  if (started !== ctx.getSession()) throw new SessionClosed();
  // A lost or unverified receipt must leave the key intact for an explicit retry.
  if (verify && (response.status !== expectedStatus || !verify(result))) {
    throw new RequestError('Unable to verify the result. Refresh before retrying.');
  }
  if (keyed) ctx.keys.delete(operation);
  return result as T;
}
