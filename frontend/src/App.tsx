import { ActivityFeed } from './components/ActivityFeed';
import { ApprovalsInbox } from './components/ApprovalsInbox';
import { ChatPanel } from './components/ChatPanel';
import { ConfirmDialog } from './components/ConfirmDialog';
import { GoalDetail } from './components/GoalDetail';
import { GoalsRail } from './components/GoalsRail';
import { Header } from './components/Header';
import { BellIcon, FileTextIcon, PlusIcon, TargetIcon } from './components/Icons';
import { NewGoalDialog } from './components/NewGoalDialog';
import { SearchPanel } from './components/SearchPanel';
import { SettingsPanel } from './components/SettingsPanel';
import { SignInView } from './components/SignInView';
import type { WorkspaceTab } from './lib/types';
import { useConsoleState } from './state/useConsoleState';

const PRIMARY_TABS: ReadonlyArray<{
  id: Exclude<WorkspaceTab, 'settings'>;
  label: string;
  Icon: typeof TargetIcon;
}> = [
  { id: 'goals', label: 'Goals', Icon: TargetIcon },
  { id: 'notes', label: 'Notes', Icon: FileTextIcon },
  { id: 'activity', label: 'Activity', Icon: BellIcon },
];

const SECTION_HEADINGS: Record<WorkspaceTab, string> = {
  goals: 'Goals',
  notes: 'Notes',
  activity: 'Activity',
  settings: 'Settings',
};

export function App() {
  const ctrl = useConsoleState();
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const filtered = ctrl.goals.filter((g) => ctrl.filter === 'all' || ctrl.filter === g.state);
  const focus = filtered.find((g) => g.goal_id === ctrl.selected) || filtered[0];
  const activeLabel = SECTION_HEADINGS[ctrl.activeTab];

  const openNewGoal = () => {
    ctrl.resetPicker();
    ctrl.setDeadlineZone(Intl.DateTimeFormat().resolvedOptions().timeZone);
    ctrl.setCreateAlert('');
    ctrl.refs.createDialogRef.current?.showModal();
  };

  return (
    <>
      <a className="skip" href="#main">
        Skip to content
      </a>
      <Header ctrl={ctrl} />
      <main
        ref={ctrl.refs.mainRef}
        id="main"
        aria-busy={ctrl.busy ? 'true' : undefined}
      >
        <p
          id="notice"
          role={ctrl.noticeError ? 'alert' : 'status'}
          aria-live={ctrl.noticeError ? 'assertive' : 'polite'}
          className={ctrl.noticeError ? 'error' : undefined}
        >
          {ctrl.noticeText}
        </p>
        <SignInView ctrl={ctrl} />
        <section id="workspace" hidden={!ctrl.signedIn} aria-labelledby="heading">
          <div className="between">
            <h1 ref={ctrl.refs.headingRef} id="heading" tabIndex={-1}>
              {activeLabel}
            </h1>
            {ctrl.activeTab === 'goals' && (
              <button
                id="new"
                type="button"
                className="primary icon-btn"
                disabled={disabled}
                onClick={openNewGoal}
              >
                <PlusIcon />
                <span>New goal</span>
              </button>
            )}
          </div>
          <div className="tabs" role="tablist" aria-label="Workspace sections">
            {PRIMARY_TABS.map(({ id, label, Icon }) => (
              <button
                key={id}
                id={`tab-${id}`}
                type="button"
                role="tab"
                aria-selected={ctrl.activeTab === id}
                className={ctrl.activeTab === id ? 'tab active icon-btn' : 'tab icon-btn'}
                disabled={disabled}
                onClick={() => ctrl.openSection(id)}
              >
                <Icon />
                <span>{label}</span>
              </button>
            ))}
          </div>
          <div hidden={ctrl.activeTab !== 'goals'}>
            <ChatPanel ctrl={ctrl} />
            <div className="layout">
              <GoalsRail ctrl={ctrl} filtered={filtered} focus={focus} />
              <GoalDetail ctrl={ctrl} focus={focus} />
              <ApprovalsInbox ctrl={ctrl} />
            </div>
          </div>
          <div hidden={ctrl.activeTab !== 'notes'}>
            <SearchPanel key={`notes-${ctrl.resetEpoch}`} ctrl={ctrl} />
          </div>
          <div hidden={ctrl.activeTab !== 'activity'}>
            <ActivityFeed key={`activity-${ctrl.resetEpoch}`} ctrl={ctrl} />
          </div>
          <div hidden={ctrl.activeTab !== 'settings'}>
            <SettingsPanel key={`settings-${ctrl.resetEpoch}`} ctrl={ctrl} />
          </div>
        </section>
      </main>
      <NewGoalDialog key={ctrl.resetEpoch} ctrl={ctrl} />
      <ConfirmDialog ctrl={ctrl} />
    </>
  );
}
