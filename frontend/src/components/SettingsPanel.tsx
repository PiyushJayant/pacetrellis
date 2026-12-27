import type { SettingsTab } from '../lib/types';
import type { ConsoleController } from '../state/useConsoleState';
import { EventTimeZoneFixes } from './EventTimeZoneFixes';
import { BellRingIcon, CalendarClockIcon, ShieldIcon, SlidersIcon, UsersIcon } from './Icons';
import { MemoryPanel } from './MemoryPanel';
import { NotificationSettingsPanel } from './NotificationSettingsPanel';
import { PrivacyPanel } from './PrivacyPanel';
import { TeamPanel } from './TeamPanel';

export function SettingsPanel({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const isAdmin = ctrl.role === 'admin' || ctrl.role === 'owner';

  const items: ReadonlyArray<{ id: SettingsTab; label: string; Icon: typeof SlidersIcon }> = [
    { id: 'general', label: 'General', Icon: SlidersIcon },
    { id: 'notifications', label: 'Notifications', Icon: BellRingIcon },
    { id: 'calendar', label: 'Calendar time zones', Icon: CalendarClockIcon },
    { id: 'privacy', label: 'Privacy', Icon: ShieldIcon },
    ...(isAdmin ? [{ id: 'admin' as const, label: 'Admin', Icon: UsersIcon }] : []),
  ];

  const active =
    ctrl.settingsTab === 'admin' && !isAdmin ? 'general' : ctrl.settingsTab;

  return (
    <div className="panel settings-layout">
      <nav className="settings-nav" aria-label="Settings sections">
        {items.map(({ id, label, Icon }) => (
          <button
            key={id}
            id={`subtab-${id}`}
            type="button"
            aria-current={active === id ? 'page' : undefined}
            className={
              active === id ? 'settings-link icon-btn active' : 'settings-link icon-btn'
            }
            disabled={disabled}
            onClick={() => ctrl.setSettingsTab(id)}
          >
            <Icon />
            <span>{label}</span>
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
