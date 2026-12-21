(() => {
  'use strict';

  const el = id => document.getElementById(id);
  const node = (tag, text, style) => {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (style) n.className = style;
    return n;
  };
  const group = (style, ...items) => {
    const n = node('div', null, style);
    n.append(...items);
    return n;
  };
  const button = (text, onClick, style) => {
    const n = node('button', text, style);
    n.type = 'button';
    n.addEventListener('click', onClick);
    return n;
  };
  function date(value, timeZone) {
    return new Date(value).toLocaleString(undefined, {
      dateStyle: 'medium', timeStyle: 'short', timeZone
    });
  }
  const pathID = id => encodeURIComponent(id);
  const labels = {
    missing_task: 'A task in this goal is missing.',
    overdue: 'The deadline has passed.',
    check_budget_exhausted: 'No checks remain for this goal.',
    insufficient_capacity: 'There is not enough free time for every task.',
    inspect_missing: 'Check for missing tasks before planning another session.',
    verify_completion: 'All tasks appear done. Verify completion to close the goal.',
    reschedule: 'Check the deadline and calendar conflicts before scheduling.',
    split_work: 'Break the remaining work into shorter sessions.',
    continue: 'Continue with the next unfinished task.'
  };
  class RequestError extends Error {}
  class SessionClosed extends Error {}
  let session = 0;
  let token = '', selected, goals = [], approvals = [], bookings = [], busy = false, decision;
  const keys = new Map();
  const reviews = new Map();
  const plans = new Map();

  function notice(message, error = false) {
    const dialog = document.querySelector('dialog[open]');
    const where = dialog ? dialog.querySelector('[role=alert]') : el('notice');
    where.classList.toggle('error', error);
    where.textContent = message;
  }
  function clear() {
    session++;
    token = '';
    goals = [];
    approvals = [];
    bookings = [];
    selected = null;
    decision = null;
    keys.clear();
    reviews.clear();
    plans.clear();
    document.querySelector('dialog[open]')?.close();
    document.querySelectorAll('form').forEach(form => form.reset());
    resetPicker();
    ['goals', 'inbox', 'detail', 'updated', 'question', 'description', 'count'].forEach(
      id => el(id).replaceChildren()
    );
    el('filter').value = 'all';
    el('account').hidden = el('workspace').hidden = true;
    el('welcome').hidden = false;
    notice('');
  }
  async function action(run) {
    if (busy) return;
    const origin = document.activeElement;
    busy = true;
    notice('Working…');
    el('main').setAttribute('aria-busy', 'true');
    document.querySelectorAll('button, select, input, textarea').forEach(n => n.disabled = true);
    try {
      const message = await run();
      notice(message || '');
    } catch (error) {
      if (!(error instanceof SessionClosed)) {
        notice(error instanceof RequestError ? error.message :
          'Unable to load this view. Refresh to check the latest state.', true);
      }
    } finally {
      busy = false;
      el('main').removeAttribute('aria-busy');
      document.querySelectorAll('button, select, input, textarea').forEach(n => n.disabled = false);
      if (!token) el('token').focus();
      else if (document.activeElement === document.body) {
        const modal = document.querySelector('dialog[open]');
        if (modal) modal.querySelector('button').focus();
        else if (origin.isConnected && origin !== document.body &&
          !origin.closest('dialog, [hidden]')) origin.focus();
        else el('detail').focus({ preventScroll: true });
      }
    }
  }
  async function api(path, body, keyed = false) {
    const started = session;
    if (!token) throw new RequestError('Enter your ID token.');
    const headers = { Authorization: 'Bearer ' + token };
    const json = body === undefined ? undefined : JSON.stringify(body);
    const operation = path + ' ' + json;
    if (keyed) {
      if (!keys.has(operation)) keys.set(operation, crypto.randomUUID());
      headers['Idempotency-Key'] = keys.get(operation);
    }
    if (json) headers['Content-Type'] = 'application/json';
    let response;
    try {
      response = await fetch('/api/' + path, {
        method: json ? 'POST' : 'GET', headers, body: json, mode: 'same-origin',
        redirect: 'error', credentials: 'omit', cache: 'no-store', signal: AbortSignal.timeout(30000)
      });
    } catch {
      if (started !== session) throw new SessionClosed();
      throw new RequestError('Connection interrupted. Refresh to check the result before retrying.');
    }
    // A response that outlives pagehide must never repopulate the restored page.
    if (started !== session) throw new SessionClosed();
    if ([401, 403].includes(response.status)) {
      clear();
      throw new RequestError('Access denied. Check your account and use a fresh token.');
    }
    if (!response.ok) {
      const messages = {
        404: 'This item is no longer available. Refresh the workspace.',
        409: 'The item changed or expired. Refresh before trying again.',
        422: 'Check your entries and use IDs for tasks you own.'
      };
      throw new RequestError(messages[response.status] ||
        'The service is unavailable. Refresh to verify the result before retrying.');
    }
    const result = await response.json();
    if (started !== session) throw new SessionClosed();
    if (keyed) keys.delete(operation);
    return result;
  }

  async function refresh(preferred = selected) {
    const snapshot = await api('console/overview');
    const inbox = await api('approvals');
    const proposals = await api('bookings');
    goals = snapshot.goals;
    approvals = inbox.approvals;
    bookings = proposals.bookings;
    selected = preferred;
    plans.clear();
    el('updated').textContent = 'Updated ' + new Date(snapshot.updated_at).toLocaleTimeString(
      undefined, { hour: 'numeric', minute: '2-digit' }
    );
    el('welcome').hidden = true;
    el('workspace').hidden = el('account').hidden = false;
    showGoals();
    showInbox();
  }

  function showGoals() {
    const filter = el('filter').value;
    const list = goals.filter(g => filter === 'all' || filter === g.state);
    const focus = list.find(g => g.goal_id === selected) || list[0];
    selected = focus?.goal_id;
    el('goals').replaceChildren();
    for (const goal of list) {
      const item = button(goal.outcome, () => {
        if (busy) return;
        selected = goal.goal_id;
        showGoals();
        el('detail').focus();
      });
      item.append(node('small', goal.done_count + ' of ' + goal.total + ' done, ' + goal.state));
      if (goal === focus) item.setAttribute('aria-current', 'true');
      el('goals').append(item);
    }
    el('detail').replaceChildren();
    if (focus) showGoal(focus);
    else el('detail').append(
      node('h2', goals.length ? 'No goals in this view' : 'Start with a goal'),
      node('p', goals.length ? 'Select another goal filter.' :
        'Create a goal from the tasks you own to review progress and plan your time.')
    );
  }

  function confirmChange(title, description, label, perform) {
    if (busy) return;
    decision = perform;
    el('question').textContent = title;
    el('description').textContent = description;
    el('agree').textContent = label;
    el('decision').querySelector('[role=alert]').replaceChildren();
    el('decision').showModal();
  }
  function transition(goal, command, label) {
    confirmChange(label + '?', goal.outcome, label, async () => {
      await api('task-goals/' + pathID(goal.goal_id) + '/commands',
        { action: command, version: goal.version }, true);
      el('decision').close();
      reviews.delete(goal.goal_id);
      await refresh();
      return 'Goal updated.';
    });
  }

  function showGoal(g) {
    const detail = el('detail');
    const bar = node('progress');
    bar.max = g.total;
    bar.value = g.done_count;
    bar.setAttribute('aria-label', 'Completed tasks');
    detail.append(
      group('between', node('span', g.state, 'state'), node('small', 'Due ' + date(g.deadline))),
      node('h2', g.outcome),
      group('between', node('strong', g.done_count + ' of ' + g.total + ' tasks done'),
        node('small', g.checks_left + ' checks left')), bar
    );
    if (g.blocker) detail.append(node('p', labels[g.blocker] || 'Check the task list.', 'warning'));
    const controls = group('row');
    for (const [command, label] of [
      [g.state === 'active' ? 'pause' : 'resume', g.state === 'active' ? 'Pause goal' : 'Resume goal'],
      ['cancel', 'Cancel goal']
    ]) {
      if (['active', 'paused'].includes(g.state)) {
        controls.append(button(label, () => transition(g, command, label),
          command === 'cancel' ? 'plain danger' : ''));
      }
    }
    if (g.state !== 'active') {
      detail.append(controls);
      return;
    }
    if (g.run_id) {
      controls.prepend(button('Check next steps', () => action(async () => {
        await api('workflows/' + pathID(g.run_id) + '/advance', {});
        await refresh();
        return 'Workflow checked.';
      }), 'primary'));
    } else {
      controls.prepend(button('Verify completion', () => transition(g, 'complete', 'Verify completion')));
    }
    detail.append(controls, reviewPanel(g), planPanel(g));
  }

  function reviewPanel(g) {
    const panel = group('tools', node('h3', 'Progress review'));
    const r = reviews.get(g.goal_id);
    const pending = r && ['pending','running'].includes(r.state);
    if (!r) panel.append(node('p', 'Compare unfinished tasks with upcoming calendar conflicts.'));
    else if (r.state === 'completed' && r.goal_version === g.version) {
      panel.append(node('p', labels[r.recommendation]),
        node('p', r.tasks.remaining + ' tasks remaining. ' + r.calendar.deadline_conflicts +
          ' calendar conflicts near the deadline.'));
    } else panel.append(node('p', pending ? 'Review in progress. Check again in 30 seconds.' :
      'Review ' + (r.goal_version === g.version ? r.state : 'out of date') + '.'));
    const controls = group('row', button(pending ? 'Check review' : 'Run review', () => action(async () => {
      const review = pending ? r : await api('reviews', { goal_id: g.goal_id }, true);
      reviews.set(g.goal_id, review);
      showGoals();
      const result = await api('reviews/' + pathID(review.review_id) + '/advance', {});
      reviews.set(g.goal_id, result);
      showGoals();
      return 'Review ' + result.state + '.';
    }), 'primary'));
    if (pending) controls.append(button('Cancel review', () => action(async () => {
      const result = await api('reviews/' + pathID(r.review_id) + '/cancel', {});
      reviews.set(g.goal_id, result);
      showGoals();
      return 'Review cancelled.';
    })));
    panel.append(controls);
    return panel;
  }

  function planPanel(g) {
    const plan = plans.get(g.goal_id);
    const panel = group('tools', node('h3', 'Study schedule'),
      node('p', 'Find free time before the deadline. This preview leaves your calendar unchanged.'));
    const settings = group('settings');
    for (const [key, label, min, max, fallback] of [
      ['minutes_per_task','Minutes per task',15,180,45], ['daily_limit','Tasks per day',1,8,3]
    ]) {
      const field = node('label', label);
      const input = node('input');
      Object.assign(input, { type: 'number', required: true, min, max, name: key, value: plan?.[key] ?? fallback });
      field.append(input);
      settings.append(field);
    }
    const form = node('form');
    form.append(settings, node('button', 'Preview schedule'));
    form.addEventListener('submit', event => {
      event.preventDefault();
      const body = { goal_id: g.goal_id };
      for (const [key, value] of new FormData(form)) body[key] = Number(value);
      action(async () => {
        const result = await api('learning/plan', body);
        if (result.version !== g.version) throw new RequestError('Goal changed. Refresh to continue.');
        plans.set(g.goal_id, result);
        showGoals();
        return 'Schedule preview ready.';
      });
    });
    panel.append(form);
    if (plan) {
      panel.append(node('p', plan.timezone + ' working hours ' + plan.work_hours));
      for (const issue of plan.blockers) panel.append(node('p', labels[issue], 'warning'));
      if (plan.unscheduled_ids.length) panel.append(node('p', 'Unscheduled task IDs ' + plan.unscheduled_ids.join(', ')));
      if (plan.missing_ids.length) panel.append(node('p', 'Missing task IDs ' + plan.missing_ids.join(', ')));
      if (!plan.slots.length && !plan.blockers.length) panel.append(node('p', 'All tasks finished.'));
      const list = node('ol');
      for (const slot of plan.slots) {
        const end = new Date(slot.end).toLocaleTimeString(undefined, {
          hour: 'numeric', minute: '2-digit', timeZone: plan.timezone
        });
        const item = node('li');
        item.append(node('small', date(slot.start, plan.timezone) + ' – ' + end),
          node('strong', slot.title || 'Task ' + slot.task_id));
        item.append(button('Propose this slot', () => action(async () => {
          await api('bookings/study', {
            goal_id: g.goal_id, version: plan.version, task_id: slot.task_id, title: slot.title,
            start: slot.start, timezone: plan.timezone,
            minutes_per_task: plan.minutes_per_task, daily_limit: plan.daily_limit
          });
          await refresh(g.goal_id);
          el('inbox').querySelector('button')?.focus();
          return 'Review the proposal in the inbox. Your calendar is unchanged.';
        })));
        list.append(item);
      }
      panel.append(list);
    }
    return panel;
  }

  function showInbox() {
    el('count').textContent = approvals.length + bookings.length;
    el('inbox').replaceChildren();
    if (!approvals.length && !bookings.length) {
      el('inbox').append(node('p', 'No changes waiting for your approval.'));
    }
    for (const b of bookings) {
      const row = node('section');
      const controls = group('row');
      const when = date(b.start, b.timezone) + ' (' + b.timezone + ') for ' +
        b.duration_minutes + ' minutes';
      const study = b.study ? 'Study task #' + b.study.task_id + '. ' : '';
      const details = study + when + '. Start in UTC ' + new Date(b.start).toISOString();
      for (const approve of [true, false]) {
        const label = approve ? 'Book event' : 'Decline';
        controls.append(button(label, () => confirmChange(label + '?',
          details + '. Title ' + b.title + (b.description ? '. Description ' + b.description : ''),
          label, async () => {
            await api('bookings/' + pathID(b.booking_id) + (approve ? '/approve' : '/decline'),
              { confirmation: approve ? 'BOOK_EVENT' : 'DECLINE' }, true);
            el('decision').close();
            reviews.clear();
            await refresh();
            return approve ? 'Event booked.' : 'Booking declined.';
          }), approve ? 'primary' : 'plain'));
      }
      row.append(node('strong', b.title), node('p', details));
      if (b.description) row.append(node('p', b.description));
      row.append(node('small', 'Expires ' + date(b.expires_at)), controls);
      el('inbox').append(row);
    }
    for (const a of approvals) {
      const op = a.operation.replaceAll('_',' ') + (a.status ? ' to ' + a.status.replaceAll('_',' ') : '');
      const text = op[0].toUpperCase() + op.slice(1);
      const row = node('section');
      const ids = 'Target IDs ' + a.ids.join(', ');
      const controls = group('row');
      for (const label of ['Approve','Decline']) {
        controls.append(button(label, () => confirmChange(label + ' this change?', text + '. ' + ids +
          (label === 'Approve' && a.operation.startsWith('delete') ? '. Deletion is permanent.' : ''), label, async () => {
            await api('approvals/' + pathID(a.approval_id) + '/' + label.toLowerCase(),
              { confirmation: label.toUpperCase() }, true);
            el('decision').close();
            reviews.clear();
            await refresh();
            return 'Decision recorded.';
          }), label === 'Approve' ? 'primary' : 'plain'));
      }
      row.append(node('strong', text), node('p', ids), node('small', 'Expires ' + date(a.expires_at)), controls);
      el('inbox').append(row);
    }
  }

  el('signin').addEventListener('submit', event => {
    event.preventDefault();
    const value = el('token').value.trim();
    el('token').value = '';
    action(async () => {
      token = value;
      try {
        await refresh();
        el('heading').focus();
      } catch (error) {
        clear();
        throw error;
      }
    });
  });
  el('refresh').onclick = () => action(async () => {
    reviews.forEach((r, id) => { if (r.state === 'completed') reviews.delete(id); });
    await refresh();
    return 'Workspace refreshed.';
  });
  el('exit').onclick = () => { clear(); el('token').focus(); };
  el('filter').onchange = showGoals;

  // Keep one ordered selection in the editable field across pages. The server
  // rechecks ownership on create, including any IDs entered by hand.
  function selectedTasks() {
    const value = el('ids').value.trim();
    if (!value) return [];
    const parts = value.split(',').map(part => part.trim());
    const ids = parts.map(Number);
    if (parts.length > 32 || parts.some(x => !/^[1-9][0-9]*$/.test(x)) ||
      ids.some(id => !Number.isSafeInteger(id)) || new Set(ids).size !== ids.length) return null;
    return ids;
  }
  function syncPicker() {
    const ids = selectedTasks();
    el('task-count').textContent = ids ? ids.length + ' of 32 selected' : 'Check the task IDs';
    for (const box of el('task-list').querySelectorAll('input')) {
      box.checked = ids?.includes(Number(box.value)) ?? false;
    }
  }
  function resetPicker() {
    el('task-list').replaceChildren();
    el('task-list').hidden = el('older-tasks').hidden = true;
    el('older-tasks').onclick = null;
    el('browse-tasks').textContent = 'Browse open tasks';
    syncPicker();
  }
  function chooseTask(box, id) {
    const ids = selectedTasks();
    if (!ids || (box.checked && ids.length >= 32)) {
      syncPicker();
      notice(ids ? 'Remove a task before selecting another.' :
        'Check the IDs for duplicates or missing numbers before selecting more tasks.', true);
      return;
    }
    el('ids').value = (box.checked ? [...ids, id] : ids.filter(i => i !== id)).join(', ');
    syncPicker();
    notice('');
  }
  async function browseTasks(beforeId) {
    if (busy) return;
    let loaded = false;
    await action(async () => {
      const path = 'console/tasks' + (beforeId ? '?before_id=' + pathID(beforeId) : '');
      const page = await api(path);
      const list = el('task-list');
      list.replaceChildren();
      for (const task of page.tasks) {
        const box = node('input');
        box.type = 'checkbox';
        box.value = task.task_id;
        box.addEventListener('change', () => chooseTask(box, task.task_id));
        const title = node('span');
        title.append(node('bdi', task.title),
          node('small', '#' + task.task_id + ' · ' + task.status.replaceAll('_', ' ')));
        const label = node('label');
        label.append(box, title);
        list.append(label);
      }
      if (!page.tasks.length) list.append(node('p', beforeId ?
        'No more open tasks.' : 'No open tasks. You can enter existing task IDs below.'));
      list.hidden = false;
      list.scrollTop = 0;
      el('browse-tasks').textContent = beforeId ? 'Newest tasks' : 'Refresh tasks';
      el('older-tasks').hidden = !page.next_before_id;
      el('older-tasks').onclick = () => browseTasks(page.next_before_id);
      syncPicker();
      loaded = true;
    });
    if (loaded && el('create').open) (el('task-list').querySelector('input') || el('ids')).focus();
  }
  el('browse-tasks').onclick = () => browseTasks();
  el('ids').oninput = syncPicker;
  el('create').addEventListener('close', resetPicker);
  el('new').onclick = () => {
    resetPicker();
    el('create').querySelector('[role=alert]').replaceChildren();
    el('create').showModal();
  };
  el('new-goal').onsubmit = event => {
    event.preventDefault();
    const outcome = el('outcome').value.trim();
    const task_ids = selectedTasks();
    if (!outcome || !task_ids?.length) {
      notice('Enter a goal and up to 32 distinct, positive task IDs.', true);
      return;
    }
    const body = { outcome, source_request: outcome, task_ids, max_checks: Number(el('checks').value),
      deadline: new Date(el('deadline').value).toISOString() };
    action(async () => {
      const goal = await api('task-goals', body, true);
      el('create').close();
      el('new-goal').reset();
      el('filter').value = 'all';
      await refresh(goal.goal_id);
      return 'Goal created.';
    });
  };
  el('confirm').onsubmit = event => { event.preventDefault(); action(decision); };
  document.querySelectorAll('[data-dismiss]').forEach(b => b.onclick = () => b.closest('dialog').close());
  document.querySelectorAll('dialog').forEach(d => d.oncancel = event => { if (busy) event.preventDefault(); });
  window.addEventListener('pagehide', clear);
  if (location.protocol === 'https:' ||
      (location.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(location.hostname))) {
    el('open').disabled = false;
  } else {
    el('token').disabled = true;
    notice('Open the secure HTTPS address to sign in.', true);
  }
})();
