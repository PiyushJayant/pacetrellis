"""Offline console interactions using disposable Chromium. CI requires these tests.

Point TEST_CHROMIUM at a Chromium headless shell to run these tests. The loopback
server exposes only the static console and test code. All API data is synthetic.
"""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.getenv("TEST_CHROMIUM"), reason="requires Chromium")
ASSETS = Path(__file__).parents[1] / "pacetrellis" / "console"


_HARNESS = """
const el = id => document.getElementById(id);
const check = (value, message) => { if (!value) throw new Error(message); };
const waitForAction = async (id, doc = document) => {
  const main = doc.getElementById('main');
  if (!main.hasAttribute('aria-busy')) return;
  await new Promise((resolve, reject) => {
    const observer = new MutationObserver(() => {
      if (!main.hasAttribute('aria-busy')) {
        clearTimeout(timeout);
        observer.disconnect();
        resolve();
      }
    });
    const timeout = setTimeout(() => {
      observer.disconnect();
      reject(new Error('action still running after ' + id));
    }, 1500);
    observer.observe(main, {attributes: true, attributeFilter: ['aria-busy']});
  });
};
const click = async id => {
  if ((id === 'refresh' || id === 'tab-settings' || id === 'exit') && el('profile-menu').hidden) {
    el('profile-toggle').click();
  }
  el(id).click();
  await waitForAction(id);
};
const login = {
  id_token: 'demo', refresh_token: 'rotate', expires_in: 3600,
  subject_id: crypto.randomUUID(), tenant_id: crypto.randomUUID(), role: 'member'
};
const booking = {
  booking_id: crypto.randomUUID(), state: 'pending', event_id: null,
  title: 'Study calendar', description: '', start: '2030-03-04T11:30:00Z',
  timezone: 'Asia/Kolkata', duration_minutes: 45, study: null,
  expires_at: '2030-03-04T10:05:00Z'
};
const routes = {
  '/auth/sign-in': login,
  '/api/console/overview': {updated_at: '2030-01-01T12:00:00Z', goals: []},
  '/api/approvals': {approvals: []},
  '/api/bookings': {bookings: []}
};
let bearer = 'demo';
window.fetch = async (url, options) => {
  if (url.startsWith('/auth/')) {
    check(!options.headers.Authorization, 'unexpected token');
    check(options.method === 'POST' && options.headers['Content-Type'] === 'application/json',
      'unexpected provider request');
  } else check(options.headers.Authorization === 'Bearer ' + bearer, 'missing token');
  check(options.cache === 'no-store' && options.credentials === 'omit'
    && options.mode === 'same-origin' && options.redirect === 'error', 'unsafe request');
  check(Object.hasOwn(routes, url), 'unexpected route ' + url);
  const value = routes[url];
  const result = typeof value === 'function' ? await value(options) : value;
  return result instanceof Response ? result : Response.json(result);
};
const signIn = async () => {
  el('email').value = 'member@example.test';
  el('password').value = 'synthetic';
  await click('open');
  check(!el('workspace').hidden, 'workspace did not open');
  check(!el('password').value && !el('invitation').value, 'credentials retained');
};
"""


def run_console(tmp_path, scenario, *, two_tabs=False):
    # This scenario opens a tab without a user gesture. Keep both renderers
    # active while the opener drives the two windows under virtual time.
    extra_args = [
        "--disable-popup-blocking", "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
    ] if two_tabs else []
    page = (ASSETS / "index.html").read_text(encoding="utf-8").replace(
        "</head>", '<script defer src="/test.js"></script></head>'
    )
    script = _HARNESS + "\n(async () => {\n" + scenario + """
    document.body.textContent = 'scenario passed';
  })().catch(error => { document.body.textContent = 'failed: ' + error.message; });
"""
    assets = {
        "/console": ("text/html", page.encode()),
        "/other-tab": ("text/html", page.replace("/test.js", "/connected.js").encode()),
        "/connected.js": ("text/javascript", b"opener.postMessage('ready', location.origin);"),
        "/console/console.js": ("text/javascript", (ASSETS / "console.js").read_bytes()),
        "/console/console.css": ("text/css", (ASSETS / "console.css").read_bytes()),
        "/console/favicon.svg": (
            "image/svg+xml",
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
            b'<rect width="40" height="40" rx="11" fill="#0c6257"/></svg>',
        ),
        "/test.js": ("text/javascript", script.encode()),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in assets:
                self.send_error(404)
                return
            media, content = assets[self.path]
            self.send_response(200)
            self.send_header("Content-Type", media + "; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'self'; connect-src 'none'")
            self.send_header(
                "Permissions-Policy", "camera=(), microphone=(self), geolocation=()",
            )
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            result = subprocess.run(
                [
                    os.environ["TEST_CHROMIUM"], "--headless", "--disable-background-networking",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                    "--disable-component-update", "--disable-quic", "--no-pings",
                    "--no-first-run", "--disable-sync", "--dump-dom", "--virtual-time-budget=3000",
                    *extra_args,
                    f"--user-data-dir={tmp_path / 'profile'}",
                    f"http://127.0.0.1:{server.server_port}/console",
                ],
                timeout=30, capture_output=True, text=True, encoding="utf-8", errors="replace",
                check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        finally:
            server.shutdown()
            worker.join()
    assert "<body>scenario passed</body>" in result.stdout, result.stdout[-500:]


def test_task_picker_order_limits_and_data_cleanup(tmp_path):
    run_console(tmp_path, """
    const choices = Array.from({length: 21}, (_, i) => ({
      task_id: 21 - i, title: '<img src="unexpected">', status: 'pending'
    }));
    routes['/api/console/tasks'] = {tasks: choices.slice(0, 20), next_before_id: 2};
    routes['/api/console/tasks?before_id=2'] = {tasks: choices.slice(-1), next_before_id: null};
    let submitted;
    routes['/api/task-goals'] = options => {
      check(options.headers['Idempotency-Key'], 'missing operation key');
      submitted = JSON.parse(options.body);
      return Response.json({...submitted, goal_id: crypto.randomUUID(), version: 1,
        state: 'active'}, {status: 201});
    };
    await signIn();
    await click('new');
    await click('browse-tasks');
    const boxes = () => el('task-list').querySelectorAll('input');
    check(boxes().length === 20 && !el('task-list').querySelector('img'), 'unsafe task list');
    boxes()[1].click();
    await click('older-tasks');
    boxes()[0].click();
    await click('browse-tasks');
    check(boxes()[1].checked && el('ids').value === '20, 1', 'selection lost between pages');
    const edit = value => {
      el('ids').value = value;
      el('ids').dispatchEvent(new Event('input'));
    };
    edit(Array.from({length: 32}, (_, i) => i + 30).join(','));
    boxes()[0].click();
    check(!boxes()[0].checked && el('ids').value.split(',').length === 32, 'selection limit');
    edit('1, 20');
    boxes()[0].click();
    boxes()[1].click();
    check(el('ids').value === '1, 21', 'manual order or deselection lost');
    el('outcome').value = 'Learn SQL';
    el('deadline').value = '2030-02-12T12:30';
    el('new-goal').requestSubmit();
    await waitForAction('new-goal');
    check(submitted.task_ids.join(',') === '1,21', 'wrong submitted plan order');
    check(!el('create').open && el('notice').textContent === 'Goal created.',
      'valid creation receipt rejected');
    await click('exit');
    check(!el('task-list').childElementCount && !el('ids').value, 'tasks retained at sign-out');
    """)


def test_goal_create_keeps_form_and_key_until_matching_created_receipt(tmp_path):
    run_console(tmp_path, """
    await signIn();
    const local = '2030-02-12T12:30';
    const receipt = {
      goal_id: crypto.randomUUID(), version: 1, state: 'active', outcome: 'Learn SQL',
      source_request: 'Learn SQL', task_ids: [8, 4], max_checks: 7,
      deadline: new Date(local).toISOString().replace('Z', '+00:00')
    };
    const enter = async () => {
      await click('new');
      el('outcome').value = receipt.outcome;
      el('ids').value = '8, 4';
      el('checks').value = '7';
      el('deadline').value = local;
    };
    const attempts = [];
    const submit = async response => {
      routes['/api/task-goals'] = options => {
        attempts.push(options.headers['Idempotency-Key']);
        return response;
      };
      el('new-goal').requestSubmit();
      await waitForAction('new-goal');
    };
    await enter();
    const created = result => Response.json(result, {status: 201});
    const invalid = [
      receipt, Response.json(receipt, {status: 202}), new Response('bad', {status: 201}),
      ...[null, {}, {goal_id: receipt.goal_id, version: 1}, {...receipt, goal_id: 'bad'},
        {...receipt, version: true}, {...receipt, version: 2}, {...receipt, state: 'paused'},
        {...receipt, error: 'conflict'}, {...receipt, outcome: 'wrong'},
        {...receipt, source_request: 'wrong'}, {...receipt, task_ids: [4, 8]},
        {...receipt, task_ids: [8]}, {...receipt, max_checks: 8},
        {...receipt, deadline: '2030-03-12T12:30:00Z'}].map(created)
    ];
    for (const response of invalid) {
      await submit(response);
      check(el('create').open && el('create').querySelector('[role=alert]').textContent &&
        el('outcome').value === receipt.outcome && el('ids').value === '8, 4' &&
        el('checks').value === '7' && el('deadline').value === local,
        'unverified receipt discarded the draft');
    }
    await submit(created(receipt));
    check(attempts.length === invalid.length + 1 && attempts[0] && new Set(attempts).size === 1,
      'goal creation lost its retry key');
    check(!el('create').open && !el('ids').value && el('notice').textContent === 'Goal created.',
      'verified receipt failed to clear draft');
    await enter();
    await submit(created({...receipt, goal_id: crypto.randomUUID()}));
    check(attempts.at(-1) && attempts.at(-1) !== attempts[0], 'reused a completed key');
    """)


def test_goal_commands_require_exact_target_next_version_and_transition(tmp_path):
    run_console(tmp_path, """
    for (const [label, action, state] of [
      ['Pause goal', 'pause', 'paused'], ['Resume goal', 'resume', 'active'],
      ['Cancel goal', 'cancel', 'cancelled'], ['Verify completion', 'complete', 'completed']
    ]) {
      const goal = {
        goal_id: crypto.randomUUID(), version: 4, outcome: 'Study',
        state: action === 'resume' ? 'paused' : 'active', deadline: '2030-08-01T00:00:00+05:30',
        done_count: 0, total: 1, checks_left: 5
      };
      const receipt = {...goal, version: 5, state, deadline: '2030-07-31T18:30:00Z'};
      const invalid = [
        null, {}, new Response('bad'), Response.json(receipt, {status: 201}),
        {...receipt, goal_id: crypto.randomUUID()}, {...receipt, version: 4},
        {...receipt, version: 6}, {...receipt, state: goal.state}, {...receipt, error: 'invalid'},
        {...receipt, outcome: 'other'}, {...receipt, deadline: undefined}
      ];
      const attempts = [];
      let response;
      routes['/api/console/overview'].goals = [goal];
      routes['/api/task-goals/' + goal.goal_id + '/commands'] = options => {
        check(options.body === JSON.stringify({action, version: 4}), 'wrong command');
        attempts.push(options.headers['Idempotency-Key']);
        return response;
      };
      await signIn();
      [...el('detail').querySelectorAll('button')]
        .find(b => (b.getAttribute('aria-label') || b.textContent) === label).click();
      for (response of invalid) {
        await click('agree');
        check(el('decision').open && el('decision').querySelector('[role=alert]').textContent &&
          el('description').textContent === goal.outcome, 'unverified transition accepted');
      }
      response = receipt;
      routes['/api/console/overview'].goals = [receipt];
      await click('agree');
      check(attempts.length === invalid.length + 1 && attempts[0] && new Set(attempts).size === 1,
        'lost the goal command key on retry');
      check(!el('decision').open && el('notice').textContent === 'Goal updated.' &&
        el('detail').querySelector('.state').textContent === state, 'transition not confirmed');
      await click('exit');
    }
    """)


def test_goal_deadline_rejects_both_occurrences_and_skipped_hour_before_submit(tmp_path):
    run_console(tmp_path, """
    await signIn();
    await click('new');
    el('outcome').value = 'Study';
    el('ids').value = '7';
    // Simulate either browser choice for the same wall time, independent of the host zone.
    // Use Chromium's New York rules for the chosen instant and all neighbouring probes.
    const zone = new Intl.DateTimeFormat('en-US', {
      timeZone: 'America/New_York', timeZoneName: 'longOffset'
    });
    let instant;
    window.Date = class extends Date {
      constructor(...args) {
        if (args[0] === el('deadline').value) args[0] = instant;
        super(...args);
      }
      getTimezoneOffset() {
        const label = zone.formatToParts(this).find(p => p.type === 'timeZoneName').value;
        return {'GMT-04:00': 240, 'GMT-05:00': 300}[label];
      }
    };
    const submitted = [];
    routes['/api/task-goals'] = options => {
      const body = JSON.parse(options.body);
      submitted.push(body.deadline);
      return Response.json({...body, goal_id: crypto.randomUUID(), state: 'active',
        version: 1}, {status: 201});
    };
    const submit = async (local, utc) => {
      instant = utc;
      el('deadline').value = local;
      el('new-goal').requestSubmit();
      await waitForAction('new-goal');
    };
    for (const [local, utc, warning] of [
      ['2030-11-03T01:30', '2030-11-03T05:30:00Z', 'occurs twice'],
      ['2030-11-03T01:30', '2030-11-03T06:30:00Z', 'occurs twice'],
      ['2030-03-10T02:30', '2030-03-10T07:30:00Z', 'exists']
    ]) {
      await submit(local, utc);
      check(!submitted.length && el('create').open && document.activeElement === el('deadline') &&
        el('create').querySelector('[role=alert]').textContent.includes(warning),
        'accepted a repeated or skipped time');
    }
    await submit('2030-11-03T02:30', '2030-11-03T07:30:00Z');
    check(!el('create').open && submitted.join() === '2030-11-03T07:30:00.000Z',
      'unique deadline after clock change not accepted');
    """)


def test_booking_requires_confirmation_for_exact_displayed_slot(tmp_path):
    run_console(tmp_path, """
    const proposal = {
      title: 'Joins <img src="unexpected">', description: 'Write examples',
      start: '2030-03-04T11:30:00Z', timezone: 'Asia/Kolkata', duration_minutes: 45,
      study: {goal_id: crypto.randomUUID(), version: 3, task_id: 17},
      expires_at: '2030-03-04T10:05:00Z', state: 'pending', event_id: null
    };
    const submitted = [];
    for (const [label, action, confirmation] of [
      ['Book event', 'approve', 'BOOK_EVENT'], ['Decline', 'decline', 'DECLINE']
    ]) {
      const booking_id = crypto.randomUUID();
      routes['/api/bookings'] = {bookings: [{...proposal, booking_id}]};
      routes['/api/bookings/' + booking_id + '/' + action] = options => {
        check(options.method === 'POST', 'expected a decision command');
        check(options.body === JSON.stringify({confirmation}), 'unexpected decision payload');
        submitted.push(options.headers['Idempotency-Key']);
        routes['/api/bookings'] = {bookings: []};
        return {...proposal, booking_id, state: action + 'd',
          event_id: action === 'approve' ? 9 : null};
      };
      await signIn();
      const inbox = el('inbox');
      check(!inbox.querySelector('img'), 'title interpreted as markup');
      const initial = submitted.length;
      const choose = () => [...inbox.querySelectorAll('button')]
        .find(button => button.textContent === label).click();
      choose();
      check(el('decision').open, 'missing decision dialog');
      const summary = el('description').textContent;
      for (const detail of ['#17', '45 minutes', proposal.timezone, proposal.title,
        proposal.description, new Date(proposal.start).toISOString()]) {
        check(summary.includes(detail), 'incomplete decision details');
      }
      el('decision').close();
      check(submitted.length === initial, 'cancelled decision sent');
      choose();
      await click('agree');
      check(submitted.length === initial + 1 && submitted.at(-1), 'missing keyed decision');
      check(!el('decision').open && !inbox.querySelector('button'), 'stale proposal');
      await click('exit');
    }
    check(new Set(submitted).size === 2, 'two different operations shared a key');
    """)


def test_booking_lost_and_invalid_receipts_reuse_key_until_verified(tmp_path):
    run_console(tmp_path, """
    const receipt = {...booking, state: 'approved', event_id: 11};
    const invalid = [
      () => { throw new TypeError('response lost'); }, {}, null,
      new Response('bad'), Response.json(receipt, {status: 202}),
      {...receipt, booking_id: crypto.randomUUID()}, {...receipt, state: 'declined'},
      {...receipt, event_id: 0}, {...receipt, event_id: true}, {...receipt, event_id: 2 ** 53},
      {...receipt, event_id: null}, {...receipt, title: 'changed title'},
      {...receipt, start: '2030-03-04T12:30:00Z'}, {...receipt, timezone: 'UTC'},
      {...receipt, duration_minutes: 46}, {...receipt, study: {task_id: 7}}
    ];
    const attempts = [];
    let response;
    routes['/api/bookings'] = {bookings: [booking]};
    routes['/api/bookings/' + booking.booking_id + '/approve'] = options => {
      attempts.push(options.headers['Idempotency-Key']);
      return typeof response === 'function' ? response() : response;
    };
    await signIn();
    const dialog = el('decision');
    const open = el('inbox').querySelector('button');
    open.focus();
    open.click();
    const back = dialog.querySelector('[data-dismiss]');
    check(document.activeElement === back &&
      dialog.getAttribute('aria-describedby') === 'description',
      'missing keyboard-safe decision details');
    back.click();
    el('confirm').requestSubmit();
    check(document.activeElement === open && !dialog.open && !attempts.length,
      'closed decision submitted or lost focus');
    open.click();
    for (response of invalid) {
      await click('agree');
      check(dialog.open && dialog.querySelector('[role=alert]').textContent &&
        !el('notice').textContent.includes('booked'), 'accepted an unverifiable result');
    }
    response = receipt;
    routes['/api/console/overview'] = new Response(null, {status: 503});
    await click('agree');
    check(attempts.length === invalid.length + 1 && attempts[0] && new Set(attempts).size === 1,
      'lost the operation key on retry');
    check(!dialog.open && !el('inbox').querySelector('button') &&
      el('notice').textContent.includes('Refresh'), 'stale consent after refresh failure');
    """)


def test_two_tabs_cannot_approve_one_booking_twice(tmp_path):
    run_console(tmp_path, """
    const ready = new Promise(resolve => window.addEventListener('message', e => {
      if (e.origin === location.origin && e.data === 'ready') resolve(e.source);
    }));
    check(window.open('/other-tab', '_blank'), 'cannot open second tab');
    const other = await ready;
    window.focus();
    const doc = other.document;
    other.fetch = window.fetch;
    routes['/api/bookings'] = {bookings: [booking]};
    const attempts = [];
    routes['/api/bookings/' + booking.booking_id + '/approve'] = options => {
      attempts.push(options.headers['Idempotency-Key']);
      if (attempts.length > 1) return new Response(null, {status: 409});
      routes['/api/bookings'] = {bookings: []};
      return {...booking, state: 'approved', event_id: 44};
    };
    await signIn();
    doc.getElementById('email').value = 'member@example.test';
    doc.getElementById('password').value = 'synthetic';
    doc.getElementById('open').click();
    await waitForAction('second sign-in', doc);
    doc.querySelector('#inbox button').click();
    el('inbox').querySelector('button').click();
    await click('agree');
    check(el('notice').textContent.includes('booked'), 'first decision failed');
    doc.getElementById('agree').click();
    await waitForAction('stale approval', doc);
    check(attempts.length === 2 && new Set(attempts).size === 2, 'tabs shared a key');
    check(!doc.getElementById('decision').open && !doc.querySelector('#inbox button') &&
      doc.getElementById('notice').textContent.includes('Refresh'), 'stale decision still active');
    other.close();
    """, two_tabs=True)


def test_viewer_and_invalid_credentials_have_distinct_recovery_messages(tmp_path):
    run_console(tmp_path, """
    for (const valid of [false, true]) {
      routes['/auth/sign-in'] = {...login, role: 'viewer', id_token: valid ? 'demo' : ''};
      el('email').value = 'viewer@example.test';
      el('password').value = 'synthetic';
      await click('open');
      check(el('workspace').hidden && !el('password').value, 'viewer opened console');
      check(el('notice').textContent.includes('member, admin or owner') === valid,
        'inappropriate role explanation');
    }
    """)


def test_approval_labels_describe_each_action_without_changing_wire_values(tmp_path):
    run_console(tmp_path, """
    const actions = [
      ['delete_task', null, 'Delete task'], ['delete_tasks', null, 'Delete tasks'],
      ['delete_note', null, 'Delete note'], ['delete_notes', null, 'Delete notes'],
      ['delete_event', null, 'Delete event'], ['delete_events', null, 'Delete events'],
      ['update_task_status', 'done', 'Set task status to Completed'],
      ['update_tasks_status', 'pending', 'Set status for selected tasks to Pending']
    ];
    routes['/api/approvals'].approvals = actions.map(([operation, status]) => ({
      approval_id: crypto.randomUUID(), operation, status, ids: [7], state: 'pending',
      expires_at: booking.expires_at
    }));
    await signIn();
    const rows = [...el('inbox').querySelectorAll('strong')].map(node => node.textContent);
    check(rows.length === actions.length
      && actions.every(([, , label]) => rows.includes(label)), 'wrong approval label');
    const delGroup = el('inbox').querySelector('[aria-label="Destructive deletions"]');
    const updGroup = el('inbox').querySelector('[aria-label="Task updates"]');
    const delLabels = [...delGroup.querySelectorAll('strong')].map(node => node.textContent);
    const updLabels = [...updGroup.querySelectorAll('strong')].map(node => node.textContent);
    check(
      JSON.stringify(delLabels) === JSON.stringify(actions.slice(0, 6).map(([, , l]) => l))
      && JSON.stringify(updLabels) === JSON.stringify(actions.slice(6).map(([, , l]) => l)),
      'wrong approval groups or order',
    );
    """)


def test_approval_decision_matches_displayed_targets_and_status(tmp_path):
    run_console(tmp_path, """
    const approval = {
      approval_id: crypto.randomUUID(), operation: 'update_tasks_status',
      status: 'in_progress', ids: [7, 8], state: 'pending', expires_at: booking.expires_at
    };
    const result = {...approval, state: 'approved'};
    const attempts = [];
    let receipt;
    routes['/api/approvals'] = {approvals: [approval]};
    routes['/api/approvals/' + approval.approval_id + '/approve'] = options => {
      attempts.push(options.headers['Idempotency-Key']);
      return receipt;
    };
    await signIn();
    el('inbox').querySelector('button').click();
    check(el('description').textContent.includes('7, 8') &&
      el('description').textContent.includes('In progress'), 'omitted the target or status');
    for (receipt of [
      {}, {...result, state: 'pending'}, {...result, approval_id: crypto.randomUUID()},
      {...result, ids: [8, 7]}, {...result, status: 'done'}, {...result, ids: [7]},
      {...result, operation: 'delete_tasks', status: null}
    ]) {
      await click('agree');
      check(el('decision').open, 'accepted an unrelated approval receipt');
    }
    routes['/api/approvals'] = {approvals: []};
    receipt = result;
    await click('agree');
    check(attempts.length === 8 && attempts[0] && new Set(attempts).size === 1,
      'approval did not retain its retry key');
    check(!el('decision').open && el('notice').textContent === 'Decision recorded.' &&
      document.activeElement === el('inbox'), 'missing outcome or keyboard focus');
    """)


def test_malformed_inbox_and_old_legacy_versions_cannot_authorize_changes(tmp_path):
    run_console(tmp_path, """
    routes['/api/bookings'] = {bookings: [booking]};
    await signIn();
    for (const invalid of [
      [booking, booking], [{...booking, state: 'approved'}], [{...booking, event_id: 1}],
      [{...booking, booking_id: '../bad'}], [{...booking, start: 'undated'}],
      [{...booking, timezone: 'Unknown/City'}], null
    ]) {
      routes['/api/bookings'] = {bookings: invalid};
      await click('refresh');
      check(!el('inbox').querySelector('button') && el('notice').classList.contains('error'),
        'accepted malformed inbox');
    }
    routes['/api/bookings'] = {bookings: [booking]};
    await click('refresh');
    const event = {event_id: 7, version: 1, title: 'Review', duration_minutes: 30,
      wall_time: '2030-03-04T11:30:00'};
    routes['/api/bookings/legacy'] = {events: [event], next_before_id: null};
    const versions = [];
    routes['/api/bookings/legacy/7/resolve'] = options => {
      versions.push(JSON.parse(options.body).version);
      event.version++;
      return versions.length === 1 ? new Response(null, {status: 409}) :
        {event_id: 7, resolved: true};
    };
    routes['/api/memories'] = {memories: []};
    await click('tab-settings');
    await click('subtab-calendar');
    for (const version of [1, 2]) {
      await click('legacy-toggle');
      const form = el('legacy').querySelector('form');
      form.elements.timezone.value = 'UTC';
      form.elements.offset.value = '+00:00';
      form.requestSubmit();
      check(el('description').textContent.includes('revision ' + version), 'revision not shown');
      await click('agree');
      check(el('legacy').hidden && !el('decision').open && !el('inbox').querySelector('button'),
        'kept stale event controls');
      if (version === 1) check(el('notice').textContent.includes('Refresh'), 'missed conflict');
    }
    check(versions.join() === '1,2' && el('notice').textContent.includes('saved'),
      'did not recheck the current version');
    """)


def test_study_proposal_must_match_preview_and_remain_pending(tmp_path):
    run_console(tmp_path, """
    const goal_id = crypto.randomUUID();
    const goal = {
      goal_id, version: 4, outcome: 'Study', state: 'active', deadline: '2030-08-01T00:00:00+05:30',
      done_count: 0, total: 1, checks_left: 5
    };
    const slot = {task_id: 5, title: booking.title, start: '2030-03-04T17:00:00+05:30',
      end: '2030-03-04T17:45:00+05:30'};
    const plan = {goal_id, version: 4, timezone: booking.timezone, minutes_per_task: 45,
      daily_limit: 3, work_hours: '09:00-18:00', horizon_end: '2030-04-01T00:00:00+05:30',
      blockers: [], unscheduled_ids: [],
      missing_ids: [], slots: [slot]};
    const proposal = {...booking, study: {goal_id, version: 4, task_id: 5}};
    routes['/api/console/overview'].goals = [goal];
    routes['/api/learning/plan'] = {...plan, version: 3};
    await signIn();
    const preview = async () => {
      el('detail').querySelector('form').requestSubmit();
      await waitForAction('preview');
    };
    await preview();
    check(!el('detail').querySelector('li button'), 'stale schedule allowed');
    for (const code of ['unresolved_calendar', 'conflict']) {
      const payload = {detail: {code, message: 'private'}};
      routes['/api/learning/plan'] = Response.json(payload, {status: 409});
      await preview();
      const notice = el('notice').textContent;
      const expected = code === 'unresolved_calendar' ?
        'Open Settings → Calendar time zones to review missing time zones' : 'changed or expired';
      check(notice.includes(expected) && !notice.includes('private'), 'wrong calendar recovery');
    }
    const horizon_end = plan.horizon_end;
    routes['/api/learning/plan'] = {...plan,
      slots: [], blockers: ['insufficient_capacity'], unscheduled_ids: [5]};
    await preview();
    const horizon = new Date(horizon_end).toLocaleString(undefined, {
      dateStyle: 'medium', timeStyle: 'short', timeZone: plan.timezone
    });
    check(el('detail').querySelector('.warning').textContent.includes(horizon),
      'missing time window');
    check(el('filter').selectedOptions[0].textContent === 'All statuses' &&
      el('filter-help').textContent.includes('100 goals'), 'filter window misstated');
    routes['/api/learning/plan'] = plan;
    await preview();
    const propose = async () => {
      el('detail').querySelector('li button').click();
      await waitForAction('study offer');
    };
    for (const invalid of [
      {}, {...proposal, study: {...proposal.study, version: 5}},
      {...proposal, study: {...proposal.study, task_id: 7}},
      {...proposal, state: 'approved', event_id: 8},
      {...proposal, start: '2030-03-04T11:30:00.000001Z'}
    ]) {
      routes['/api/bookings/study'] = invalid;
      await propose();
      check(el('notice').classList.contains('error') && !el('inbox').querySelector('button'),
        'accepted an unrelated proposal');
    }
    routes['/api/bookings/study'] = new Response(null, {status: 409});
    await propose();
    check(!el('detail').querySelector('li button'), 'kept stale schedule');
    await preview();
    routes['/api/bookings/study'] = options => {
      const request = JSON.parse(options.body);
      check(request.start === slot.start && request.task_id === 5, 'wrong study slot');
      routes['/api/bookings'] = {bookings: [{...booking, booking_id: crypto.randomUUID()},
        proposal]};
      return proposal;
    };
    await propose();
    check(!el('decision').open && document.activeElement ===
      el('booking-' + booking.booking_id).querySelector('button'), 'wrong pending booking');
    """)


def test_signin_rotation_rejection_and_cleanup(tmp_path):
    run_console(tmp_path, """
    let now = Date.now();
    Date.now = () => now;
    const invite = crypto.randomUUID();
    el('invitation').value = invite;
    routes['/auth/sign-in'] = options => {
      const body = JSON.parse(options.body);
      check(body.email === 'member@example.test' && body.password === 'synthetic'
        && body.invitation_id === invite, 'wrong credentials');
      return login;
    };
    await signIn();
    check(document.activeElement === el('heading'), 'lost keyboard focus at sign-in');
    let updates = 0;
    routes['/auth/refresh'] = options => {
      check(JSON.parse(options.body).refresh_token === (updates ? 'next' : 'rotate'),
        'reused a stale refresh token');
      updates++;
      bearer = 'new';
      return {...login, id_token: bearer, refresh_token: 'next',
        subject_id: updates === 1 ? login.subject_id : crypto.randomUUID()};
    };
    now += 3590000;
    await click('refresh');
    check(updates === 1 && el('notice').textContent.includes('refreshed'),
      'did not refresh a near-expiry token');
    el('message').value = 'private draft';
    now += 3590000;
    await click('refresh');
    check(updates === 2 && el('workspace').hidden && !el('message').value,
      'identity changed silently or draft retained');
    check(document.activeElement === el('email'), 'no sign-in focus');
    bearer = 'demo';
    routes['/auth/sign-in'] = login;
    await signIn();
    routes['/api/console/overview'] = new Response(null, {status: 403});
    await click('refresh');
    check(el('workspace').hidden && !el('detail').childElementCount,
      'revoked workspace still visible');
    routes['/auth/sign-in'] = new Response('private reason', {status: 401});
    el('email').value = 'member@example.test';
    el('password').value = 'secret';
    await click('open');
    check(el('workspace').hidden && !el('password').value && el('notice').textContent
      && !el('notice').textContent.includes('private reason'), 'sign-in error leak');
    check(!localStorage.length && !sessionStorage.length && !document.cookie,
      'session persisted');
    """)


def test_expired_signin_and_rejected_refresh_fail_closed(tmp_path):
    run_console(tmp_path, """
    let now = Date.now();
    Date.now = () => now;
    await signIn();
    routes['/auth/refresh'] = new Response(null, {status: 401});
    now += 3590000;
    await click('refresh');
    check(el('workspace').hidden && !el('email').value, 'refresh failure kept data');
    await signIn();
    let accesses = 0;
    routes['/api/console/overview'] = () => { accesses++; return {goals: []}; };
    now += 3601000;
    await click('refresh');
    check(el('workspace').hidden && accesses === 0, 'expired bearer reused');
    """)


def test_unsafe_final_model_text_yields_only_safe_failure(tmp_path, monkeypatch):
    from test_console_api import unsafe_chat_responses

    frames = unsafe_chat_responses(monkeypatch)
    run_console(tmp_path, "const frames = " + json.dumps(frames) + ";\n" + """
    await signIn();
    const sessions = '/apps/pacetrellis/users/' + login.subject_id + '/sessions';
    routes[sessions] = {id: crypto.randomUUID()};
    for (const raw of frames) {
      routes['/run_sse'] = () => new Response(raw, {
        headers: {'Content-Type': 'text/event-stream'}
      });
      el('message').value = 'List tasks';
      await click('send');
      check(!el('reply').textContent && !document.body.textContent.includes('canary')
        && el('notice').textContent ===
          'Reply interrupted. Refresh to verify changes before retrying.',
        'unsafe output or missing safe failure');
    }
    """)


def test_keyboard_stream_final_text_retry_and_signout_mid_turn(tmp_path):
    run_console(tmp_path, r"""
    await signIn();
    const session = crypto.randomUUID();
    const sessions = '/apps/pacetrellis/users/' + login.subject_id + '/sessions';
    let created = 0;
    routes[sessions] = () => { created++; return {id: session}; };
    const reply = 'Available at 17:00 🌏 <img src="unexpected">';
    const frame = event => 'data: ' + JSON.stringify(event) + '\r\n\r\n';
    const text = (...parts) => ({content: {role: 'model', parts}});
    const data = frame({...text({text: 'transient'}), partial: true})
      + frame(text({functionCall: {name: 'secret'}}, {text: 'private tool'}))
      + frame(text({thought: true, text: 'hidden'}, {text: reply}));
    const stream = body => new Response(body, {headers: {'Content-Type': 'text/event-stream'}});
    const keys = [];
    routes['/run_sse'] = options => {
      keys.push(options.headers['Idempotency-Key']);
      const body = JSON.parse(options.body);
      check(body.appName === 'pacetrellis' && body.userId === login.subject_id
        && body.sessionId === session && body.streaming && body.newMessage.role === 'user'
        && body.newMessage.parts[0].text === 'Plan a slot', 'unexpected chat request');
      if (keys.length === 1) return stream(data + frame({error: 'private stack trace'}));
      const bytes = new TextEncoder().encode(data);
      return stream(new ReadableStream({start(controller) {
        for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
        controller.close();
      }}));
    };
    el('message').focus();
    el('message').value = 'Plan a slot';
    el('message').dispatchEvent(new KeyboardEvent('keydown',
      {key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true}));
    await waitForAction('keyboard submit');
    check(keys.length === 1 && !el('reply').textContent
      && !el('notice').textContent.includes('private'), 'unsafe incomplete stream');
    await click('send');
    check(keys.length === 2 && keys[0] && keys[0] === keys[1] && created === 1,
      'retry did not preserve its key and session');
    check(el('reply').textContent === reply && !el('reply').querySelector('img'),
      'lost final text, invalid UTF-8 or unsafe markup');
    check(!el('message').value && document.activeElement === el('message'), 'no reply focus');
    let started, finish;
    const pending = new Promise(resolve => { started = resolve; });
    let signal;
    routes['/run_sse'] = options => {
      signal = options.signal;
      started();
      return new Promise(resolve => { finish = () => resolve(stream(data)); });
    };
    el('message').value = 'private follow-up';
    el('send').click();
    await pending;
    el('profile-toggle').click();
    el('exit').click();
    check(signal.aborted && el('workspace').hidden && !el('message').value
      && !el('reply').textContent, 'could not sign out mid-stream');
    finish();
    await signIn();
    check(!el('reply').textContent && !el('message').value, 'late response restored old text');
    await click('exit');
    check(document.activeElement === el('email'), 'lost sign-out keyboard focus');
    """)


def test_stream_rejects_partial_malformed_and_oversize_responses(tmp_path):
    run_console(tmp_path, r"""
    await signIn();
    routes['/apps/pacetrellis/users/' + login.subject_id + '/sessions'] =
      {id: crypto.randomUUID()};
    const frame = 'data: {"content":{"role":"model","parts":[{"text":"private"}]}}\n\n';
    const stream = body => new Response(body, {headers: {'Content-Type': 'text/event-stream'}});
    const attempts = [];
    el('message').value = 'Review the proposal';
    for (const response of [
      new Response(frame),
      stream(frame.trimEnd()),
      stream(frame + 'data: [broken]\n\n'),
      stream(frame.replace('{"content"', '{"partial":true,"content"')),
      stream(frame + 'data: {"partial":true}\n\n'),
      stream(frame + 'data: {"error_code":"private"}\n\n'),
      stream(frame + 'data: {"error_message":"private"}\n\n'),
      stream(frame.replace('{"content"', '{"finishReason":"MAX_TOKENS","content"')),
      stream(frame.replace('{"text"', '{"function_call":{"name":"secret"},"text"')),
      stream(':' + 'x'.repeat(1024 * 1024) + '\n\n' + frame)
    ]) {
      routes['/run_sse'] = options => {
        attempts.push(options.headers['Idempotency-Key']);
        return response;
      };
      await click('send');
      check(!el('reply').textContent && !el('notice').textContent.includes('private')
        && el('message').value, 'accepted an invalid stream');
    }
    check(attempts.length === 10 && new Set(attempts).size === 1, 'unexpected retry keys');
    window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}));
    check(el('workspace').hidden && !el('message').value, 'page cache retained workspace');
    await signIn();
    el('message').value = 'Review the proposal';
    routes['/run_sse'] = options => {
      attempts.push(options.headers['Idempotency-Key']);
      return stream(frame);
    };
    await click('send');
    check(el('reply').textContent === 'private' && new Set(attempts).size === 2,
      'did not reset retry state on pagehide');
    """)


def test_legacy_time_requires_explicit_zone_offset_and_confirmation(tmp_path):
    run_console(tmp_path, """
    const event = {event_id: 9, version: 3, title: '<img src="unexpected">', duration_minutes: 45,
      wall_time: '2030-03-10T02:30:00'};
    const fold = {...event, event_id: 8, wall_time: '2030-11-03T01:30:00.123456'};
    const calls = [], decisions = [];
    routes['/api/bookings/legacy'] = () => {
      calls.push('first');
      return {events: [event], next_before_id: 9};
    };
    routes['/api/bookings/legacy?before_id=9'] = () => {
      calls.push('older');
      return {events: [fold], next_before_id: null};
    };
    routes['/api/bookings/legacy/8/resolve'] = options => {
      check(options.method === 'POST' && !options.headers['Idempotency-Key'], 'wrong command');
      decisions.push(JSON.parse(options.body));
      return {resolved: true, event_id: decisions.length === 1 ? 9 : 8};
    };
    await signIn();
    await click('refresh');
    check(!calls.length, 'loaded event time-zone entries automatically');
    routes['/api/memories'] = {memories: []};
    await click('tab-settings');
    await click('subtab-calendar');
    check(!calls.length, 'loaded event time-zone entries on tab switch');
    await click('legacy-toggle');
    const list = el('legacy');
    check(calls.join(',') === 'first' && !list.querySelector('img')
      && list.textContent.includes(event.title), 'unsafe or missing legacy title');
    const choose = (zone, offset) => {
      const form = list.querySelector('form');
      form.elements.timezone.value = zone;
      form.elements.offset.value = offset;
      form.requestSubmit();
    };
    const zone = 'America/New_York';
    check(!list.querySelector('[name=timezone]').value
      && !list.querySelector('[name=offset]').value, 'assumed a legacy timezone or offset');
    for (const offset of ['-04:00', '-05:00']) {
      choose(zone, offset);
      check(!el('decision').open && list.querySelector('[role=alert]').textContent,
        'nonexistent local time accepted');
      check(document.activeElement === list.querySelector('[name=offset]'), 'missing gap focus');
    }
    await click('legacy-older');
    check(calls.join(',') === 'first,older' && !el('legacy-older'), 'wrong cursor');
    for (const [name, offset] of [['Unknown/City', '-04:00'], [zone, ''], [zone, '-03:00']]) {
      choose(name, offset);
      check(!el('decision').open, 'accepted unknown zone or wrong offset');
      check(document.activeElement.name === (name === zone ? 'offset' : 'timezone'),
        'wrong time zone error focus');
    }
    for (const [offset, utc] of [['-04:00', '05:30:00'], ['-05:00', '06:30:00']]) {
      choose(zone, offset);
      const summary = el('description').textContent;
      check(el('decision').open && [fold.title, zone, fold.wall_time + offset, utc + '.123456Z']
        .every(detail => summary.includes(detail)), 'missing exact occurrence');
      if (offset === '-04:00') el('decision').close();
    }
    check(!decisions.length, 'resolution sent before approval');
    await click('agree');
    check(el('decision').open && el('decision').querySelector('[role=alert]').textContent,
      'accepted a receipt for another event');
    await click('agree');
    const [body] = decisions;
    check(decisions.length === 2 && JSON.stringify(body) === JSON.stringify(decisions[1])
      && body.timezone === zone
      && body.start === fold.wall_time + '-05:00' && body.confirmation === 'CONFIRM_TIMEZONE'
      && body.version === fold.version && Object.keys(body).length === 4, 'wrong resolution');
    check(!list.textContent.includes(fold.title), 'retained resolved event');
    await click('legacy-toggle');
    check(list.childElementCount && !list.hidden, 'cannot inspect remaining events');
    await click('legacy-toggle');
    for (const invalid of [
      {events: [{...event, event_id: 2 ** 53}], next_before_id: null},
      {events: [{...event, version: 2 ** 53}], next_before_id: null},
      {events: [{...event, version: 0}], next_before_id: null},
      {events: [{...event, version: undefined}], next_before_id: null},
      {events: [event], next_before_id: 2 ** 53}
    ]) {
      routes['/api/bookings/legacy'] = invalid;
      await click('legacy-toggle');
      check(list.hidden && !list.childElementCount, 'unsafe event identifier');
    }
    routes['/api/bookings/legacy'] = {events: [event], next_before_id: null};
    await click('legacy-toggle');
    check(list.childElementCount && !list.hidden, 'cannot reopen event review');
    await click('exit');
    const clearedList = el('legacy');
    check(!clearedList.childElementCount && clearedList.hidden && !el('description').textContent,
      'retained calendar data on sign-out');
    """)


def test_error_focus_and_live_status_announcements(tmp_path):
    run_console(tmp_path, """
    check(el('notice').getAttribute('role') === 'status'
      && el('notice').getAttribute('aria-live') === 'polite', 'missing notice live region');
    check(el('reply').getAttribute('aria-live') === 'polite'
      && el('reply').getAttribute('aria-atomic') === 'true', 'missing reply live region');
    await signIn();
    await click('new');
    check(el('deadline-zone').textContent === Intl.DateTimeFormat().resolvedOptions().timeZone
      && el('deadline').labels[0].contains(el('deadline-zone')), 'missing local time zone');
    el('outcome').value = '   ';
    el('ids').value = '1, 1';
    el('deadline').value = '2030-02-12T12:30';
    el('ids').focus();
    el('new-goal').requestSubmit();
    check(document.activeElement === el('outcome'), 'missing goal error focus');
    el('outcome').value = 'Focus check';
    el('new-goal').requestSubmit();
    check(el('create').open && el('create').querySelector('[role=alert]').textContent,
      'missing duplicate-ID error alert inside create dialog');
    check(el('ids').value === '1, 1', 'lost user input on validation error');
    check(document.activeElement === el('ids'), 'missing task ID error focus');
    el('create').querySelector('[data-dismiss]').click();
    routes['/api/console/overview'] = new Response('internal detail', {status: 503});
    if (el('profile-menu').hidden) el('profile-toggle').click();
    el('refresh').focus();
    await click('refresh');
    check(el('notice').classList.contains('error')
      && el('notice').getAttribute('role') === 'alert'
      && el('notice').getAttribute('aria-live') === 'assertive'
      && el('notice').textContent.includes('unavailable')
      && !el('notice').textContent.includes('internal detail'), 'unsanitized 503 notice');
    check(document.activeElement === el('refresh'), 'lost keyboard focus after refresh error');
    routes['/api/console/overview'] = {updated_at: '2030-01-01T12:00:00Z', goals: []};
    await click('refresh');
    check(el('notice').getAttribute('role') === 'status'
      && el('notice').getAttribute('aria-live') === 'polite', 'status stayed assertive');
    """)


def test_profile_dropdown_keyboard_outside_click_and_aria(tmp_path):
    run_console(tmp_path, """
    await signIn();
    const toggle = el('profile-toggle');
    const menu = el('profile-menu');
    check(toggle.getAttribute('aria-expanded') === 'false' && menu.hidden, 'menu started open');
    toggle.click();
    check(toggle.getAttribute('aria-expanded') === 'true' && !menu.hidden, 'menu did not open');
    check(menu.getAttribute('role') === 'menu', 'missing menu role');
    check(menu.textContent.includes(login.subject_id) && menu.textContent.includes(login.tenant_id),
      'missing account or workspace ID');
    const items = [...menu.querySelectorAll('[role="menuitem"]')];
    check(items.length === 3, 'expected 3 menu items');
    toggle.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}));
    items[0].focus();
    items[0].dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}));
    check(document.activeElement === items[1], 'ArrowDown did not advance menu focus');
    items[1].dispatchEvent(new KeyboardEvent('keydown', {key: 'End', bubbles: true}));
    check(document.activeElement === items[2], 'End did not focus last menu item');
    items[2].dispatchEvent(new KeyboardEvent('keydown', {key: 'Home', bubbles: true}));
    check(document.activeElement === items[0], 'Home did not focus first menu item');
    document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
    check(menu.hidden && toggle.getAttribute('aria-expanded') === 'false'
      && document.activeElement === toggle, 'Escape did not close and return focus');
    toggle.click();
    await new Promise(resolve => setTimeout(resolve, 0));
    el('main').dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}));
    await new Promise(resolve => setTimeout(resolve, 0));
    check(menu.hidden && toggle.getAttribute('aria-expanded') === 'false',
      'outside click did not close menu');
    toggle.click();
    toggle.click();
    check(menu.hidden && toggle.getAttribute('aria-expanded') === 'false',
      'second toggle click did not close menu');
    const tabs = [...document.querySelectorAll('[role="tab"]')];
    check(tabs.length === 3 && tabs.every(t => t.hasAttribute('aria-controls')),
      'primary tabs missing aria-controls');
    tabs[0].focus();
    tabs[0].dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}));
    check(document.activeElement === tabs[1] && tabs[1].getAttribute('aria-selected') === 'true',
      'ArrowRight did not switch primary tab');
    """)


def test_recent_chats_batch_create_and_goal_details(tmp_path):
    run_console(tmp_path, """
    const goal_id = crypto.randomUUID();
    const approval_id = crypto.randomUUID();
    const session_id = 'saved_session_1';
    const goal = {
      goal_id, run_id: null, version: 2, outcome: 'Finish Option 1',
      state: 'active', deadline: '2030-05-01T10:00:00Z',
      done_count: 0, total: 2, blocker: null, checks_left: 98,
    };
    const detail = {
      ...goal,
      source_request: 'Original user ask',
      task_ids: [10, 11],
      done_ids: [],
      check_interval_seconds: 3600,
      max_checks: 100,
      checks_used: 2,
      failure_reason: null,
      approval_id,
      approval_task_id: 10,
      approval_expires_at: '2099-05-01T10:00:00Z',
      next_action: 'review_mark_done',
      notifications: [{
        version: 2, kind: 'progress', done_count: 0, created_at: '2030-01-01T10:00:00Z',
      }],
    };
    routes['/api/console/overview'].goals = [goal];
    routes['/apps/pacetrellis/users/' + login.subject_id + '/sessions'] =
      [{id: session_id, lastUpdateTime: 1893456000}];
    routes['/apps/pacetrellis/users/' + login.subject_id + '/sessions/' + session_id] = {
      id: session_id,
      events: [
        {content: {role: 'user', parts: [{text: 'Past Q'}]}},
        {content: {role: 'model', parts: [{text: 'Past A'}]}},
      ],
    };
    routes['/api/task-goals/' + goal_id] = detail;
    routes['/api/task-goals/' + goal_id + '/commands'] = options => {
      const body = JSON.parse(options.body);
      check(body.action === 'approve' && body.confirmation === 'MARK_TASK_DONE'
        && body.approval_id === approval_id && body.task_id === 10, 'wrong approval body');
      return {
        goal_id, version: 3, state: 'active', outcome: goal.outcome, deadline: goal.deadline,
      };
    };
    const batchKeys = [];
    routes['/api/creations'] = options => {
      batchKeys.push(options.headers['Idempotency-Key']);
      if (batchKeys.length === 1) return new Response(null, {status: 503});
      const body = JSON.parse(options.body);
      check(body.items.length === 1 && body.items[0].operation === 'create_note', 'wrong batch');
      return {items: [{operation: 'create_note', id: 44}], replayed: false};
    };

    await signIn();
    const btn = label => [...document.querySelectorAll('button')]
      .find(b => b.textContent.trim() === label);
    btn('Recent chats').click();
    await waitForAction('recent');
    btn('Resume').click();
    await waitForAction('resume');
    check(el('reply').textContent === 'Past A', 'did not restore chat reply');

    btn('Load details').click();
    await waitForAction('detail');
    check(el('detail').textContent.includes('Original user ask'), 'missing source request');
    btn('Mark task done').click();
    await click('agree');
    check(el('notice').textContent.includes('marked done'), 'missing approval notice');

    el('tab-notes').click();
    await waitForAction('notes');
    btn('Create tasks & notes').click();
    const dialog = document.querySelector('.batch-dialog');
    check(dialog && dialog.open, 'batch dialog did not open');
    const titleInput = dialog.querySelector('input[id^="batch-title-"]');
    const contentInput = dialog.querySelector('textarea[id^="batch-content-"]');
    const setReactVal = (node, value) => {
      const proto = node.tagName === 'TEXTAREA'
        ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, 'value').set.call(node, value);
      node.dispatchEvent(new Event('input', {bubbles: true}));
    };
    setReactVal(titleInput, 'Batch note');
    setReactVal(contentInput, 'Atomic content');
    dialog.querySelector('form').requestSubmit();
    await waitForAction('batch error');
    await new Promise(r => setTimeout(r, 40));
    check(dialog.querySelector('[role=alert]')?.textContent.includes('unavailable'),
      'missing batch error inside active dialog');
    check(titleInput.value === 'Batch note', 'lost draft after failed creation');
    dialog.querySelector('form').requestSubmit();
    await waitForAction('batch');
    check(dialog.textContent.includes('Note #44'), 'missing batch receipt');
    check(batchKeys[0] && batchKeys[0] === batchKeys[1], 'retry changed operation key');
    dialog.querySelector('form').requestSubmit();
    await waitForAction('duplicate');
    check(batchKeys.length === 2, 'resubmitted a completed batch');
    """)


def test_chat_voice_dictation_fills_draft_without_auto_send(tmp_path):
    run_console(tmp_path, r"""
    let started = 0;
    let stopped = 0;
    let lastRec = null;
    window.SpeechRecognition = class FakeSpeech {
      constructor() {
        lastRec = this;
        this.continuous = false;
        this.interimResults = false;
        this.maxAlternatives = 0;
        this.lang = '';
        this.onresult = null;
        this.onerror = null;
        this.onend = null;
      }
      start() { started += 1; }
      stop() { stopped += 1; }
      abort() { stopped += 1; }
    };
    const origFetch = window.fetch;
    let sseCalled = false;
    window.fetch = async (url, options = {}) => {
      if (String(url).includes('/run_sse')) sseCalled = true;
      return origFetch(url, options);
    };
    await signIn();
    const dictate = el('dictate');
    check(dictate && dictate.getAttribute('aria-pressed') === 'false', 'missing dictate button');
    dictate.click();
    await new Promise(r => setTimeout(r, 0));
    check(started === 1 && el('dictate').getAttribute('aria-pressed') === 'true', 'not listening');

    lastRec.onresult({
      resultIndex: 0,
      results: [{ isFinal: false, length: 1, 0: { transcript: 'check goals' } }],
    });
    await new Promise(r => setTimeout(r, 40));
    check(document.body.textContent.includes('Listening: check goals'), 'missing interim status');
    check(el('message').value === '', 'interim should not modify textarea');

    el('dictate').click();
    await new Promise(r => setTimeout(r, 0));
    check(stopped === 1 && el('send').disabled, 'did not wait for the final transcript');
    lastRec.onresult({
      resultIndex: 0,
      results: [{ isFinal: true, length: 1, 0: { transcript: 'check goals today' } }],
    });
    lastRec.onend();
    await new Promise(r => setTimeout(r, 40));
    check(el('message').value === 'check goals today', 'final transcript missing');
    check(!sseCalled, 'dictation must not auto-send');

    check(!el('send').disabled && el('dictate').getAttribute('aria-pressed') === 'false',
      'did not stop');
    el('dictate').click();
    await new Promise(r => setTimeout(r, 0));
    check(started === 2, 'could not restart dictation');
    const lateResult = lastRec.onresult;
    await click('tab-notes');
    check(stopped === 2 && !lastRec.onresult, 'kept listening outside Goals');
    lateResult({
      resultIndex: 0,
      results: [{ isFinal: true, length: 1, 0: { transcript: 'private' } }],
    });
    check(el('message').value === 'check goals today', 'kept hidden transcript');
    """)
