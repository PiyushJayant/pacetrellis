import type { ConsoleController } from '../state/useConsoleState';
import { LogOutIcon, RefreshIcon, SettingsIcon, UserIcon } from './Icons';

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
  const roleLabel = ctrl.role ? ctrl.role[0].toUpperCase() + ctrl.role.slice(1) : 'Account';
  const inSettings = ctrl.activeTab === 'settings';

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
      <div id="account" className="row header-controls" hidden={!ctrl.signedIn}>
        <span id="updated">{ctrl.updatedLabel}</span>
        <button
          id="refresh"
          type="button"
          className="icon-btn"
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
          <RefreshIcon />
          <span className="btn-label-sm">Refresh</span>
        </button>
        <button
          id="tab-settings"
          type="button"
          className={inSettings ? 'icon-btn active' : 'icon-btn'}
          title="Settings"
          aria-label="Settings"
          aria-current={inSettings ? 'page' : undefined}
          disabled={controlDisabled}
          onClick={() => ctrl.openSection('settings')}
        >
          <SettingsIcon />
          <span className="btn-label-sm">Settings</span>
        </button>
        <span className="header-divider" aria-hidden="true" />
        <span className="profile-chip" title={`Signed in as ${roleLabel}`}>
          <UserIcon />
          <span>{roleLabel}</span>
        </span>
        <button
          id="exit"
          type="button"
          className="plain icon-btn"
          title="Sign out"
          aria-label="Sign out"
          onClick={() => ctrl.clear()}
        >
          <LogOutIcon />
          <span className="btn-label-sm">Sign out</span>
        </button>
      </div>
    </header>
  );
}
