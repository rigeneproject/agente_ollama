'use strict';
/* Sezione Modelli online: chiavi API dei provider e scelta dei modelli da mostrare nei menu. */

const MO = { providers: [], open: new Set(), filter: {}, busy: '' };

PAGES.online = {
  own: true, title: 'Modelli online', add: '↻ Aggiorna elenchi', load: loadProviders,
  form: () => { refreshAllProviders(); return ''; },
  note: 'Collega un servizio con la sua chiave API per usarne i modelli nella chat, nei dot, negli sciami e nelle attività pianificate, accanto a quelli locali di Ollama. Le chiavi restano salvate solo su questo computer. L\'uso dei modelli online si paga al servizio scelto, e i messaggi e i file che l\'agente legge vengono inviati a quel servizio.',
};

async function loadProviders() {
  MO.providers = (await api('/api/providers')).providers;
  renderProviders();
}

async function providerCall(path, body, id) {
  $('pageError').hidden = true;
  MO.busy = id || '';
  renderProviders();
  try {
    MO.providers = (await api(path, body)).providers;
  } catch (e) { pageError(e); }
  MO.busy = '';
  renderProviders();
  loadModels();      // i menu dei modelli di tutte le sezioni leggono da qui
}

async function refreshAllProviders() {
  for (const p of MO.providers.filter(p => p.connected)) await providerCall('/api/providers/refresh', { id: p.id }, p.id);
}

function providerCard(p) {
  const busy = MO.busy === p.id;
  const state = busy ? '<span class="chip">attendi…</span>'
    : p.connected ? (p.error ? '<span class="chip err">errore</span>' : `<span class="chip ok">collegato · ${p.enabled.length} modelli attivi</span>`)
    : '<span class="chip">non collegato</span>';
  const open = MO.open.has(p.id) || (p.connected && !!p.error);
  const filter = (MO.filter[p.id] || '').toLowerCase();
  const shown = p.models.filter(m => !filter || (m.id + ' ' + (m.name || '')).toLowerCase().includes(filter));
  const keyHelp = p.id === 'anthropic'
    ? 'Lascia vuoto per usare le credenziali già presenti su questo computer (variabile ANTHROPIC_API_KEY).'
    : p.id === 'custom' ? 'Facoltativa, se il servizio non la richiede.' : '';
  let body = `<form class="form prov-form" data-id="${p.id}">
      <label>Chiave API${p.has_key ? ` <span class="hint">(${esc(p.key_hint)}: scrivi una nuova chiave solo per sostituirla)</span>` : ''}
        <input type="password" name="key" autocomplete="off" spellcheck="false" placeholder="${p.has_key ? '••••••••' : 'Incolla qui la chiave'}"></label>
      ${keyHelp ? `<p class="hint">${keyHelp}</p>` : ''}
      ${p.kind === 'openai' ? `<label>Indirizzo del servizio <input type="text" name="base_url" value="${esc(p.base_url)}" placeholder="https://esempio.com/v1" spellcheck="false"></label>` : ''}
      <div class="actions"><button type="submit" class="btn primary"${busy ? ' disabled' : ''}>${p.connected ? 'Salva e aggiorna' : 'Collega'}</button>
      ${p.connected ? '<button type="button" class="btn danger" data-act="disconnect">Scollega</button>' : ''}
      ${p.keys_url ? `<a class="hint" href="${esc(p.keys_url)}" target="_blank" rel="noopener noreferrer">Dove trovo la chiave?</a>` : ''}</div>
    </form>`;
  if (p.connected && p.error) body += `<div class="form-error">${esc(p.error)}</div>`;
  if (p.connected) {
    body += `<div class="prov-models"><div class="prov-tools">
        <strong>Modelli da mostrare nei menu</strong>
        ${p.models.length > 12 ? `<input type="text" class="prov-filter" data-id="${p.id}" value="${esc(MO.filter[p.id] || '')}" placeholder="Filtra…" aria-label="Filtra i modelli">` : ''}
        <button type="button" class="btn" data-act="all">Tutti</button><button type="button" class="btn" data-act="none">Nessuno</button></div>
      <div class="prov-list">${shown.map(m => `<label class="check"><input type="checkbox" data-model="${esc(m.id)}"${p.enabled.includes(m.id) ? ' checked' : ''}><span>${esc(m.name && m.name !== m.id ? m.name : m.id)}${m.name && m.name !== m.id ? `<small>${esc(m.id)}</small>` : ''}</span></label>`).join('') || '<p class="hint">Nessun modello in elenco.</p>'}</div>
      <form class="folder-add prov-add" data-id="${p.id}"><input type="text" name="add" placeholder="Aggiungi a mano l'identificativo di un modello" spellcheck="false"><button class="btn" type="submit">Aggiungi</button></form></div>`;
  }
  return `<div class="card prov" data-id="${p.id}">
    <div class="card-head"><div class="grow"><h3>${esc(p.label)}</h3></div>
    <div class="actions">${state}<button type="button" class="btn" data-act="open">${open ? 'Chiudi' : (p.connected ? 'Gestisci' : 'Collega')}</button></div></div>
    ${open ? body : ''}</div>`;
}

function renderProviders() {
  if (P.view !== 'online' || !$('pageList')) return;
  const focus = document.activeElement, keep = focus && focus.classList.contains('prov-filter') ? focus.dataset.id : null;
  $('pageList').innerHTML = MO.providers.map(providerCard).join('');
  if (keep) { const el = document.querySelector(`.prov-filter[data-id="${keep}"]`); if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); } }
}

$('pageBody').addEventListener('click', e => {
  if (P.view !== 'online') return;
  const btn = e.target.closest('button[data-act]'), card = e.target.closest('.prov');
  if (!btn || !card) return;
  const id = card.dataset.id, p = MO.providers.find(x => x.id === id), act = btn.dataset.act;
  if (act === 'open') { MO.open.has(id) ? MO.open.delete(id) : MO.open.add(id); renderProviders(); }
  else if (act === 'disconnect') {
    if (confirm(`Scollegare ${p.label}? La chiave salvata viene cancellata e i suoi modelli spariscono dai menu.`)) { MO.open.delete(id); providerCall('/api/providers/delete', { id }, id); }
  } else if (act === 'all' || act === 'none') {
    providerCall('/api/providers/models', { id, enabled: act === 'all' ? p.models.map(m => m.id) : [] }, '');
  }
});

$('pageBody').addEventListener('change', e => {
  if (P.view !== 'online' || !e.target.dataset.model) return;
  const id = e.target.closest('.prov').dataset.id, p = MO.providers.find(x => x.id === id);
  const set = new Set(p.enabled);
  e.target.checked ? set.add(e.target.dataset.model) : set.delete(e.target.dataset.model);
  providerCall('/api/providers/models', { id, enabled: [...set] }, '');
});

$('pageBody').addEventListener('input', e => {
  if (P.view !== 'online' || !e.target.classList.contains('prov-filter')) return;
  MO.filter[e.target.dataset.id] = e.target.value;
  renderProviders();
});

$('pageBody').addEventListener('submit', e => {
  if (P.view !== 'online') return;
  const form = e.target.closest('form');
  if (!form) return;
  e.preventDefault();
  const id = form.dataset.id;
  if (form.classList.contains('prov-add')) {
    const add = form.add.value.trim();
    if (add) providerCall('/api/providers/models', { id, add }, '');
    return;
  }
  const body = { id, key: form.key.value.trim() };
  if (form.base_url) body.base_url = form.base_url.value.trim();
  MO.open.add(id);
  providerCall('/api/providers/save', body, id);
});
