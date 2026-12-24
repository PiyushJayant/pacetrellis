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
  const pathId = id => encodeURIComponent(id);
  const trustedOrigin = location.protocol === 'https:' ||
    (location.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(location.hostname));
  const labels = {
    missing_task: 'A task in this goal is missing.',
    overdue: 'The deadline has passed.',
    check_budget_exhausted: 'No checks remain for this goal.',
    inspect_missing: 'Check for missing tasks before planning another session.',
    verify_completion: 'All tasks appear done. Verify completion to close the goal.',
    reschedule: 'Check the deadline and calendar conflicts before scheduling.',
    split_work: 'Break the remaining work into shorter sessions.',
    continue: 'Continue with the next unfinished task.'
  };
  class RequestError extends Error {
    constructor(message, status) {
      super(message);
      this.status = status;
    }
  }
  class SessionClosed extends Error {}
  let session = 0;
  let account, expires, chatId, controller = new AbortController();
  let selected, goals = [], approvals = [], bookings = [], busy = false, decision;
  const keys = new Map();
  const reviews = new Map();
  const plans = new Map();

  function notice(message, error = false) {
    const dialog = document.querySelector('dialog[open]');
    const where = dialog ? dialog.querySelector('[role=alert]') : el('notice');
    if (!dialog) {
      where.setAttribute('role', error ? 'alert' : 'status');
      where.setAttribute('aria-live', error ? 'assertive' : 'polite');
    }
    where.classList.toggle('error', error);
    where.textContent = message;
  }
  function setBusy(value) {
    busy = value;
    if (busy) el('main').setAttribute('aria-busy', 'true');
    else el('main').removeAttribute('aria-busy');
    document.querySelectorAll('button:not(#exit), select, input, textarea')
      .forEach(control => control.disabled = busy || !trustedOrigin);
  }
  function clear(message = '') {
    session++;
    controller.abort();
    controller = new AbortController();
    clearTimeout(expires);
    account = chatId = null;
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
    closeLegacy();
    ['goals', 'inbox', 'detail', 'updated', 'question', 'description', 'count', 'reply'].forEach(
      id => el(id).replaceChildren()
    );
    document.querySelectorAll('[role=alert]').forEach(n => n.replaceChildren());
    el('filter').value = 'all';
    el('account').hidden = el('workspace').hidden = true;
    el('welcome').hidden = false;
    setBusy(false);
    el('email').focus();
    notice(message, Boolean(message));
  }
  async function action(run) {
    if (busy) return;
    const started = session;
    const origin = document.activeElement;
    notice('Working…');
    setBusy(true);
    try {
      const message = await run();
      if (started === session) notice(message || '');
    } catch (error) {
      if (started === session && !(error instanceof SessionClosed)) {
        const message = error instanceof RequestError ? error.message :
          'Unable to load this view. Refresh to check the latest state.';
        if (el('workspace').hidden) clear(message);
        else notice(message, true);
      }
    } finally {
      if (started !== session) return;
      setBusy(false);
      if (origin === el('message') || origin === el('send')) el('message').focus();
      else if (document.activeElement === document.body) {
        const modal = document.querySelector('dialog[open]');
        if (modal) modal.querySelector('button').focus();
        else if (origin.isConnected && origin !== document.body &&
          !origin.closest('dialog, [hidden]')) origin.focus();
        else el('detail').focus({ preventScroll: true });
      }
    }
  }
  async function request(path, headers, body, timeout = 30000) {
    const started = session;
    if (body) headers['Content-Type'] = 'application/json';
    let response;
    try {
      response = await fetch(path, {
        method: body ? 'POST' : 'GET', headers, body, mode: 'same-origin',
        redirect: 'error', credentials: 'omit', cache: 'no-store',
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(timeout)])
      });
    } catch {
      if (started !== session) throw new SessionClosed();
      throw new RequestError('Connection interrupted. Refresh to check the result before retrying.');
    }
    // A response that outlives pagehide must never repopulate the restored page.
    if (started !== session) throw new SessionClosed();
    return response;
  }
  async function authenticate(credentials) {
    const started = session;
    try {
      const response = await request(credentials ? '/auth/sign-in' : '/auth/refresh', {},
        JSON.stringify(credentials || {refresh_token: account.refresh_token}));
      if (!response.ok) throw new RequestError(response.status === 503 ?
        'Sign-in is temporarily unavailable.' : 'Check your account and invitation, then sign in again.');
      const result = await response.json();
      if (started !== session) throw new SessionClosed();
      if (![result.subject_id, result.tenant_id].every(validUuid) ||
          !['viewer', 'member', 'admin', 'owner'].includes(result.role) ||
          ![result.id_token, result.refresh_token].every(t =>
            typeof t === 'string' && t.length <= 8192 && !/\s/.test(t) && t.length > 0) ||
          !Number.isInteger(result.expires_in) || result.expires_in <= 0 || result.expires_in > 86400 ||
          (account && (account.subject_id !== result.subject_id || account.tenant_id !== result.tenant_id))) {
        throw new RequestError('Sign in with an active workspace account.');
      }
      if (result.role === 'viewer') {
        throw new RequestError('The console requires member, admin or owner access.');
      }
      const lifetime = result.expires_in * 1000;
      account = {...result, until: Date.now() + lifetime};
      clearTimeout(expires);
      expires = setTimeout(() => clear('Session expired. Sign in again.'), lifetime);
    } catch (error) {
      if (started === session) clear(error instanceof RequestError ? error.message :
        'Unable to verify this account. Sign in again.');
      throw new SessionClosed();
    }
  }
  async function authorized(path, body, keyed = false, stream = false, verify, expectedStatus = 200) {
    const started = session;
    if (!account) throw new SessionClosed();
    if (Date.now() >= account.until) {
      clear('Session expired. Sign in again.');
      throw new SessionClosed();
    }
    // Refresh before sending. Never replay a rejected command with a new credential.
    if (Date.now() + 30000 >= account.until) await authenticate();
    if (started !== session) throw new SessionClosed();
    const headers = { Authorization: 'Bearer ' + account.id_token };
    const json = body === undefined ? undefined : JSON.stringify(body);
    const operation = path + ' ' + json;
    if (keyed) {
      if (!keys.has(operation)) keys.set(operation, crypto.randomUUID());
      headers['Idempotency-Key'] = keys.get(operation);
    }
    const response = await request(path, headers, json, stream ? 120000 : 30000);
    if ([401, 403].includes(response.status)) {
      clear('Access denied. Check your account and sign in again.');
      throw new SessionClosed();
    }
    if (!response.ok) {
      if (response.status === 409 && ['/api/learning/plan', '/api/bookings/study'].includes(path)) {
        const failure = await response.json().catch(() => null);
        if (started !== session) throw new SessionClosed();
        if (failure?.detail?.code === 'unresolved_calendar') {
          throw new RequestError(
            'Select Review missing time zones in Approvals, then preview the schedule again.', 409);
        }
      }
      const messages = {
        404: 'This item is no longer available. Refresh the workspace.',
        409: 'The item changed or expired. Refresh before trying again.',
        422: path.startsWith('/api/bookings/legacy/') ?
          'Check the event time zone and UTC offset.' : 'Check your entries and use IDs for tasks you own.'
      };
      throw new RequestError(messages[response.status] ||
        'The service is unavailable. Refresh to verify the result before retrying.', response.status);
    }
    const result = stream ? await readReply(response, started) : await response.json();
    if (started !== session) throw new SessionClosed();
    // A lost or unverified receipt must leave the key intact for an explicit retry.
    if (verify && (response.status !== expectedStatus || !verify(result))) {
      throw new RequestError('Unable to verify the result. Refresh before retrying.');
    }
    if (keyed) keys.delete(operation);
    return result;
  }
  const api = (path, body, keyed, verify, status) =>
    authorized('/api/' + path, body, keyed, false, verify, status);

  async function readReply(response, started) {
    // ADK sends partial text, tool events and the complete model answer. Show
    // progress while streaming and publish only the final, non-tool response.
    const interrupted = new RequestError('Reply interrupted. Refresh to verify changes before retrying.');
    if (!response.body || !/^text\/event-stream(?:;|$)/i.test(response.headers.get('Content-Type'))) {
      throw interrupted;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8', {fatal: true});
    let bytes = 0, pending = '', reply = '';
    try {
      while (true) {
        const {value, done} = await reader.read();
        if (started !== session) throw new SessionClosed();
        if (done) break;
        bytes += value.byteLength;
        if (bytes > 1024 * 1024) throw interrupted;
        const frames = (pending + decoder.decode(value, {stream: true})).split(/\r?\n\r?\n/);
        pending = frames.pop();
        for (const frame of frames) {
          const data = frame.split(/\r?\n/).filter(line => line.startsWith('data:'))
            .map(line => line.slice(5)).join('\n');
          if (!data) continue;
          const event = JSON.parse(data);
          if (event.error || event.errorCode || event.errorMessage ||
              event.error_code || event.error_message) throw interrupted;
          // The HTTP filter replaces model deltas with content-free progress markers.
          // A marker starts a new reply even if the stream ends before its final text.
          reply = '';
          if (event.partial) {
            notice('Receiving reply…');
            continue;
          }
          if ([event.finishReason, event.finish_reason].some(reason =>
              reason != null && reason !== 'STOP')) throw interrupted;
          const parts = event.content?.parts;
          if (event.content?.role !== 'model' || !Array.isArray(parts)) continue;
          notice('Receiving reply…');
          if (parts.some(p => p.functionCall || p.functionResponse ||
              p.executableCode || p.codeExecutionResult || p.function_call ||
              p.function_response || p.executable_code || p.code_execution_result)) continue;
          reply = parts.filter(p => !p.thought && typeof p.text === 'string')
            .map(p => p.text).join('').trim();
        }
      }
      if ((pending + decoder.decode()).trim() || !reply) throw interrupted;
      return reply;
    } catch {
      await reader.cancel().catch(() => {});
      throw interrupted;
    } finally {
      reader.releaseLock();
    }
  }

  const validId = id => Number.isSafeInteger(id) && id > 0;
  const validUuid = id => typeof id === 'string' &&
    /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(id);
  const validTime = value => typeof value === 'string' &&
    /^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(value) &&
    Number.isFinite(Date.parse(value)) && new Date(value.slice(0, 10)).toISOString().startsWith(value.slice(0, 10));
  const sameFields = (a, b, fields) => fields.every(field => a[field] === b[field]);
  function validGoalReceipt(result, goal, state, version) {
    return validUuid(result?.goal_id) && !('error' in result) &&
      validId(result.version) && result.version === version && result.state === state &&
      result.outcome === goal.outcome && validTime(result.deadline) &&
      Date.parse(result.deadline) === Date.parse(goal.deadline);
  }
  function createdGoal(result, body) {
    return validGoalReceipt(result, body, 'active', 1) &&
      sameFields(result, body, ['source_request', 'max_checks']) &&
      Array.isArray(result.task_ids) && result.task_ids.length === body.task_ids.length &&
      result.task_ids.every((id, i) => id === body.task_ids[i]);
  }
  function sameBooking(a, b) {
    return sameFields(a, b, ['booking_id', 'start', 'timezone', 'duration_minutes',
      'title', 'description', 'expires_at']) &&
      (b.study === null ? a.study === null : a.study &&
        sameFields(a.study, b.study, ['goal_id', 'task_id', 'version']));
  }
  function validZone(zone) {
    if (typeof zone !== 'string' || !zone || zone.length > 64) return false;
    try {
      new Intl.DateTimeFormat(undefined, {timeZone: zone});
      return true;
    } catch {
      return false;
    }
  }
  function validBooking(b, state) {
    return validUuid(b?.booking_id) && !('error' in b) && b.state === state &&
      (state === 'approved' ? validId(b.event_id) : b.event_id === null) &&
      validTime(b.start) && validTime(b.expires_at) && validZone(b.timezone) &&
      typeof b.title === 'string' && b.title.trim() && typeof b.description === 'string' &&
      validId(b.duration_minutes) && b.duration_minutes <= 1440 &&
      (b.study === null || (validUuid(b.study?.goal_id) &&
        validId(b.study.task_id) && validId(b.study.version)));
  }
  const approvalLabels = {
    delete_task: 'Delete task', delete_tasks: 'Delete tasks',
    delete_note: 'Delete note', delete_notes: 'Delete notes',
    delete_event: 'Delete event', delete_events: 'Delete events',
    update_task_status: 'Set task status', update_tasks_status: 'Set status for selected tasks'
  };
  const statusLabels = {pending: 'Pending', in_progress: 'In progress', done: 'Completed'};
  function validApproval(a, state) {
    if (!validUuid(a?.approval_id) || 'error' in a || a.state !== state || !validTime(a.expires_at) ||
        !Array.isArray(a.ids) || !a.ids.length || a.ids.length > 32 || !a.ids.every(validId) ||
        new Set(a.ids).size !== a.ids.length || typeof a.operation !== 'string' ||
        !Object.hasOwn(approvalLabels, a.operation)) return false;
    if (a.operation.startsWith('delete_')) {
      return a.status === null && (a.operation.endsWith('s') || a.ids.length === 1);
    }
    return typeof a.status === 'string' && Object.hasOwn(statusLabels, a.status) &&
      (a.operation === 'update_tasks_status' || (a.operation === 'update_task_status' && a.ids.length === 1));
  }
  function validPending(items, id, validate) {
    return Array.isArray(items) && items.length <= 50 && items.every(item => validate(item, 'pending')) &&
      new Set(items.map(item => item[id])).size === items.length;
  }
  function discardDecisions() {
    decision = null;
    el('decision').close();
    closeLegacy();
    bookings = [];
    approvals = [];
    reviews.clear();
    plans.clear();
    el('count').textContent = '–';
    el('inbox').replaceChildren(node('p', 'Refresh to check for pending changes.'));
    showGoals();
    el('inbox').focus();
  }
  async function submitDecision(path, body, keyed, verify) {
    try {
      return await api(path, body, keyed, verify);
    } catch (error) {
      // Another tab may already have changed the item or calendar.
      if (error.status === 404 || error.status === 409) discardDecisions();
      throw error;
    }
  }
  async function refresh(preferred = selected) {
    const snapshot = await api('console/overview');
    const inbox = await api('approvals');
    const proposals = await api('bookings');
    if (!Array.isArray(snapshot?.goals) || snapshot.goals.length > 100 ||
        !snapshot.goals.every(goal => validId(goal?.version)) ||
        !validPending(inbox?.approvals, 'approval_id', validApproval) ||
        !validPending(proposals?.bookings, 'booking_id', validBooking)) {
      discardDecisions();
      throw new RequestError('Cannot verify pending changes. Refresh the workspace.');
    }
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
    const states = {pause: 'paused', resume: 'active', cancel: 'cancelled', complete: 'completed'};
    confirmChange(label + '?', goal.outcome, label, async () => {
      await api('task-goals/' + pathId(goal.goal_id) + '/commands',
        { action: command, version: goal.version }, true,
        result => validGoalReceipt(result, goal, states[command], goal.version + 1) &&
          result.goal_id === goal.goal_id);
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
        await api('workflows/' + pathId(g.run_id) + '/advance', {});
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
      const result = await api('reviews/' + pathId(review.review_id) + '/advance', {});
      reviews.set(g.goal_id, result);
      showGoals();
      return 'Review ' + result.state + '.';
    }), 'primary'));
    if (pending) controls.append(button('Cancel review', () => action(async () => {
      const result = await api('reviews/' + pathId(r.review_id) + '/cancel', {});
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
      node('p', 'Check up to 30 days, stopping at the deadline. This preview leaves your calendar unchanged.'));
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
        if (plans.delete(g.goal_id)) showGoals();
        const result = await api('learning/plan', body);
        if (result?.version !== g.version || !validId(result.version) ||
            !sameFields(result, body, ['goal_id', 'minutes_per_task', 'daily_limit']) ||
            !validZone(result.timezone) || !validTime(result.horizon_end) ||
            !Array.isArray(result.blockers) || !Array.isArray(result.slots) ||
            ![result.missing_ids, result.unscheduled_ids].every(ids =>
              Array.isArray(ids) && ids.every(validId)) ||
            !result.slots.every(slot => validId(slot?.task_id) &&
              typeof slot.title === 'string' && slot.title.trim() &&
              validTime(slot.start) && validTime(slot.end) &&
              Date.parse(slot.end) - Date.parse(slot.start) === body.minutes_per_task * 60000)) {
          throw new RequestError('Cannot verify the schedule. Refresh to continue.');
        }
        plans.set(g.goal_id, result);
        showGoals();
        return 'Schedule preview ready.';
      });
    });
    panel.append(form);
    if (plan) {
      panel.append(node('p', plan.timezone + ' working hours ' + plan.work_hours));
      for (const issue of plan.blockers) {
        const reason = issue === 'insufficient_capacity' ?
          'Not enough free time for every task in the period checked up to ' +
            date(plan.horizon_end, plan.timezone) + ' (' + plan.timezone + ').' :
          labels[issue];
        panel.append(node('p', reason, 'warning'));
      }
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
          const proposal = await submitDecision('bookings/study', {
            goal_id: g.goal_id, version: plan.version, task_id: slot.task_id, title: slot.title,
            start: slot.start, timezone: plan.timezone,
            minutes_per_task: plan.minutes_per_task, daily_limit: plan.daily_limit
          }, false, b => validBooking(b, 'pending') && b.study?.goal_id === g.goal_id &&
            b.study.version === plan.version && b.study.task_id === slot.task_id &&
            b.title === slot.title && !b.description && b.timezone === plan.timezone &&
            b.duration_minutes === plan.minutes_per_task && Date.parse(b.start) === Date.parse(slot.start) &&
            !/\.\d*[1-9]/.test(b.start));
          plans.delete(g.goal_id);
          showGoals();
          await refresh(g.goal_id);
          const row = el('booking-' + proposal.booking_id);
          if (!row || !bookings.some(b => sameBooking(b, proposal))) {
            throw new RequestError('Proposal changed. Preview the schedule again.');
          }
          row.querySelector('button').focus();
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
      row.id = 'booking-' + b.booking_id;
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
            await submitDecision('bookings/' + pathId(b.booking_id) + (approve ? '/approve' : '/decline'),
              { confirmation: approve ? 'BOOK_EVENT' : 'DECLINE' }, true,
              result => validBooking(result, approve ? 'approved' : 'declined') &&
                sameBooking(result, b));
            discardDecisions();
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
      const text = approvalLabels[a.operation] + (a.status ? ' to ' + statusLabels[a.status] : '');
      const row = node('section');
      const ids = 'Target IDs ' + a.ids.join(', ');
      const controls = group('row');
      for (const label of ['Approve','Decline']) {
        controls.append(button(label, () => confirmChange(label + ' this change?', text + '. ' + ids +
          (label === 'Approve' && a.operation.startsWith('delete') ? '. Deletion is permanent.' : ''), label, async () => {
            await submitDecision('approvals/' + pathId(a.approval_id) + '/' + label.toLowerCase(),
              { confirmation: label.toUpperCase() }, true,
              result => validApproval(result, label === 'Approve' ? 'approved' : 'declined') &&
                sameFields(result, a, ['approval_id', 'operation', 'status', 'expires_at']) &&
                result.ids.length === a.ids.length && result.ids.every((id, i) => id === a.ids[i]));
            discardDecisions();
            await refresh();
            return 'Decision recorded.';
          }), label === 'Approve' ? 'primary' : 'plain'));
      }
      row.append(node('strong', text), node('p', ids), node('small', 'Expires ' + date(a.expires_at)), controls);
      el('inbox').append(row);
    }
  }

  function closeLegacy() {
    el('legacy').replaceChildren();
    el('legacy').hidden = true;
    el('legacy-toggle').setAttribute('aria-expanded', 'false');
    el('legacy-toggle').textContent = 'Review missing time zones';
  }
  function validLegacyZone(zone) {
    return /^(UTC|[A-Za-z_]+\/[A-Za-z_0-9+/-]+)$/.test(zone) && validZone(zone);
  }
  function legacyTime(wall, zone, offset) {
    // Round-trip the explicitly chosen instant. Both occurrences of a repeated
    // hour are valid, but a skipped hour cannot round-trip with any offset.
    if (!validLegacyZone(zone) ||
        !/^[+-](?:[01]\d|2[0-3]):[0-5]\d$/.test(offset) || offset === '-00:00') return;
    const instant = new Date(wall + offset);
    try {
      const parts = new Intl.DateTimeFormat('en-US', {
        timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
      }).formatToParts(instant);
      const local = Object.fromEntries(parts.map(p => [p.type, p.value]));
      const day = [local.year, local.month, local.day].join('-');
      const time = [local.hour, local.minute, local.second].join(':');
      if (day + 'T' + time === wall.slice(0, 19)) {
        // A JavaScript Date truncates PostgreSQL's fractional seconds to milliseconds.
        return instant.toISOString().slice(0, 19) + wall.slice(19) + 'Z';
      }
    } catch {
      // Unknown IANA zone or invalid date. Leave the event unchanged.
    }
  }
  function legacyForm(entry) {
    const form = node('form');
    form.autocomplete = 'off';
    const error = node('p');
    error.setAttribute('role', 'alert');
    const details = '#' + entry.event_id + ' · version ' + entry.version +
      ' · ' + entry.wall_time.replace('T', ' ') +
      ' · ' + entry.duration_minutes + ' minutes';
    form.append(node('strong', entry.title), node('small', details));
    for (const [name, label, maxLength] of [
      ['timezone', 'IANA time zone', 64], ['offset', 'UTC offset (±HH:MM)', 6]
    ]) {
      const field = node('label', label);
      const input = node('input');
      Object.assign(input, {name, required: true, maxLength, spellcheck: false});
      field.append(input);
      form.append(field);
    }
    form.append(error, node('button', 'Review time'));
    form.onsubmit = event => {
      event.preventDefault();
      const timezone = form.elements.timezone.value.trim();
      const offset = form.elements.offset.value.trim();
      const utc = legacyTime(entry.wall_time, timezone, offset);
      if (!utc) {
        error.textContent = 'Check the zone and offset. The local time must exist in that zone.';
        (validLegacyZone(timezone) ? form.elements.offset : form.elements.timezone).focus();
        return;
      }
      error.replaceChildren();
      const start = entry.wall_time + offset;
      confirmChange('Confirm event time zone?', entry.title + ' · ' + details + '. ' +
        start + ' in ' + timezone + ' is ' + utc + ' UTC.', 'Confirm time zone', async () => {
          await submitDecision('bookings/legacy/' + pathId(entry.event_id) + '/resolve',
            {timezone, start, version: entry.version, confirmation: 'CONFIRM_TIMEZONE'}, false,
            result => result?.resolved === true && result.event_id === entry.event_id);
          discardDecisions();
          el('legacy-toggle').focus();
          return 'Event time zone saved. Preview your schedule again to check availability.';
        });
    };
    return form;
  }
  async function loadLegacy(beforeId) {
    const path = 'bookings/legacy' + (beforeId ? '?before_id=' + pathId(beforeId) : '');
    const page = await api(path);
    if (!Array.isArray(page?.events) || page.events.length > 20 ||
        !page.events.every(entry => validId(entry?.event_id) && validId(entry.version) &&
          validId(entry.duration_minutes) && typeof entry.title === 'string' &&
          typeof entry.wall_time === 'string' &&
          /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?$/.test(entry.wall_time)) ||
        (page.next_before_id !== null && !validId(page.next_before_id))) {
      closeLegacy();
      throw new RequestError('Cannot verify these event versions. Refresh to review again.');
    }
    const list = el('legacy');
    list.replaceChildren(node('p', page.events.length ?
      'Enter the original zone and offset, for example Asia/Kolkata and +05:30. ' +
      'For a repeated hour, choose the offset that was in effect.' : 'No events on this page.'));
    for (const entry of page.events) list.append(legacyForm(entry));
    for (const [visible, id, label, cursor] of [
      [beforeId, 'legacy-newest', 'Newest events', null],
      [page.next_before_id, 'legacy-older', 'Older events', page.next_before_id]
    ]) {
      if (!visible) continue;
      const control = button(label, () => action(() => loadLegacy(cursor)));
      control.id = id;
      list.append(control);
    }
    list.hidden = false;
    el('legacy-toggle').setAttribute('aria-expanded', 'true');
    el('legacy-toggle').textContent = 'Hide event times';
    list.focus();
  }
  el('legacy-toggle').onclick = () => {
    if (el('legacy').hidden) action(() => loadLegacy());
    else closeLegacy();
  };

  el('signin').addEventListener('submit', event => {
    event.preventDefault();
    if (!trustedOrigin || busy || account) return;
    const credentials = {email: el('email').value.trim(), password: el('password').value};
    const invite = el('invitation').value.trim();
    if (invite) credentials.invitation_id = invite;
    el('signin').reset();
    action(async () => {
      await authenticate(credentials);
      await refresh();
      el('heading').focus();
    });
  });
  el('message').addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      el('chat').requestSubmit();
    }
  });
  el('chat').addEventListener('submit', event => {
    event.preventDefault();
    const text = el('message').value.trim();
    if (!text || !account) return;
    action(async () => {
      el('reply').replaceChildren();
      const appName = 'productivity_intelligence';
      const userId = account.subject_id;
      if (!chatId) {
        const result = await authorized('/apps/' + appName + '/users/' + pathId(userId) + '/sessions', {});
        if (typeof result.id !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(result.id)) {
          throw new RequestError('Unable to start your conversation.');
        }
        chatId = result.id;
      }
      const reply = await authorized('/run_sse', {
        appName, userId, sessionId: chatId, streaming: true,
        newMessage: {role: 'user', parts: [{text}]}
      }, true, true);
      el('reply').textContent = reply;
      el('message').value = '';
      await refresh();
    });
  });
  el('refresh').onclick = () => action(async () => {
    closeLegacy();
    reviews.forEach((r, id) => { if (r.state === 'completed') reviews.delete(id); });
    await refresh();
    return 'Workspace refreshed.';
  });
  el('exit').onclick = () => clear();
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
      const path = 'console/tasks' + (beforeId ? '?before_id=' + pathId(beforeId) : '');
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
    el('deadline-zone').textContent = Intl.DateTimeFormat().resolvedOptions().timeZone;
    el('create').querySelector('[role=alert]').replaceChildren();
    el('create').showModal();
  };
  el('new-goal').onsubmit = event => {
    event.preventDefault();
    const outcome = el('outcome').value.trim();
    const task_ids = selectedTasks();
    if (!outcome || !task_ids?.length) {
      notice('Enter a goal and up to 32 distinct, positive task IDs.', true);
      el(outcome ? 'ids' : 'outcome').focus();
      return;
    }
    const deadline = new Date(el('deadline').value);
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (zone !== el('deadline-zone').textContent) {
      el('deadline-zone').textContent = zone;
      notice('The browser time zone changed. Review the deadline before creating your goal.', true);
      el('deadline').focus();
      return;
    }
    // The Date constructor silently moves a skipped hour past a DST gap.
    const wall = new Date(deadline.getTime() - deadline.getTimezoneOffset() * 60000);
    if (!Number.isFinite(wall.getTime()) ||
        wall.toISOString().slice(0, 16) !== el('deadline').value.slice(0, 16)) {
      notice('Choose a deadline that exists in your local time zone.', true);
      el('deadline').focus();
      return;
    }
    // A repeated time round-trips under both offsets. Check either side of the
    // change without assuming that the clock moves by exactly one hour.
    const repeated = [-1, 1].some(days => {
      const offset = new Date(deadline.getTime() + days * 86400000).getTimezoneOffset();
      return offset !== deadline.getTimezoneOffset() &&
        new Date(wall.getTime() + offset * 60000).getTimezoneOffset() === offset;
    });
    if (repeated) {
      notice('That time occurs twice in your local time zone. Choose a different deadline.', true);
      el('deadline').focus();
      return;
    }
    const body = { outcome, source_request: outcome, task_ids, max_checks: Number(el('checks').value),
      deadline: deadline.toISOString() };
    action(async () => {
      const goal = await api('task-goals', body, true, result => createdGoal(result, body), 201);
      el('create').close();
      el('new-goal').reset();
      el('filter').value = 'all';
      await refresh(goal.goal_id);
      return 'Goal created.';
    });
  };
  el('confirm').onsubmit = event => {
    event.preventDefault();
    if (account && decision && el('decision').open) action(decision);
  };
  document.querySelectorAll('[data-dismiss]').forEach(b => b.onclick = () => b.closest('dialog').close());
  document.querySelectorAll('dialog').forEach(d => d.oncancel = event => { if (busy) event.preventDefault(); });
  window.addEventListener('pagehide', () => clear());
  if (trustedOrigin) {
    el('open').disabled = false;
  } else {
    el('signin').querySelectorAll('input').forEach(n => n.disabled = true);
    notice('Open the secure HTTPS address to sign in.', true);
  }
})();
