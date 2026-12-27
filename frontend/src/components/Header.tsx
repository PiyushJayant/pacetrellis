import type { ConsoleController } from '../state/useConsoleState';

export function Header({ ctrl }: { ctrl: ConsoleController }) {
  const controlDisabled = ctrl.busy || !ctrl.trustedOrigin;
  const refreshLabel =
    ctrl.activeTab === 'goals'
      ? 'Refresh goals and approvals'
      : ctrl.activeTab === 'notes'
        ? 'Refresh notes'
        : ctrl.activeTab === 'activity'
          ? 'Refresh activity'
          : 'Refresh settings';

  return (
    <header>
      <div className="brand">
        <svg viewBox="0 0 40 40" width="36" height="36" aria-hidden="true">
          <rect width="40" height="40" rx="11" fill="#0c6257" />
          <path d="M9 20l7 7 15-15" stroke="#e1ffd0" strokeWidth="4" fill="none" />
          <path d="M22 29l9-9" stroke="#a8e7ca" strokeWidth="3" />
        </svg>
        PaceTrellis
      </div>
      <div id="account" className="row" hidden={!ctrl.signedIn}>
        <span id="updated">{ctrl.updatedLabel}</span>
        <button
          id="refresh"
          type="button"
          title={refreshLabel}
          aria-label={refreshLabel}
          disabled={controlDisabled}
          onClick={() =>
            void ctrl.action(async () => {
              const handler = ctrl.getActiveRefreshHandler();
              if (handler) {
                const msg = await handler();
                return msg || 'Section refreshed.';
              }
              ctrl.closeTimeZoneFixes();
              ctrl.clearCompletedReviews();
              await ctrl.refresh();
              return 'Workspace refreshed.';
            })
          }
        >
          Refresh
        </button>
        <button id="exit" type="button" className="plain" onClick={() => ctrl.clear()}>
          Sign out
        </button>
      </div>
    </header>
  );
}
