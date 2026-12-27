import { useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import type { ConsoleController } from '../state/useConsoleState';
import {
  ChevronDownIcon,
  LogOutIcon,
  RefreshIcon,
  SettingsIcon,
  UserIcon,
} from './Icons';

export function Header({ ctrl }: { ctrl: ConsoleController }) {
  const [menuOpen, setMenuOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const toggleRef = useRef<HTMLButtonElement>(null);

  const controlDisabled = ctrl.busy || !ctrl.trustedOrigin;
  const account = ctrl.signedIn ? ctrl.accountRef.current : null;
  const roleLabel = ctrl.role ? ctrl.role[0].toUpperCase() + ctrl.role.slice(1) : 'Account';
  const inSettings = ctrl.activeTab === 'settings';
  const refreshLabel =
    ctrl.activeTab === 'goals'
      ? 'Refresh goals and approvals'
      : ctrl.activeTab === 'notes'
        ? 'Refresh notes'
        : ctrl.activeTab === 'activity'
          ? 'Refresh activity'
          : 'Refresh settings';

  useEffect(() => {
    setMenuOpen(false);
  }, [ctrl.signedIn, ctrl.resetEpoch]);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        flushSync(() => setMenuOpen(false));
        toggleRef.current?.focus();
      }
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [menuOpen]);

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
      <div id="account" className="profile-dropdown" ref={containerRef} hidden={!ctrl.signedIn}>
        <button
          ref={toggleRef}
          id="profile-toggle"
          type="button"
          className="profile-trigger"
          aria-haspopup="true"
          aria-expanded={menuOpen}
          aria-controls="profile-menu"
          aria-label={`Account menu (${roleLabel})`}
          onClick={() => flushSync(() => setMenuOpen((prev) => !prev))}
        >
          <span className="profile-avatar" aria-hidden="true">
            <UserIcon width="16" height="16" />
          </span>
          <span>{roleLabel}</span>
          <ChevronDownIcon className="icon profile-chevron" width="16" height="16" />
        </button>
        <div
          id="profile-menu"
          role="menu"
          className="profile-menu"
          aria-label="Account menu"
          hidden={!menuOpen}
          onKeyDown={(event) => {
            const items = Array.from(
              event.currentTarget.querySelectorAll<HTMLButtonElement>(
                '[role="menuitem"]:not(:disabled)',
              ),
            );
            if (!items.length) return;
            const currentIndex = items.indexOf(document.activeElement as HTMLButtonElement);
            let nextIndex: number | null = null;
            if (event.key === 'ArrowDown') nextIndex = (currentIndex + 1) % items.length;
            else if (event.key === 'ArrowUp')
              nextIndex = (currentIndex - 1 + items.length) % items.length;
            else if (event.key === 'Home') nextIndex = 0;
            else if (event.key === 'End') nextIndex = items.length - 1;
            if (nextIndex === null) return;
            event.preventDefault();
            items[nextIndex].focus();
          }}
        >
          <div className="profile-meta" role="none">
            <div className="between">
              <span className="badge">{roleLabel}</span>
              <span id="updated">{ctrl.updatedLabel}</span>
            </div>
            {account && (
              <dl className="profile-ids">
                <div>
                  <dt>Account ID</dt>
                  <dd className="id-text">{account.subject_id}</dd>
                </div>
                <div>
                  <dt>Workspace ID</dt>
                  <dd className="id-text">{account.tenant_id}</dd>
                </div>
              </dl>
            )}
          </div>
          <div className="profile-menu-divider" role="separator" aria-hidden="true" />
          <button
            id="refresh"
            type="button"
            role="menuitem"
            className="profile-item icon-btn"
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
            <span>Refresh</span>
          </button>
          <button
            id="tab-settings"
            type="button"
            role="menuitem"
            className={inSettings ? 'profile-item icon-btn active' : 'profile-item icon-btn'}
            aria-label="Settings"
            aria-current={inSettings ? 'page' : undefined}
            disabled={controlDisabled}
            onClick={() => {
              flushSync(() => setMenuOpen(false));
              ctrl.openSection('settings');
              ctrl.refs.headingRef.current?.focus();
            }}
          >
            <SettingsIcon />
            <span>Settings</span>
          </button>
          <div className="profile-menu-divider" role="separator" aria-hidden="true" />
          <button
            id="exit"
            type="button"
            role="menuitem"
            className="profile-item profile-item-danger icon-btn"
            aria-label="Sign out"
            onClick={() => {
              setMenuOpen(false);
              ctrl.clear();
            }}
          >
            <LogOutIcon />
            <span>Sign out</span>
          </button>
        </div>
      </div>
    </header>
  );
}
