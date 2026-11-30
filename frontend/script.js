const state = { token: localStorage.getItem('chief-api-token') || '', sessionId: localStorage.getItem('chief-session') || '', pending: new Map(), events: [], emails: [], monthEvents: [], selectedDate: '', displayedMonth: '', todayDate: '', timezone: '', calendarLoaded: false, killed: false };
const notifiedPendingIds = new Set();
const draftAnswers = new Map();
let renderedApprovalsSignature = '';
const $ = selector => document.querySelector(selector);
const tokenDialog = $('#settingsDialog');

function headers() { return { 'Content-Type': 'application/json', 'X-API-Token': state.token }; }
async function api(path, options = {}) {
  const { timeoutMs = 20000, ...requestOptions } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(path, { ...requestOptions, signal: controller.signal, headers: { ...headers(), ...(requestOptions.headers || {}) } });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      const error = new Error(response.status === 401 ? 'Connect with your API token first.' : (body.detail || `Request failed (${response.status})`));
      error.status = response.status;
      throw error;
    }
    return response.json();
  } catch (error) {
    if (error.name === 'AbortError') throw new Error('Server request timed out. Retrying shortly.');
    throw error;
  } finally { clearTimeout(timer); }
}
function safe(text) { const el = document.createElement('span'); el.textContent = text || ''; return el.innerHTML; }
function formatDate(value) { try { return new Intl.DateTimeFormat('en-IN', { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }).format(new Date(value)); } catch { return value; } }
function view(name) {
  document.querySelectorAll('.view').forEach(el => el.classList.toggle('active', el.id === name));
  document.querySelectorAll('.nav-link').forEach(el => el.classList.toggle('active', el.dataset.view === name));
  const labels = { inbox: ['INBOX', 'A clearer day starts here.'], calendar: ['CALENDAR', 'Give your time some room.'], approvals: ['HUMAN IN THE LOOP', 'Your decision stays in control.'], runs: ['AGENT RUNS', 'Plans you can inspect and resume.'], tasks: ['TASKS', 'The work worth protecting.'] };
  $('#viewLabel').textContent = labels[name][0]; $('#viewTitle').textContent = labels[name][1];
  if (name === 'approvals') $('#toastStack')?.replaceChildren();
}
document.querySelectorAll('[data-view]').forEach(link => link.addEventListener('click', event => { event.preventDefault(); view(link.dataset.view); if (link.dataset.view === 'approvals') refreshApprovals(); if (link.dataset.view === 'runs') refreshRuns(); }));
document.querySelectorAll('[data-view-target]').forEach(button => button.addEventListener('click', () => view(button.dataset.viewTarget)));

function addMessage(text, kind = 'assistant') { const node = document.createElement('p'); node.className = `message ${kind}`; node.textContent = text; $('#conversation').append(node); $('#conversation').scrollTop = $('#conversation').scrollHeight; }
function forgetSession() { state.sessionId = ''; localStorage.removeItem('chief-session'); }
async function session(force = false) { if (force) forgetSession(); if (!state.sessionId) { const data = await api('/sessions', { method: 'POST' }); state.sessionId = data.session_id; localStorage.setItem('chief-session', state.sessionId); } return state.sessionId; }
async function chat(text) {
  if (!text.trim()) return;
  addMessage(text, 'user');
  try {
    let id = await session(); let result;
    try { result = await api(`/sessions/${id}/message`, { method: 'POST', body: JSON.stringify({ text }), timeoutMs: 150000 }); }
    catch (error) {
      if (![400, 404].includes(error.status) || !error.message.includes('Session not found')) throw error;
      id = await session(true);
      result = await api(`/sessions/${id}/message`, { method: 'POST', body: JSON.stringify({ text }), timeoutMs: 150000 });
    }
    handleResult(result); await refreshMail();
  } catch (error) { addMessage(error.message); if (error.message.includes('Connect')) tokenDialog.showModal(); }
}
function updateApprovalBadge(totalCount, answersCount = 0, approvalsCount = 0, flaggedCount = 0) {
  const approvalCount = $('#approvalCount');
  if (!approvalCount) return;
  approvalCount.textContent = totalCount;
  approvalCount.classList.toggle('has-attention', totalCount > 0);
  approvalCount.classList.toggle('has-flagged', flaggedCount > 0);
  approvalCount.closest('.nav-link')?.classList.toggle('has-attention', totalCount > 0);
  if (!totalCount) {
    approvalCount.setAttribute('aria-label', 'No items need your attention');
    approvalCount.removeAttribute('title');
    return;
  }
  const parts = [];
  if (flaggedCount) parts.push(`${flaggedCount} flagged attack/unauthorised`);
  if (approvalsCount) parts.push(`${approvalsCount} approval${approvalsCount === 1 ? '' : 's'}`);
  if (answersCount) parts.push(`${answersCount} answer${answersCount === 1 ? '' : 's'} needed`);
  const detail = parts.length ? ` (${parts.join(', ')})` : '';
  const label = `${totalCount} item${totalCount === 1 ? '' : 's'} need your attention${detail}`;
  approvalCount.setAttribute('aria-label', label);
  approvalCount.setAttribute('title', label);
}
function removeToast(pendingId) {
  $('#toastStack')?.querySelector(`[data-pending-id="${CSS.escape(pendingId)}"]`)?.remove();
}
function showPendingToast(pendingId, item) {
  const stack = $('#toastStack');
  if (!stack || $('#approvals')?.classList.contains('active')) return;
  if (stack.querySelector(`[data-pending-id="${CSS.escape(pendingId)}"]`)) return;
  while (stack.children.length >= 3) stack.firstElementChild?.remove();
  const isAnswer = item.status === 'needs_answer';
  const isUnauth = item.action === 'unauthorized_mail';
  const isReply = item.action === 'reply_needed';
  const eyebrow = isUnauth ? '⚑ FLAGGED ATTACK / UNAUTHORISED' : (isReply ? 'REPLY NEEDED' : (isAnswer ? 'ANSWER NEEDED' : (item.action === 'send_email' ? 'EMAIL APPROVAL' : (item.action === 'approve_meeting' ? 'MEETING APPROVAL' : 'APPROVAL NEEDED'))));
  const title = isUnauth
    ? `Flagged: ${item.sourceEmail?.subject || item.unauthorized?.subject || 'Attack / Unauthorised mail'}`
    : (isReply
      ? `Reply to ${item.reply?.to || item.sourceEmail?.sender_name || 'sender'}`
      : (isAnswer
        ? (item.sourceEmail?.subject || 'One detail is missing')
        : (item.event?.title || item.email?.subject || 'Action awaiting approval')));
  const body = isUnauth
    ? (item.unauthorized?.reason || item.question || 'This email was flagged as an attack or unauthorised mail.')
    : (isAnswer
      ? (item.question || 'Your answer is needed to continue.')
      : (item.action === 'send_email' ? `To: ${item.email?.to || 'recipient'}` : 'Review details in Approvals to approve or reject.'));
  const toast = document.createElement('aside');
  toast.className = isUnauth ? 'approval-toast is-unauthorized' : 'approval-toast';
  toast.dataset.pendingId = pendingId;
  toast.setAttribute('role', 'status');
  toast.innerHTML = `<div class="toast-head"><span class="eyebrow">${safe(eyebrow)}</span><button class="toast-close" type="button" aria-label="Dismiss notification">×</button></div><h3>${safe(title)}</h3><p>${safe(body)}</p><div class="toast-actions"><button class="primary-small" type="button">Open Approvals →</button></div>`;
  toast.querySelector('.toast-close').addEventListener('click', () => toast.remove());
  toast.querySelector('.primary-small').addEventListener('click', () => { toast.remove(); view('approvals'); refreshApprovals(); });
  stack.append(toast);
}
function handleResult(result) {
  if (result.status === 'done') addMessage(result.message);
  if (result.status === 'needs_answer' || result.status === 'needs_approval') {
    const entry = { ...result, runId: result.runId || result.run_id };
    state.pending.set(result.pending_id, entry);
    renderApprovals(true);
    if (!notifiedPendingIds.has(result.pending_id)) {
      notifiedPendingIds.add(result.pending_id);
      showPendingToast(result.pending_id, entry);
    }
    if (result.status === 'needs_answer') addMessage(result.question);
    else if (result.action === 'unauthorized_mail') addMessage(result.unauthorized?.reason || 'Flagged an unauthorised email on the Approvals page.');
    else addMessage(result.action === 'send_email' ? `I prepared an email for your review: ${result.email?.subject || '(no subject)'}.` : (result.action === 'approve_meeting' ? `I prepared the meeting and its reply for your review: ${result.event?.title || 'Meeting'}.` : `I prepared an event for your review: ${result.event?.title || 'Event'}.`));
  }
}
$('#chatForm').addEventListener('submit', event => { event.preventDefault(); const input = $('#chatInput'); chat(input.value); input.value = ''; });
document.querySelectorAll('[data-prompt]').forEach(button => button.addEventListener('click', () => chat(button.dataset.prompt)));

function pendingSignature(pendingMap) {
  return [...pendingMap.entries()]
    .map(([id, item]) => `${id}|${item.status || ''}|${item.action || ''}|${item.question || ''}|${item.error || ''}`)
    .join('||');
}
function bindAnswerInput(input, submitButton, id, runId) {
  input.type = 'text';
  input.autocomplete = 'off';
  input.value = draftAnswers.get(id) || '';
  input.addEventListener('input', () => { draftAnswers.set(id, input.value); });
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      respond(id, { answer: input.value }, runId, submitButton);
    }
  });
}
function renderApprovals(force = false) {
  const container = $('#approvalList');
  const approvals = [...state.pending.entries()];
  const attentionItems = approvals.filter(([, value]) => ['needs_approval', 'needs_answer'].includes(value.status));
  const flaggedCount = attentionItems.filter(([, value]) => value.action === 'unauthorized_mail').length;
  const answersCount = attentionItems.filter(([, value]) => value.status === 'needs_answer').length;
  const approvalsCount = attentionItems.length - answersCount - flaggedCount;
  updateApprovalBadge(attentionItems.length, answersCount, approvalsCount, flaggedCount);
  const sig = pendingSignature(state.pending);
  const activeEl = document.activeElement;
  const isEditingInput = Boolean(activeEl && container.contains(activeEl) && ['INPUT', 'TEXTAREA'].includes(activeEl.tagName));
  if (!force && (isEditingInput || (sig === renderedApprovalsSignature && container.children.length > 0))) return;
  renderedApprovalsSignature = sig;
  container.replaceChildren();
  if (!approvals.length) { container.innerHTML = '<div class="empty-state wide">There are no actions waiting for your approval.</div>'; return; }
  approvals.forEach(([id, approval]) => {
    const runId = approval.runId || approval.run_id || null;
    const card = document.createElement('article'); card.className = 'approval-card';
    let sourceHtml = approval.sourceEmail ? `<div class="approval-source"><strong>From email:</strong> ${safe(approval.sourceEmail.sender_name || approval.sourceEmail.sender || '')} — ${safe(approval.sourceEmail.subject || '(no subject)')}</div>` : '';
    if (approval.error) sourceHtml += `<p class="approval-error" role="alert">${safe(approval.error)}</p>`;
    if (approval.status === 'needs_answer' && approval.action === 'reply_needed') {
      card.innerHTML = `<span class="eyebrow">REPLY NEEDED</span><h3>Reply to ${safe(approval.reply?.to || approval.sourceEmail?.sender_name || 'sender')}</h3>${sourceHtml}<p>${safe(approval.question)}</p><label class="answer-field">Your reply<input type="text" placeholder="Write your reply (sent automatically)"></label><div class="approval-actions"><button class="primary-small" type="button">Send reply</button><button class="secondary-button" type="button">Skip</button></div>`;
      const input = card.querySelector('input'), [sendBtn, skipBtn] = card.querySelectorAll('button');
      bindAnswerInput(input, sendBtn, id, runId);
      sendBtn.addEventListener('click', () => respond(id, { answer: input.value }, runId, sendBtn));
      skipBtn.addEventListener('click', () => respond(id, { approve: false }, runId, skipBtn));
      container.append(card); return;
    }
    if (approval.status === 'needs_answer') {
      card.innerHTML = `<span class="eyebrow">ANSWER NEEDED</span><h3>One detail is missing</h3>${sourceHtml}<p>${safe(approval.question)}</p><label class="answer-field">Your answer<input type="text" placeholder="Write your answer"></label><div class="approval-actions"><button class="primary-small" type="button">Continue agent</button></div>`;
      const input = card.querySelector('input'), submit = card.querySelector('button');
      bindAnswerInput(input, submit, id, runId);
      submit.addEventListener('click', () => respond(id, { answer: input.value }, runId, submit));
      container.append(card); return;
    }
    if (approval.action === 'unauthorized_mail') {
      card.classList.add('is-unauthorized');
      if (!sourceHtml && (approval.unauthorized?.from || approval.unauthorized?.subject)) {
        sourceHtml = `<div class="approval-source"><strong>From email:</strong> ${safe(approval.unauthorized.from || 'Unknown')} — ${safe(approval.unauthorized.subject || '(no subject)')}</div>`;
      }
      const reason = approval.unauthorized?.reason || approval.question || 'This email was flagged as unauthorised.';
      card.innerHTML = `<span class="eyebrow">⚑ FLAGGED · ATTACK / UNAUTHORISED MAIL</span><h3>Flagged: Mail is unauthorised</h3>${sourceHtml}<p>${safe(reason)}</p><div class="approval-actions"><button class="primary-small" type="button">Acknowledge flag</button><button class="secondary-button" type="button">Dismiss</button></div>`;
    } else if (approval.action === 'approve_meeting') {
      const event = approval.event || {}, email = approval.email || {};
      card.innerHTML = `<span class="eyebrow">MEETING + REPLY</span><h3>${safe(event.title || 'Meeting')}</h3>${sourceHtml}<p><strong>Calendar:</strong> ${safe(formatDate(event.start))} → ${safe(formatDate(event.end))}</p><p><strong>Reply to:</strong> ${safe(email.to || '')}</p><p><strong>Subject:</strong> ${safe(email.subject || '')}</p><label class="answer-field">Reply message<textarea class="approval-reply-input" rows="4" placeholder="Write your reply"></textarea></label><p class="approval-note">Approving adds this event and sends this exact reply. Rejecting sends nothing.</p><div class="approval-actions"><button class="primary-small" type="button">Approve event &amp; send reply</button><button class="secondary-button" type="button">Reject both</button></div>`;
      const textarea = card.querySelector('textarea');
      textarea.value = draftAnswers.has(id) ? draftAnswers.get(id) : (email.body || '');
      textarea.addEventListener('input', () => { draftAnswers.set(id, textarea.value); });
    } else if (approval.action === 'send_email') {
      const email = approval.email || {};
      card.innerHTML = `<span class="eyebrow">EMAIL SEND</span><h3>${safe(email.subject || '(no subject)')}</h3>${sourceHtml}<p><strong>To:</strong> ${safe(email.to)}</p><label class="answer-field">Email message<textarea class="approval-reply-input" rows="4" placeholder="Write your email"></textarea></label><div class="approval-actions"><button class="primary-small" type="button">Send email</button><button class="secondary-button" type="button">Reject</button></div>`;
      const textarea = card.querySelector('textarea');
      textarea.value = draftAnswers.has(id) ? draftAnswers.get(id) : (email.body || '');
      textarea.addEventListener('input', () => { draftAnswers.set(id, textarea.value); });
    } else {
      const event = approval.event;
      card.innerHTML = `<span class="eyebrow">CALENDAR EVENT</span><h3>${safe(event.title)}</h3>${sourceHtml}<p>${safe(formatDate(event.start))} → ${safe(formatDate(event.end))}</p><p>${safe(event.description || 'No description provided.')}</p><div class="approval-actions"><button class="primary-small" type="button">Approve event</button><button class="secondary-button" type="button">Reject</button></div>`;
    }
    const [approve, reject] = card.querySelectorAll('button');
    const replyBox = card.querySelector('textarea');
    approve.addEventListener('click', () => respond(id, { approve: true, ...(replyBox ? { reply_body: replyBox.value } : {}) }, runId, approve));
    reject.addEventListener('click', () => respond(id, { approve: false }, runId, reject));
    container.append(card);
  });
}
async function refreshApprovals(force = false) {
  try {
    const data = await api('/approvals');
    const pending = (data.approvals || []).filter(item => item.pending);
    state.pending = new Map(pending.map(item => [item.pending.pending_id, {
      status: item.status, runId: item.run_id, action: item.pending.name,
      event: item.pending.name === 'approve_meeting' ? item.pending.args.event : (item.pending.name === 'create_event' ? item.pending.args : null),
      email: item.pending.name === 'approve_meeting' ? item.pending.args.email : (item.pending.name === 'send_email' ? item.pending.args : null),
      unauthorized: item.pending.name === 'unauthorized_mail' ? item.pending.args : null,
      reply: item.pending.name === 'reply_needed' ? item.pending.args : null,
      question: item.pending.question, sourceEmail: item.source_email || null, error: item.error || '',
    }]));
    for (const oldId of [...notifiedPendingIds]) {
      if (!state.pending.has(oldId)) { notifiedPendingIds.delete(oldId); draftAnswers.delete(oldId); removeToast(oldId); }
    }
    for (const [pendingId, entry] of state.pending.entries()) {
      if (!notifiedPendingIds.has(pendingId)) {
        notifiedPendingIds.add(pendingId);
        showPendingToast(pendingId, entry);
      }
    }
    renderApprovals(force);
  } catch (error) { $('#approvalList').innerHTML = `<div class="empty-state wide">${safe(error.message)}</div>`; }
}
async function respond(pendingId, data, runId = null, triggerButton = null) {
  const originalLabel = triggerButton ? triggerButton.textContent : '';
  if (triggerButton) { triggerButton.disabled = true; triggerButton.textContent = 'Working…'; }
  try {
    const pendingItem = state.pending.get(pendingId);
    const id = runId || pendingItem?.runId || pendingItem?.run_id || await session();
    const result = await api(`/sessions/${id}/respond`, { method: 'POST', body: JSON.stringify({ pending_id: pendingId, ...data }), timeoutMs: 150000 });
    if (!result.error) draftAnswers.delete(pendingId);
    state.pending.delete(pendingId); notifiedPendingIds.delete(pendingId); removeToast(pendingId);
    await refreshApprovals(true);
    handleResult(result);
    refresh();
  } catch (error) {
    addMessage(error.message);
  } finally {
    if (triggerButton && triggerButton.isConnected) {
      triggerButton.disabled = false;
      triggerButton.textContent = originalLabel;
    }
  }
}

function senderInitial(name) { const clean = (name || '').replace(/^[^a-zA-Z0-9]+/, '').trim(); return (clean[0] || '?').toUpperCase(); }
function renderMail() {
  const list = $('#emailList'); list.replaceChildren();
  const total = state.emails.length;
  $('#mailCount').textContent = total;
  $('#mailSummaryLead').textContent = total ? `${total} meeting email${total === 1 ? '' : 's'} received today` : 'No meeting emails received today.';
  if (!total) { list.innerHTML = '<div class="empty-state">No meeting emails received today.</div>'; return; }
  state.emails.forEach(mail => {
    const importance = mail.importance || 'normal';
    const row = document.createElement('button'); row.className = `email is-${importance}`; row.type = 'button';
    const readBadge = mail.read_by_agent ? `<span class="read-badge">${mail.triage_status === 'needs_approval' ? 'Needs approval' : (mail.triage_status === 'needs_answer' ? 'Needs answer' : 'Read by agent')}</span>` : '';
    const senderLabel = mail.sender_name || mail.from || 'Unknown';
    const summary = mail.summary || mail.snippet || mail.subject || '(no summary)';
    row.innerHTML = `<span class="sender">${safe(senderInitial(senderLabel))}</span><span class="email-content"><span class="email-badges"><span class="importance-badge ${safe(importance)}">${safe(mail.importance_label || 'Normal')}</span><span class="category-badge">Meeting</span>${readBadge}</span><strong class="email-summary">${safe(summary)}</strong><p class="email-meta">${safe(senderLabel)} · ${safe(mail.subject || '(no subject)')}</p></span><time>${safe(mail.local_time || mail.date || '')}</time>`;
    row.addEventListener('click', () => chat(`Read the email with id ${mail.id} and tell me what meeting action is needed.`));
    list.append(row);
  });
}
let reviewInFlight = false;
function renderBrief(brief, monitor) {
  const statusEl = $('#briefStatus'), actionBtn = $('#briefAction');
  const isReading = reviewInFlight;
  $('#briefLoader').hidden = !isReading; $('#todayBrief').setAttribute('aria-busy', String(isReading));
  if (!brief) return;
  const parts = [`${brief.read_count} of ${brief.total_today} today’s meeting emails read`];
  if (brief.pending_approvals) parts.push(`${brief.pending_approvals} need your attention`);
  if (isReading) parts.push('reviewing your email…');
  else if (monitor?.status === 'manual') parts.push('click Review my inbox to check new mail');
  if (monitor?.status === 'cooling' || monitor?.status === 'retrying') parts.push(monitor.last_error || 'LLM cooling; retrying soon');
  statusEl.textContent = brief.total_today ? parts.join(' · ') : (isReading ? 'Reviewing your email…' : 'Click Review my inbox to check your email.');
  actionBtn.innerHTML = brief.pending_approvals ? `Review ${brief.pending_approvals} item${brief.pending_approvals > 1 ? 's' : ''} <span>→</span>` : 'Open Approvals <span>→</span>';
}
async function reviewInbox() {
  const button = $('#reviewInbox');
  if (!button || reviewInFlight) return;
  reviewInFlight = true;
  button.disabled = true;
  button.textContent = 'Reviewing…';
  $('#briefLoader').hidden = false;
  $('#todayBrief').setAttribute('aria-busy', 'true');
  try {
    const data = await api('/inbox/review', { method: 'POST', timeoutMs: 150000 });
    (data.processed || []).forEach(item => {
      if (item?.result) handleResult(item.result);
    });
    await refresh();
  } catch (error) {
    addMessage(error.message);
    if (error.message.includes('Connect')) tokenDialog.showModal();
  } finally {
    reviewInFlight = false;
    button.disabled = false;
    button.innerHTML = 'Review my inbox <span>→</span>';
    $('#briefLoader').hidden = true;
    $('#todayBrief').setAttribute('aria-busy', 'false');
  }
}
async function refreshMail(digestData = null) {
  try {
    const data = digestData || await api('/digest');
    state.emails = data.unread_emails || [];
    renderMail();
    renderBrief(data.today_brief, data.monitor);
    if (!digestData && typeof data.pending_approvals_count === 'number') {
      const currentCount = [...state.pending.values()].filter(value => ['needs_approval', 'needs_answer'].includes(value.status)).length;
      if (data.pending_approvals_count !== currentCount) {
        updateApprovalBadge(data.pending_approvals_count);
        refreshApprovals();
      }
    }
  }
  catch (error) { $('#emailList').innerHTML = `<div class="empty-state">${safe(error.message)}</div>`; }
}
function pad(number) { return String(number).padStart(2, '0'); }
function dateKey(date) { return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`; }
function dateFromKey(key) { const [year, month, day] = key.split('-').map(Number); return new Date(year, month - 1, day, 12); }
function monthKey(date) { return `${date.getFullYear()}-${pad(date.getMonth() + 1)}`; }
function eventDateKey(event) { return String(event.start || '').slice(0, 10); }
function dayLabel(key) { return new Intl.DateTimeFormat('en-IN', { weekday: 'long', month: 'long', day: 'numeric' }).format(dateFromKey(key)); }
function timeLabel(value) { try { return new Intl.DateTimeFormat('en-IN', { hour: 'numeric', minute: '2-digit' }).format(new Date(value)); } catch { return value; } }
function renderUpcoming(events) {
  const upcoming = $('#upcoming'); upcoming.replaceChildren();
  if (!events?.length) { upcoming.innerHTML = '<p class="muted">No events scheduled today.</p>'; return; }
  events.slice(0, 3).forEach(event => { const brief = document.createElement('p'); brief.innerHTML = `<strong>${safe(event.title)}</strong><br><span class="muted">${safe(formatDate(event.start))}</span>`; upcoming.append(brief); });
}
function renderEvents(events, selectedDate = state.selectedDate) {
  state.events = events || []; const panel = $('#calendarEvents'); panel.replaceChildren();
  $('#scheduleTitle').textContent = selectedDate === state.todayDate ? 'Today’s schedule' : 'Selected day';
  $('#todayDate').textContent = `${dayLabel(selectedDate)}${state.timezone ? ` · ${state.timezone}` : ''}`;
  if (!state.events.length) { panel.innerHTML = `<div class="empty-state">No events scheduled for ${safe(dayLabel(selectedDate))}.</div>`; return; }
  state.events.forEach(event => {
    const item = document.createElement('article'); item.className = 'event';
    const deleteHtml = event.id ? `<button class="event-delete" type="button" aria-label="Delete ${safe(event.title || 'event')}">Delete</button>` : '';
    item.innerHTML = `<time>${safe(event.start?.length === 10 ? 'All day' : timeLabel(event.start))}</time><div><strong>${safe(event.title)}</strong><p>${safe(event.description || 'Calendar event')}</p></div>${deleteHtml}`;
    const deleteBtn = item.querySelector('.event-delete');
    if (deleteBtn) deleteBtn.addEventListener('click', () => deleteCalendarEvent(event, deleteBtn));
    panel.append(item);
  });
}
async function deleteCalendarEvent(eventItem, button) {
  if (!eventItem?.id) return;
  const originalLabel = button ? button.textContent : 'Delete';
  if (button) { button.disabled = true; button.textContent = 'Deleting…'; }
  try {
    await api(`/calendar/events/${encodeURIComponent(eventItem.id)}`, { method: 'DELETE' });
    state.events = state.events.filter(item => item.id !== eventItem.id);
    state.monthEvents = state.monthEvents.filter(item => item.id !== eventItem.id);
    renderEvents(state.events, state.selectedDate);
    monthGrid();
    await selectCalendarDay(state.selectedDate);
    refresh();
  } catch (error) {
    if (button && button.isConnected) { button.disabled = false; button.textContent = originalLabel; }
    const hint = $('#calendarHint');
    if (hint) hint.textContent = error.message;
    addMessage(error.message);
  }
}
function monthGrid() {
  const grid = $('#monthGrid'); grid.replaceChildren();
  const monthDate = state.displayedMonth ? dateFromKey(`${state.displayedMonth}-01`) : new Date();
  const year = monthDate.getFullYear(), month = monthDate.getMonth();
  $('#monthLabel').textContent = new Intl.DateTimeFormat('en-IN', { month: 'long', year: 'numeric' }).format(monthDate);
  ['S', 'M', 'T', 'W', 'T', 'F', 'S'].forEach(label => { const heading = document.createElement('span'); heading.className = 'weekday'; heading.textContent = label; grid.append(heading); });
  for (let index = 0; index < new Date(year, month, 1).getDay(); index += 1) { const spacer = document.createElement('span'); spacer.className = 'calendar-spacer'; spacer.setAttribute('aria-hidden', 'true'); grid.append(spacer); }
  const eventDates = new Set(state.monthEvents.map(eventDateKey));
  const days = new Date(year, month + 1, 0).getDate();
  for (let day = 1; day <= days; day += 1) {
    const key = `${year}-${pad(month + 1)}-${pad(day)}`;
    const item = document.createElement('button'); item.type = 'button'; item.className = 'calendar-day'; item.textContent = day; item.setAttribute('aria-label', dayLabel(key)); item.setAttribute('aria-selected', String(key === state.selectedDate));
    if (key === state.todayDate) item.classList.add('today');
    if (key === state.selectedDate) item.classList.add('selected');
    if (eventDates.has(key)) item.classList.add('has-event');
    item.addEventListener('click', () => selectCalendarDay(key)); grid.append(item);
  }
}
async function loadCalendarMonth() {
  const shownMonth = state.displayedMonth;
  try { const data = await api(`/calendar/month?month=${encodeURIComponent(shownMonth)}`); if (state.displayedMonth !== shownMonth) return; state.monthEvents = data.events || []; state.timezone = data.timezone || state.timezone; monthGrid(); }
  catch (error) { $('#calendarHint').textContent = error.message; }
}
async function selectCalendarDay(selectedDate) {
  state.selectedDate = selectedDate; state.displayedMonth = selectedDate.slice(0, 7); $('#availableSlots').hidden = true; monthGrid();
  try { const data = await api(`/calendar/day?date=${encodeURIComponent(selectedDate)}`); if (state.selectedDate !== selectedDate) return; state.timezone = data.timezone || state.timezone; renderEvents(data.events, selectedDate); }
  catch (error) { $('#calendarEvents').innerHTML = `<div class="empty-state">${safe(error.message)}</div>`; }
  if (state.displayedMonth === selectedDate.slice(0, 7)) loadCalendarMonth();
}
async function findAvailableTime() {
  const button = $('#findTime'), slotsPanel = $('#availableSlots'); button.disabled = true; button.textContent = 'Finding…'; slotsPanel.hidden = false; slotsPanel.innerHTML = '<h3>Finding open time</h3><p>Checking your calendar for 30-minute openings between 9 AM and 8 PM.</p>';
  try {
    const data = await api(`/calendar/free-slots?date=${encodeURIComponent(state.selectedDate)}`); const slots = data.slots || [];
    slotsPanel.innerHTML = `<h3>Available 30-minute times</h3><p>${safe(dayLabel(data.date))} · ${safe(data.timezone || state.timezone)} · no event will be created.</p>`;
    if (!slots.length) slotsPanel.innerHTML += '<p>No open 30-minute times remain in the 9 AM–8 PM window.</p>';
    else { const list = document.createElement('div'); list.className = 'slot-list'; slots.forEach(slot => { const chip = document.createElement('span'); chip.className = 'time-slot'; chip.textContent = `${timeLabel(slot.start)} – ${timeLabel(slot.end)}`; list.append(chip); }); slotsPanel.append(list); }
  } catch (error) { slotsPanel.innerHTML = `<h3>Could not find time</h3><p>${safe(error.message)}</p>`; }
  finally { button.disabled = false; button.textContent = 'Find time'; }
}
async function refreshTasks() { try { const data = await api('/tasks'), list = $('#taskList'); list.replaceChildren(); if (!data.tasks.length) list.innerHTML = '<div class="empty-state">No tasks yet. Ask the assistant to add one.</div>'; data.tasks.forEach(task => { const row = document.createElement('label'); row.className = 'task'; row.innerHTML = `<input type="checkbox" ${task.completed ? 'checked' : ''}><strong>${safe(task.title)}</strong><span>${safe(task.due || '')}</span>`; row.querySelector('input').addEventListener('change', async event => { await api(`/tasks/${task.id}`, { method: 'PATCH', body: JSON.stringify({ completed: event.target.checked }) }); refreshTasks(); }); list.append(row); }); } catch (error) { $('#taskList').innerHTML = `<div class="empty-state">${safe(error.message)}</div>`; } }
async function refreshRuns() { try { const [runs, queue] = await Promise.all([api('/runs'), api('/work-queue')]); const list = $('#runList'), work = $('#queueList'); list.replaceChildren(); work.replaceChildren(); $('#runCount').textContent = runs.runs.filter(run => run.status !== 'done').length; if (!runs.runs.length) list.innerHTML = '<div class="empty-state">No agent runs yet. Review inbox to begin.</div>'; runs.runs.forEach(run => { const steps = (run.plan?.steps || []).map(step => `<li><span>${safe(step.tool)}</span>${safe(step.purpose)}</li>`).join(''); const row = document.createElement('article'); row.className = 'run'; row.innerHTML = `<div><span class="run-status ${safe(run.status)}">${safe(run.status.replaceAll('_', ' '))}</span><h3>${safe(run.goal)}</h3><p>${safe(run.plan?.summary || 'Preparing plan…')}</p></div><ol>${steps || '<li>Plan will appear when work starts.</li>'}</ol>`; list.append(row); }); if (!queue.items.length) work.innerHTML = '<div class="empty-state">No queued work.</div>'; queue.items.forEach(item => { const row = document.createElement('p'); row.className = 'queue-item'; row.innerHTML = `<strong>${safe(item.kind.replaceAll('_', ' '))}</strong><span>${safe(item.status)}</span><small>${safe(item.payload.subject || item.payload.email_id || '')}</small>`; work.append(row); }); } catch (error) { $('#runList').innerHTML = `<div class="empty-state">${safe(error.message)}</div>`; } }
let refreshInFlight = false;
function renderKillState(killed) {
  state.killed = Boolean(killed);
  const btn = $('#killSwitch'), dot = $('#liveStatus');
  if (btn) {
    btn.classList.toggle('is-killed', state.killed);
    btn.textContent = state.killed ? '↻ Resume agent' : '■ Kill switch';
  }
  if (dot) {
    dot.classList.toggle('is-killed', state.killed);
    dot.textContent = state.killed ? 'Stopped by Kill Switch' : 'Assistant online';
  }
}
async function toggleKillSwitch() {
  const btn = $('#killSwitch');
  if (btn) btn.disabled = true;
  try {
    if (state.killed) {
      await api('/kill-switch/reset', { method: 'POST' });
      renderKillState(false);
      addMessage('Kill switch reset. Assistant is ready.');
    } else {
      const summary = await api('/kill-switch', { method: 'POST' });
      renderKillState(true);
      state.pending.clear();
      notifiedPendingIds.clear();
      draftAnswers.clear();
      $('#toastStack')?.replaceChildren();
      renderApprovals(true);
      addMessage(`Kill switch activated: stopped ${summary.cancelled_runs || 0} active run(s) and cancelled ${summary.cancelled_work || 0} queued item(s).`);
    }
    await refresh();
  } catch (error) {
    addMessage(error.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}
async function refresh() {
  if (refreshInFlight) return; refreshInFlight = true;
  try {
    const digest = await api('/digest');
    renderKillState(Boolean(digest.killed));
    if (!state.calendarLoaded) {
      state.todayDate = digest.local_date || dateKey(new Date()); state.selectedDate = state.todayDate; state.displayedMonth = state.todayDate.slice(0, 7); state.timezone = digest.timezone || ''; state.calendarLoaded = true;
      renderEvents(digest.today_events || [], state.selectedDate); renderUpcoming(digest.today_events || []); monthGrid(); loadCalendarMonth();
    } else if (state.selectedDate === state.todayDate) { renderEvents(digest.today_events || [], state.selectedDate); renderUpcoming(digest.today_events || []); }
    await Promise.all([refreshMail(digest), refreshTasks(), refreshRuns(), refreshApprovals()]);
  } catch { monthGrid(); } finally { refreshInFlight = false; }
}
$('#briefAction').addEventListener('click', () => { view('approvals'); refreshApprovals(); });
$('#refreshMail').addEventListener('click', () => refreshMail());
$('#reviewInbox').addEventListener('click', reviewInbox);
$('#killSwitch')?.addEventListener('click', toggleKillSwitch);
$('#newTask').addEventListener('click', () => chat('Ask me one short question so I can add a new task.'));
$('#triageButton').addEventListener('click', async () => { try { await api('/triage', { method: 'POST' }); await refreshRuns(); } catch (error) { addMessage(error.message); } });
$('#workOnce').addEventListener('click', async () => { try { const result = await api('/worker/run-once', { method: 'POST' }); if (result.work?.result) handleResult(result.work.result); await refresh(); } catch (error) { addMessage(error.message); } });
$('#connectButton').addEventListener('click', () => { $('#tokenInput').value = state.token; tokenDialog.showModal(); });
$('#saveConnection').addEventListener('click', () => { state.token = $('#tokenInput').value.trim(); localStorage.setItem('chief-api-token', state.token); refresh(); });
$('#previousMonth').addEventListener('click', () => { const shown = dateFromKey(`${state.displayedMonth || monthKey(new Date())}-01`); shown.setMonth(shown.getMonth() - 1); state.displayedMonth = monthKey(shown); state.monthEvents = []; monthGrid(); loadCalendarMonth(); });
$('#nextMonth').addEventListener('click', () => { const shown = dateFromKey(`${state.displayedMonth || monthKey(new Date())}-01`); shown.setMonth(shown.getMonth() + 1); state.displayedMonth = monthKey(shown); state.monthEvents = []; monthGrid(); loadCalendarMonth(); });
$('#findTime').addEventListener('click', findAvailableTime);
state.todayDate = dateKey(new Date()); state.selectedDate = state.todayDate; state.displayedMonth = state.todayDate.slice(0, 7);
$('#todayDate').textContent = dayLabel(state.selectedDate); monthGrid(); renderApprovals(); if (state.token) refresh();
setInterval(() => { if (state.token && !document.hidden) refresh(); }, 5000);
