import type { FormEvent } from 'react';
import type { ConsoleController } from '../state/useConsoleState';

export function ConfirmDialog({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const run = ctrl.decisionRef.current;
    if (ctrl.accountRef.current && run && ctrl.refs.decisionDialogRef.current?.open) {
      void ctrl.action(run);
    }
  };

  return (
    <dialog
      ref={ctrl.refs.decisionDialogRef}
      id="decision"
      aria-labelledby="question"
      aria-describedby="description"
      onCancel={(event) => {
        if (ctrl.busyRef.current) event.preventDefault();
      }}
    >
      <form id="confirm" onSubmit={onSubmit}>
        <h2 id="question">{ctrl.confirmState.title}</h2>
        <p id="description">{ctrl.confirmState.description}</p>
        <p role="alert">{ctrl.confirmState.alert}</p>
        <div className="row">
          <button
            type="button"
            data-dismiss=""
            autoFocus
            disabled={disabled}
            onClick={() => ctrl.refs.decisionDialogRef.current?.close()}
          >
            Go back
          </button>
          <button
            id="agree"
            type="submit"
            className={
              /^(Delete|Revoke|Forget|Request erasure|Cancel goal|Remove watch)/i.test(
                ctrl.confirmState.label,
              )
                ? 'danger-solid'
                : 'primary'
            }
            disabled={disabled}
          >
            {ctrl.confirmState.label}
          </button>
        </div>
      </form>
    </dialog>
  );
}
