"""Optional offline console interactions using a disposable Chromium test profile.

Point TEST_CHROMIUM at a Chromium headless shell to run these tests. The loopback
server exposes only the static console and test code. All API data is synthetic.
"""

import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.getenv("TEST_CHROMIUM"), reason="requires Chromium")
ASSETS = Path(__file__).parents[1] / "productivity_intelligence" / "console"


_HARNESS = """
const el = id => document.getElementById(id);
const check = (value, message) => { if (!value) throw new Error(message); };
const waitForAction = async id => {
  const main = el('main');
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
  el(id).click();
  await waitForAction(id);
};
const routes = {
  '/api/console/overview': {updated_at: '2030-01-01T12:00:00Z', goals: []},
  '/api/approvals': {approvals: []},
  '/api/bookings': {bookings: []}
};
let bearer = 'demo';
window.fetch = async (url, options) => {
  check(options.headers.Authorization === 'Bearer ' + bearer, 'missing token');
  check(options.cache === 'no-store' && options.credentials === 'omit'
    && options.mode === 'same-origin' && options.redirect === 'error', 'unsafe request');
  check(Object.hasOwn(routes, url), 'unexpected route ' + url);
  const value = routes[url];
  const result = typeof value === 'function' ? await value(options) : value;
  return result instanceof Response ? result : Response.json(result);
};
const signIn = async () => {
  el('token').value = 'demo';
  await click('open');
  check(!el('workspace').hidden, 'workspace did not open');
};
"""


def run_console(tmp_path, scenario):
    page = (ASSETS / "index.html").read_text(encoding="utf-8").replace(
        "</head>", '<script defer src="/test.js"></script></head>'
    )
    script = _HARNESS + "\n(async () => {\n" + scenario + """
    document.body.textContent = 'scenario passed';
  })().catch(error => { document.body.textContent = 'failed: ' + error.message; });
"""
    assets = {
        "/console": ("text/html", page.encode()),
        "/console/console.js": ("text/javascript", (ASSETS / "console.js").read_bytes()),
        "/console/console.css": ("text/css", (ASSETS / "console.css").read_bytes()),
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
                    "--no-first-run", "--disable-sync", "--dump-dom", "--virtual-time-budget=3000",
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
      return {goal_id: 'example'};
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
    await click('exit');
    check(!el('task-list').childElementCount && !el('ids').value, 'tasks retained at sign-out');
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
        return {};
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
