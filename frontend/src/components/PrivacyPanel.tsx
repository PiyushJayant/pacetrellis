import { type FormEvent, useCallback, useState } from 'react';
import { formatDate } from '../lib/time';
import type { ErasureRequestRecord, ErasureRequestsResponse } from '../lib/types';
import { validErasureRecord } from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';
import { usePanelLoader } from '../state/usePanelLoader';
import { TrashIcon } from './Icons';

function erasureBadgeClass(status: string): string {
  if (status === 'failed') return 'badge badge-danger';
  if (status === 'pending' || status === 'processing') return 'badge badge-warn';
  return 'badge';
}

export function PrivacyPanel({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const selfId = ctrl.accountRef.current?.subject_id;
  const [requests, setRequests] = useState<ErasureRequestRecord[]>([]);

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
  }, [ctrl, selfId]);

  const { loaded, loading, error, setError, reload } = usePanelLoader(ctrl, {
    active:
      ctrl.activeTab === 'settings' &&
      ctrl.settingsTab === 'privacy' &&
      ctrl.signedIn &&
      ctrl.trustedOrigin,
    handlerKey: 'settings:privacy',
    load: loadRequests,
    refreshMessage: 'Privacy requests refreshed.',
    fallbackError: 'Unable to load erasure requests.',
  });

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
      {error && (
        <div className="warning-row">
          <p className="warning">{error}</p>
          <button type="button" disabled={disabled} onClick={reload}>
            Retry
          </button>
        </div>
      )}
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
          <small>Showing recent requests from the latest 100 workspace records.</small>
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
                    <span className={erasureBadgeClass(req.status)}>{req.status}</span>
                  </div>
                  <small>
                    Requested {formatDate(req.requested_at)}
                    {req.completed_at ? ` · Completed ${formatDate(req.completed_at)}` : ''}
                  </small>
                  {req.failure_code && (
                    <small className="warning">
                      Failure: {req.failure_code.replaceAll('_', ' ')}
                    </small>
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
