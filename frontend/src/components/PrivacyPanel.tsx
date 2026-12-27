import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import { RequestError, SessionClosed } from '../lib/errors';
import { formatDate } from '../lib/time';
import type { ErasureRequestRecord, ErasureRequestsResponse } from '../lib/types';
import { validErasureRecord } from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';
import { TrashIcon } from './Icons';

export function PrivacyPanel({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const selfId = ctrl.accountRef.current?.subject_id;
  const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [requests, setRequests] = useState<ErasureRequestRecord[]>([]);
  const startedRef = useRef(false);

  const loadRequests = useCallback(async () => {
    const res = await ctrl.api<ErasureRequestsResponse>(
      'privacy/erasure-requests',
      undefined,
      false,
      (data) =>
        Boolean(data) &&
        typeof data === 'object' &&
        Array.isArray((data as ErasureRequestsResponse).requests) &&
        (data as ErasureRequestsResponse).requests.every(validErasureRecord),
    );
    const own = selfId ? res.requests.filter((req) => req.subject_id === selfId) : res.requests;
    setRequests(own);
    setError('');
    setLoaded(true);
    return 'Privacy requests refreshed.';
  }, [ctrl, selfId]);

  useEffect(() => {
    ctrl.registerRefreshHandler('settings:privacy', loadRequests);
    return () => ctrl.registerRefreshHandler('settings:privacy', null);
  }, [ctrl, loadRequests]);

  useEffect(() => {
    if (
      ctrl.activeTab !== 'settings' ||
      ctrl.settingsTab !== 'privacy' ||
      !ctrl.signedIn ||
      !ctrl.trustedOrigin ||
      loaded ||
      startedRef.current
    ) {
      return;
    }
    startedRef.current = true;
    let active = true;
    setLoading(true);
    setError('');
    loadRequests()
      .catch((err) => {
        if (!active || err instanceof SessionClosed) return;
        setError(err instanceof RequestError ? err.message : 'Unable to load erasure requests.');
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [ctrl.activeTab, ctrl.settingsTab, ctrl.signedIn, ctrl.trustedOrigin, loaded, loadRequests]);

  const submitErasure = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    ctrl.confirmChange(
      'Request data erasure?',
      'Submit a permanent erasure request for your account.',
      'Submit request',
      async () => {
        const created = await ctrl.api<ErasureRequestRecord>(
          'privacy/erasure-requests',
          { confirmation: 'ERASE_SUBJECT_DATA' },
          false,
          validErasureRecord,
          202,
        );
        setRequests((prev) => [
          created,
          ...prev.filter((item) => item.request_id !== created.request_id),
        ]);
        setLoaded(true);
        setError('');
        ctrl.refs.decisionDialogRef.current?.close();
        return 'Erasure request queued.';
      },
    );
  };

  return (
    <section aria-labelledby="privacy-heading">
      <h2 id="privacy-heading">Privacy &amp; erasure</h2>
      <p>Submit and track confirmation-gated data erasure requests for your own account.</p>
      {error && <p className="warning">{error}</p>}
      <div className="panel-grid">
        <form className="subcard" onSubmit={submitErasure}>
          <h3>Request account erasure</h3>
          <p>Erasure requests are processed asynchronously and cannot be undone once executed.</p>
          <div className="row">
            <button type="submit" className="danger-solid icon-btn" disabled={disabled}>
              <TrashIcon />
              <span>Request erasure</span>
            </button>
          </div>
        </form>
        <div>
          <h3>Your erasure requests</h3>
          {loading && !loaded ? (
            <p>Loading requests…</p>
          ) : !loaded ? (
            <p>Open Privacy or press Refresh to check status.</p>
          ) : !requests.length ? (
            <p>No erasure requests recorded.</p>
          ) : (
            <ul className="data-list" aria-label="Erasure requests">
              {requests.map((req) => (
                <li key={req.request_id} className="data-item">
                  <div className="between">
                    <strong className="id-text">{req.request_id}</strong>
                    <span
                      className={
                        req.status === 'failed'
                          ? 'badge badge-danger'
                          : req.status === 'pending'
                            ? 'badge badge-warn'
                            : 'badge'
                      }
                    >
                      {req.status}
                    </span>
                  </div>
                  <small>
                    Requested {formatDate(req.requested_at)}
                    {req.completed_at ? ` · Completed ${formatDate(req.completed_at)}` : ''}
                  </small>
                  {req.failure_code && (
                    <small className="warning">Failure: {req.failure_code}</small>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </section>
  );
}
