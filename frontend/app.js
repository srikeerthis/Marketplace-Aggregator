'use strict';

// ----- Settings (apiUrl, token, sellerId) ----------

const SETTINGS_KEY = 'moe-settings';

function getSettings() {
  try {
    return JSON.parse(localStorage.getItem(SETTINGS_KEY)) || {};
  } catch {
    return {};
  }
}

function saveSettings(settings) {
  localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
}

function loadSettingsIntoForm() {
  const s = getSettings();
  document.getElementById('api-url').value = s.apiUrl || '';
  document.getElementById('token').value = s.token || '';
  document.getElementById('seller-id').value = s.sellerId || '';
}

// ----- API client ------------------

async function api(path, options = {}) {
  const { apiUrl, token, sellerId } = getSettings();
  if (!apiUrl || !token || !sellerId) {
    throw new Error('Settings not configured. Click ⚙ Settings.');
  }
  const url = `${apiUrl.replace(/\/$/, '')}${path}`;
  const response = await fetch(url, {
    ...options,
    headers: {
      'Authorization': `Bearer ${token}`,
      'X-Seller-Id': sellerId,
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
  });
  const text = await response.text();
  let body;
  try { body = JSON.parse(text); } catch { body = { raw: text }; }
  if (!response.ok) {
    const msg = body.error || body.raw || response.statusText;
    throw new Error(`${response.status}: ${msg}`);
  }
  return body;
}

// ----- Create listing -------------

async function createListing(form) {
  const fd = new FormData(form);
  const dollars = parseFloat(fd.get('price'));
  if (Number.isNaN(dollars) || dollars < 0) throw new Error('Invalid price');
  const priceCents = Math.round(dollars * 100);

  const body = {
    title: fd.get('title').trim(),
    description: (fd.get('description') || '').trim(),
    priceCents,
    clientRequestId: crypto.randomUUID(), 
  };

  return api('/listings', { method: 'POST', body: JSON.stringify(body) });
}

// ----- Render listings + activity -------

function renderListings(listings) {
  const container = document.getElementById('listings');
  const empty = document.getElementById('listings-empty');
  empty.classList.toggle('hidden', listings.length > 0);
  container.innerHTML = listings.map(renderListing).join('');
  // Wire up expand/collapse
  container.querySelectorAll('[data-toggle]').forEach((el) => {
    el.addEventListener('click', () => toggleActivity(el.dataset.toggle));
  });
  document.getElementById('last-refreshed').textContent =
    `Updated ${new Date().toLocaleTimeString()}`;
}

function renderListing(l) {
  const price = (Number(l.priceCents) / 100).toFixed(2);
  const statusColor = {
    'publishing': 'bg-yellow-100 text-yellow-800',
    'published': 'bg-green-100 text-green-800',
    'publish_failed': 'bg-red-100 text-red-800',
  }[l.status] || 'bg-slate-100 text-slate-800';

  return `
    <div class="border rounded">
      <button data-toggle="${escapeAttr(l.listingId)}"
              class="w-full text-left p-3 hover:bg-slate-50 flex justify-between items-start">
        <div>
          <div class="font-medium">${escapeHtml(l.title)}</div>
          <div class="text-xs text-slate-500">$${price} · ${escapeHtml(l.createdAt)}</div>
        </div>
        <span class="text-xs px-2 py-0.5 rounded ${statusColor}">${escapeHtml(l.status)}</span>
      </button>
      <div id="activity-${escapeAttr(l.listingId)}" class="hidden border-t bg-slate-50 p-3">
        <p class="text-xs text-slate-500">Loading activity...</p>
      </div>
    </div>
  `;
}

async function toggleActivity(listingId) {
  const panel = document.getElementById(`activity-${listingId}`);
  if (panel.classList.contains('hidden')) {
    panel.classList.remove('hidden');
    try {
      const data = await api(`/listings/${encodeURIComponent(listingId)}`);
      panel.innerHTML = renderActivity(data.activity || []);
    } catch (err) {
      panel.innerHTML = `<p class="text-xs text-red-600">Error: ${escapeHtml(err.message)}</p>`;
    }
  } else {
    panel.classList.add('hidden');
  }
}

function renderActivity(events) {
  if (events.length === 0) {
    return '<p class="text-xs text-slate-500 italic">No activity yet.</p>';
  }
  return events.map((e) => {
    const summary = activitySummary(e);
    return `
      <div class="text-sm py-1 border-b last:border-0">
        <span class="font-medium">${escapeHtml(e.eventType)}</span>
        <span class="text-slate-500 text-xs ml-2">${escapeHtml(e.occurredAt)}</span>
        <div class="text-slate-700">${summary}</div>
      </div>
    `;
  }).join('');
}

function activitySummary(e) {
  const p = e.payload || {};
  if (e.eventType === 'item_sold') {
    const sale = p.salePriceCents !== undefined ? `$${(Number(p.salePriceCents) / 100).toFixed(2)}` : '';
    return escapeHtml(`Sold to ${p.buyerHandle || 'a buyer'} ${sale}`);
  }
  if (e.eventType === 'new_comment') {
    return `<span class="text-slate-500">${escapeHtml(p.commenterHandle || 'A buyer')}:</span> ${escapeHtml(p.comment || '')}`;
  }
  return `<code class="text-xs">${escapeHtml(JSON.stringify(p))}</code>`;
}

// ----- Polling loop ----------------

async function refreshListings() {
  try {
    const data = await api('/listings');
    renderListings(data.listings || []);
  } catch (err) {
    document.getElementById('last-refreshed').textContent = `Error: ${err.message}`;
  }
}

// ----- Bindings -----------

document.getElementById('settings-btn').addEventListener('click', () => {
  document.getElementById('settings-panel').classList.toggle('hidden');
});
document.getElementById('settings-save').addEventListener('click', () => {
  saveSettings({
    apiUrl: document.getElementById('api-url').value.trim(),
    token: document.getElementById('token').value.trim(),
    sellerId: document.getElementById('seller-id').value.trim(),
  });
  document.getElementById('settings-panel').classList.add('hidden');
  refreshListings();
});

document.getElementById('create-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const status = document.getElementById('create-status');
  const btn = document.getElementById('create-submit');
  btn.disabled = true;
  status.textContent = 'Creating...';
  try {
    await createListing(e.target);
    status.textContent = 'Created. Watch the status badge.';
    e.target.reset();
    refreshListings();
  } catch (err) {
    status.textContent = `Error: ${err.message}`;
  } finally {
    btn.disabled = false;
  }
});

// ----- Helpers --------------

function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]
  ));
}
function escapeAttr(s) { return escapeHtml(s).replace(/[^a-zA-Z0-9_-]/g, '_'); }

// ----- Init -----------------

loadSettingsIntoForm();
refreshListings();
setInterval(refreshListings, 5000);  // poll for status/activity updates