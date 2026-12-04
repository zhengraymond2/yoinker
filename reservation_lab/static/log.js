// Refresh activity only: preserve the page, recovery forms and expanded rows.
(() => {
  const list = document.getElementById('log-events');
  const empty = document.getElementById('log-empty');
  const status = document.getElementById('log-refresh-status');
  const fingerprints = new Map();
  let pending = false;

  function eventRow(entry, row) {
    row ||= document.createElement('li');
    const open = row.querySelector('details')?.open || false;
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
      details.open = open;
      const summary = document.createElement('summary');
      summary.textContent = 'Event details';
      const pre = document.createElement('pre');
      pre.textContent = JSON.stringify(entry.details, null, 2);
      details.append(summary, pre);
      row.append(details);
    }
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
      status.textContent = 'Updates every second';
    } catch (_) {
      // Retain the last successful activity; retry without overlapping requests.
      status.textContent = 'Refresh unavailable; retrying every second';
    } finally {
      clearTimeout(timeout);
      pending = false;
    }
  }
  setInterval(refresh, 1000);
})();
