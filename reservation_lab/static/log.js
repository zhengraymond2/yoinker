// Refresh activity only: preserve the page, recovery forms and expanded rows.
(() => {
  const list = document.getElementById('log-events');
  const empty = document.getElementById('log-empty');
  const status = document.getElementById('log-refresh-status');
  const fingerprints = new Map();
  const readStorageKey = 'yoinker.log.readEventIds';
  let readIds = new Set();
  try {
    const saved = JSON.parse(localStorage.getItem(readStorageKey));
    if (Array.isArray(saved)) readIds = new Set(saved.filter(id => typeof id === 'string'));
  } catch (_) { /* Keep refreshing when browser storage is unavailable. */ }
  let viewing = document.visibilityState !== 'hidden' && document.hasFocus();
  let pending = false;
  let lastUpdated = null;
  const localDateTime = new Intl.DateTimeFormat(undefined, {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'short'
  });

  function updateUnread(row) {
    const indicator = row.querySelector('.unread-indicator');
    if (readIds.has(row.dataset.eventId)) {
      indicator?.remove();
    } else if (!indicator) {
      const dot = document.createElement('span');
      dot.className = 'unread-indicator';
      dot.setAttribute('role', 'img');
      dot.setAttribute('aria-label', 'Unread activity');
      dot.title = 'Unread activity';
      row.querySelector('.log-meta').prepend(dot);
    }
  }

  function markAllRead() {
    if (!viewing) return;
    viewing = false;
    // Only acknowledge loaded rows, never activity fetched while away.
    // The list is bounded by the API, so stored IDs stay bounded too.
    readIds = new Set([...list.children].map(row => row.dataset.eventId));
    for (const row of list.children) updateUnread(row);
    try {
      localStorage.setItem(readStorageKey, JSON.stringify([...readIds]));
    } catch (_) { /* Read state still works for the current page. */ }
  }

  function eventRow(entry, row) {
    row ||= document.createElement('li');
    const open = new Map([...row.querySelectorAll('details')].map(details => [details.dataset.detailKind || 'event', details.open]));
    row.className = 'log-entry';
    row.dataset.eventId = entry.id;
    const meta = document.createElement('div');
    meta.className = 'log-meta';
    const time = document.createElement('time');
    const date = new Date(entry.created_at * 1000);
    time.textContent = Number.isNaN(date.getTime()) ? 'Unknown time' : date.toISOString().slice(0, 19).replace('T', ' ') + ' UTC';
    const kind = document.createElement('span');
    kind.className = 'event-kind';
    kind.textContent = String(entry.kind || 'event').replaceAll('_', ' ');
    meta.append(time, kind);
    const message = document.createElement('p');
    message.textContent = entry.message || '';
    row.replaceChildren(meta, message);
    if (entry.details && Object.keys(entry.details).length) {
      const details = document.createElement('details');
      details.dataset.detailKind = 'event';
      details.open = open.get('event') || false;
      const summary = document.createElement('summary');
      summary.textContent = 'Event details';
      const pre = document.createElement('pre');
      pre.textContent = JSON.stringify(entry.details, null, 2);
      details.append(summary, pre);
      row.append(details);
    }
    if (['email_queued', 'email_received', 'email_processing_started', 'email_processing_completed', 'email_sent', 'email_delivery_failed', 'email_delivery_unknown'].includes(entry.kind) && entry.email) {
      const details = document.createElement('details');
      details.dataset.detailKind = 'email';
      details.open = open.get('email') || false;
      const summary = document.createElement('summary');
      summary.textContent = 'Email contents';
      details.append(summary);
      for (const [label, value] of [['Direction', entry.email.direction === 'inbound' ? 'Incoming' : 'Outgoing'], ['Status', entry.email.status], ['From', entry.email.from], ['To', entry.email.to], ['Subject', entry.email.subject]]) {
        const line = document.createElement('p');
        const heading = document.createElement('strong');
        heading.textContent = label + ': ';
        line.append(heading, document.createTextNode(value || 'Not recorded'));
        details.append(line);
      }
      const body = document.createElement('pre');
      body.textContent = entry.email.body || '';
      details.append(body);
      row.append(details);
    }
    updateUnread(row);
    return row;
  }

  async function refresh() {
    if (pending) return;
    pending = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 5000);
    try {
      const response = await fetch('/api/log', {cache: 'no-store', credentials: 'same-origin', signal: controller.signal});
      if (!response.ok) throw new Error('Log request failed');
      const data = await response.json();
      if (!Array.isArray(data.events)) throw new Error('Invalid log response');
      const existing = new Map([...list.children].map(row => [row.dataset.eventId, row]));
      const ids = new Set();
      let position = list.firstElementChild;
      for (const entry of data.events) {
        const id = String(entry.id);
        ids.add(id);
        const fingerprint = JSON.stringify(entry);
        let row = existing.get(id);
        if (!row || fingerprints.get(id) !== fingerprint) row = eventRow(entry, row);
        fingerprints.set(id, fingerprint);
        // Unchanged rows stay attached, preserving open details and scroll.
        if (row !== position) list.insertBefore(row, position);
        position = row.nextElementSibling;
      }
      for (const [id, row] of existing) {
        if (!ids.has(id)) { row.remove(); fingerprints.delete(id); }
      }
      empty.hidden = data.events.length !== 0;
      lastUpdated = localDateTime.format(new Date());
      status.textContent = 'Last updated: ' + lastUpdated;
    } catch (_) {
      // Retain the last successful activity; retry without overlapping requests.
      status.textContent = (lastUpdated ? 'Last updated: ' + lastUpdated : 'Waiting for first update') + ' · Refresh unavailable; retrying';
    } finally {
      clearTimeout(timeout);
      pending = false;
    }
  }
  for (const row of list.children) updateUnread(row);
  window.addEventListener('blur', markAllRead);
  window.addEventListener('pagehide', markAllRead);
  window.addEventListener('focus', () => {
    viewing = document.visibilityState !== 'hidden';
    refresh();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') markAllRead();
    else {
      viewing = document.hasFocus();
      refresh();
    }
  });
  refresh();
  setInterval(refresh, 1000);
})();
