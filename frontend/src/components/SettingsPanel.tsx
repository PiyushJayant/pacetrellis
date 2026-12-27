import type { SettingsTab } from '../lib/types';
import type { ConsoleController } from '../state/useConsoleState';
import { EventTimeZoneFixes } from './EventTimeZoneFixes';
import { MemoryPanel } from './MemoryPanel';
import { NotificationSettingsPanel } from './NotificationSettingsPanel';
import { PrivacyPanel } from './PrivacyPanel';
import { TeamPanel } from './TeamPanel';

export function SettingsPanel({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const isAdmin = ctrl.role === 'admin' || ctrl.role === 'owner';

  const items: ReadonlyArray<{ id: SettingsTab; label: string }> = [
    { id: 'general', label: 'General' },
    { id: 'notifications', label: 'Notifications' },
    { id: 'calendar', label: 'Calendar time zones' },
    { id: 'privacy', label: 'Privacy' },
    ...(isAdmin ? [{ id: 'admin' as const, label: 'Admin' }] : []),
  ];

  const active =
    ctrl.settingsTab === 'admin' && !isAdmin ? 'general' : ctrl.settingsTab;

  return (
    <div className="panel settings-layout">
      <nav className="settings-nav" aria-label="Settings sections">
        {items.map((item) => (
          <button
            key={item.id}
            id={`subtab-${item.id}`}
            type="button"
            aria-current={active === item.id ? 'page' : undefined}
            className={active === item.id ? 'settings-link active' : 'settings-link'}
            disabled={disabled}
            onClick={() => ctrl.setSettingsTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </nav>
      <div className="settings-body">
        <div hidden={active !== 'general'}>
          <MemoryPanel ctrl={ctrl} />
        </div>
        <div hidden={active !== 'notifications'}>
          <NotificationSettingsPanel ctrl={ctrl} />
        </div>
        <div hidden={active !== 'calendar'}>
          <EventTimeZoneFixes ctrl={ctrl} />
        </div>
        <div hidden={active !== 'privacy'}>
          <PrivacyPanel ctrl={ctrl} />
        </div>
        {isAdmin && (
          <div hidden={active !== 'admin'}>
            <TeamPanel ctrl={ctrl} />
          </div>
        )}
      </div>
    </div>
  );
}
