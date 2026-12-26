import type { FormEvent } from 'react';
import type { ConsoleController } from '../state/useConsoleState';
import type { Credentials } from '../lib/types';

export function SignInView({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!ctrl.trustedOrigin || ctrl.busyRef.current || ctrl.accountRef.current) return;
    const form = event.currentTarget;
    const email = (form.elements.namedItem('email') as HTMLInputElement).value.trim();
    const password = (form.elements.namedItem('password') as HTMLInputElement).value;
    const invite = (form.elements.namedItem('invitation') as HTMLInputElement).value.trim();
    const credentials: Credentials = { email, password };
    if (invite) credentials.invitation_id = invite;
    form.reset();
    void ctrl.action(async () => {
      await ctrl.authenticate(credentials);
      await ctrl.refresh();
      ctrl.refs.headingRef.current?.focus();
    });
  };

  return (
    <section id="welcome" aria-labelledby="welcome-title" hidden={ctrl.signedIn}>
      <div className="art" aria-hidden="true">
        <svg viewBox="0 0 480 465" width="480" height="465">
          <g fill="none" stroke="#84c2ae" strokeWidth="1.2">
            <circle cx="232" cy="228" r="184" />
            <circle cx="232" cy="228" r="143" />
            <circle cx="232" cy="228" r="102" />
            <circle cx="232" cy="228" r="61" />
          </g>
          <path
            d="M-10 357H70Q112 357 112 315V270Q112 228 154 228H298Q343 228 343 183V122Q343 78 388 78H495"
            stroke="#cefa98"
            strokeWidth="8"
            fill="none"
          />
          <g stroke="#f3fae8" strokeWidth="5" fill="#0c6257">
            <circle cx="112" cy="285" r="14" />
            <circle cx="343" cy="141" r="14" />
          </g>
          <circle cx="232" cy="228" r="48" fill="#cefa98" />
          <path d="M210 228l15 15 29-31" stroke="#11473f" strokeWidth="8" fill="none" />
        </svg>
      </div>
      <form id="signin" autoComplete="off" onSubmit={onSubmit}>
        <h1 id="welcome-title">Your goal workspace</h1>
        <p>
          Plan time for your tasks, check progress against deadlines and review proposed changes.
        </p>
        <label htmlFor="email">Email address</label>
        <input
          ref={ctrl.refs.emailRef}
          id="email"
          name="email"
          type="email"
          required
          maxLength={254}
          autoComplete="username"
          spellCheck={false}
          disabled={disabled}
        />
        <label htmlFor="password">Password</label>
        <input
          id="password"
          name="password"
          type="password"
          required
          maxLength={4096}
          autoComplete="current-password"
          disabled={disabled}
        />
        <label htmlFor="invitation">Invitation ID (optional)</label>
        <input
          id="invitation"
          name="invitation"
          type="text"
          maxLength={36}
          autoComplete="off"
          spellCheck={false}
          aria-describedby="help"
          disabled={disabled}
        />
        <small id="help">Use the ID from your invitation once to join your workspace.</small>
        <button type="submit" className="primary" id="open" disabled={disabled}>
          Sign in
        </button>
      </form>
    </section>
  );
}
