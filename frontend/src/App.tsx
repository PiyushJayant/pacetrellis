import { ApprovalsInbox } from './components/ApprovalsInbox';
import { ChatPanel } from './components/ChatPanel';
import { ConfirmDialog } from './components/ConfirmDialog';
import { GoalDetail } from './components/GoalDetail';
import { GoalsRail } from './components/GoalsRail';
import { Header } from './components/Header';
import { NewGoalDialog } from './components/NewGoalDialog';
import { SignInView } from './components/SignInView';
import { useConsoleState } from './state/useConsoleState';

export function App() {
  const ctrl = useConsoleState();
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const filtered = ctrl.goals.filter((g) => ctrl.filter === 'all' || ctrl.filter === g.state);
  const focus = filtered.find((g) => g.goal_id === ctrl.selected) || filtered[0];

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
              Goals
            </h1>
            <button
              id="new"
              type="button"
              className="primary"
              disabled={disabled}
              onClick={openNewGoal}
            >
              + New goal
            </button>
          </div>
          <ChatPanel ctrl={ctrl} />
          <div className="layout">
            <GoalsRail ctrl={ctrl} filtered={filtered} focus={focus} />
            <GoalDetail ctrl={ctrl} focus={focus} />
            <ApprovalsInbox ctrl={ctrl} />
          </div>
        </section>
      </main>
      <NewGoalDialog key={ctrl.resetEpoch} ctrl={ctrl} />
      <ConfirmDialog ctrl={ctrl} />
    </>
  );
}
