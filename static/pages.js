'use strict';
/* Sezioni Attività pianificate, Plugin e Skills. Usa gli helper definiti in app.js. */

const P = { view: 'chat', timer: 0, tasks: [], plugins: [], skills: [], dirs: {}, dots: [], swarms: [], prefill: null };

async function api(path, body) {
  const res = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : undefined);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Errore del server (${res.status})`);
  return data;
}
const when = iso => iso ? new Date(iso).toLocaleString('it-IT', { dateStyle: 'short', timeStyle: 'short' }) : '—';
const pageError = e => { const el = $('pageError'); if (el) { el.textContent = e.message || String(e); el.hidden = false; } };

const PAGES = {
  tasks: { poll: true, title: 'Attività pianificate', add: '+ Nuova attività', load: loadTasks, form: taskForm,
    note: 'Richieste eseguite in automatico all\'orario stabilito: dall\'agente con il modello scelto, da un dot oppure da uno sciame. Vengono eseguite una alla volta e solo mentre il server dell\'agente è acceso.' },
  plugins: { title: 'Plugin', add: '↻ Ricarica', load: loadPlugins,
    note: 'I plugin aggiungono nuovi strumenti all\'agente. Ogni plugin è un file Python: attivandolo il suo codice viene eseguito sul tuo PC, quindi attiva solo quelli di cui ti fidi.' },
  skills: { title: 'Skills', add: '+ Nuova skill', load: loadSkills, form: skillForm,
    note: 'Una skill è un insieme di istruzioni per un compito specifico. L\'agente la carica da solo quando serve; puoi anche richiamarla scrivendo /identificativo all\'inizio del messaggio.' },
};

function showView(view) {
  P.view = view;
  clearInterval(P.timer);
  if (typeof stopSwarmRun === 'function') { stopSwarmRun(); SW.run = null; }
  $('viewChat').hidden = view !== 'chat';
  $('viewPage').hidden = view === 'chat';
  document.querySelectorAll('#nav button').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  $('app').classList.remove('side-open');
  if (view === 'chat') { loadTools(); return; }
  const page = PAGES[view];
  $('pageTitle').textContent = page.title;
  $('pageActions').innerHTML = `<button type="button" class="btn primary" id="pageAdd">${page.add}</button>`;
  $('pageBody').innerHTML = `<p class="note">${esc(page.note)}</p><div class="form-error" id="pageError" hidden role="alert"></div><div id="pageForm"></div><div id="pageList" style="display:contents"></div>`;
  page.load().then(() => {
    if (view === 'tasks' && P.prefill) { const item = P.prefill; P.prefill = null; openForm(item); }
  }).catch(pageError);
  if (page.poll) P.timer = setInterval(() => page.load().catch(() => {}), 4000);
}

/* ------------------------------------------------------------ attività */
function scheduleText(t) {
  if (t.kind === 'interval') return t.minutes % 60 === 0 ? `ogni ${t.minutes / 60} ${t.minutes === 60 ? 'ora' : 'ore'}` : `ogni ${t.minutes} minuti`;
  if (t.kind === 'daily') return `ogni giorno alle ${t.time}`;
  return `una volta, ${when(t.at)}`;
}

/* chi esegue un'attività: l'agente con un modello, un dot oppure uno sciame */
function targetText(t) {
  if (t.target === 'dot') return `🟢 dot «${t.target_name || 'eliminato'}»`;
  if (t.target === 'swarm') return `🐝 sciame «${t.target_name || 'eliminato'}»`;
  return t.model;
}

/* apre il modulo di una nuova attività già indirizzata a un dot o a uno sciame */
function planFor(target, item) {
  P.prefill = { target, target_id: item.id, name: `${item.name}: attività pianificata` };
  showView('tasks');
}

/* righe «attività pianificate» da mostrare nelle sezioni Dot e Swarm */
function plannedHtml(target, id) {
  const rows = P.tasks.filter(t => t.target === target && t.target_id === id);
  return rows.map(t => `<p>⏰ <strong>${esc(t.name)}</strong> — ${esc(scheduleText(t))}${t.enabled ? ` · prossima: ${when(t.next_run)}` : ' · in pausa'}</p>`).join('');
}

async function loadTasks() {
  const [tasks, dots, swarms] = await Promise.all([api('/api/tasks'), api('/api/dots'), api('/api/swarms')]);
  P.tasks = tasks.tasks; P.dots = dots.dots; P.swarms = swarms.swarms;
  if (P.view !== 'tasks') return;
  $('pageList').innerHTML = P.tasks.length ? P.tasks.map(t => {
    const state = t.running ? '<span class="chip ok">in esecuzione…</span>' : t.enabled ? '<span class="chip ok">attiva</span>' : '<span class="chip">in pausa</span>';
    const runs = (t.runs || []).map((r, k) => {
      const key = `task:${t.id}:${r.started}`;
      return `<details class="step" data-key="${key}"${S.open.has(key) || (k === 0 && S.open.has('task:' + t.id + ':latest')) ? ' open' : ''}><summary><span class="name">${when(r.started)}</span><span class="preview">${esc((r.tools || []).map(toolLabel).join(', '))}</span><span class="state">${r.ok ? 'completata' : 'errore'}</span></summary><div class="body run-out">${r.error ? `<div class="form-error">${esc(r.error)}</div>` : ''}<div class="md">${md(r.output || (r.error ? '' : '(nessuna risposta)'))}</div></div></details>`;
    }).join('');
    return `<div class="card" data-id="${t.id}">
      <div class="card-head"><div class="grow"><h3>${esc(t.name)}</h3><p>${esc(scheduleText(t))} · ${esc(targetText(t))} · prossima esecuzione: ${t.enabled ? when(t.next_run) : '—'}</p></div>
      <div class="actions">${state}<button type="button" class="btn" data-act="run"${t.running ? ' disabled' : ''}>▶ Esegui ora</button><button type="button" class="btn" data-act="toggle">${t.enabled ? 'Pausa' : 'Riattiva'}</button><button type="button" class="btn" data-act="edit">Modifica</button><button type="button" class="btn danger" data-act="delete">Elimina</button></div></div>
      <div class="prompt">${esc(t.prompt)}</div>
      ${runs ? `<div class="runs"><p>Ultime esecuzioni</p>${runs}</div>` : '<p>Non ancora eseguita.</p>'}</div>`;
  }).join('') : '<div class="card"><p>Nessuna attività pianificata. Creane una con «Nuova attività»: ad esempio «Ogni mattina alle 8 cerca le notizie di tecnologia e salvane un riassunto in notizie.md».</p></div>';
}

function taskForm(t = {}) {
  const kind = t.kind || 'daily';
  const models = S.models.map(m => `<option${m.name === (t.model || $('model').value) ? ' selected' : ''}>${esc(m.name)}</option>`).join('');
  const target = t.target || 'agent';
  const pick = (list, on) => list.map(x => `<option value="${esc(x.id)}"${on && x.id === t.target_id ? ' selected' : ''}>${esc(x.name)}</option>`).join('');
  const local = new Date(Date.now() + 3600e3 - new Date().getTimezoneOffset() * 60e3).toISOString().slice(0, 16);
  return `<form class="card form" id="itemForm" data-id="${t.id || ''}">
    <h3>${t.id ? 'Modifica attività' : 'Nuova attività'}</h3>
    <label>Nome<input type="text" name="name" required maxlength="80" value="${esc(t.name || '')}"></label>
    <div class="row">
      <label>Chi la esegue<select name="target"><option value="agent"${target === 'agent' ? ' selected' : ''}>L'agente, con un modello</option><option value="dot"${target === 'dot' ? ' selected' : ''}${P.dots.length ? '' : ' disabled'}>Un dot</option><option value="swarm"${target === 'swarm' ? ' selected' : ''}${P.swarms.length ? '' : ' disabled'}>Uno sciame</option></select></label>
      <label data-target="agent">Modello<select name="model">${models}</select></label>
      <label data-target="dot">Dot<select name="target_dot">${pick(P.dots, target === 'dot')}</select></label>
      <label data-target="swarm">Sciame<select name="target_swarm">${pick(P.swarms, target === 'swarm')}</select></label>
    </div>
    <label>Richiesta<textarea name="prompt" required placeholder="Es. Cerca sul web le notizie di oggi sull'intelligenza artificiale e salva un riassunto in notizie.md">${esc(t.prompt || '')}</textarea></label>
    <div class="row">
      <label>Quando<select name="kind"><option value="daily"${kind === 'daily' ? ' selected' : ''}>Ogni giorno a un orario</option><option value="interval"${kind === 'interval' ? ' selected' : ''}>A intervalli regolari</option><option value="once"${kind === 'once' ? ' selected' : ''}>Una volta sola</option></select></label>
      <label data-kind="daily">Orario<input type="time" name="time" value="${esc(t.time || '08:00')}"></label>
      <label data-kind="interval">Ogni quanti minuti<input type="number" name="minutes" min="1" max="43200" value="${t.minutes || 60}"></label>
      <label data-kind="once">Data e ora<input type="datetime-local" name="at" value="${esc((t.at || local).slice(0, 16))}"></label>
    </div>
    <p class="note" data-target="agent">Userà gli strumenti attivi ora nelle impostazioni della chat (${enabledTools().length}): ${esc(enabledTools().map(toolLabel).join(', ') || 'nessuno')}.</p>
    <p class="note" data-target="dot">All'orario stabilito il dot viene risvegliato con questa richiesta e la esegue con i propri strumenti, la propria memoria e il proprio perimetro; l'esito compare nella sua chat. Se il dot è in pausa l'attività non parte.</p>
    <p class="note" data-target="swarm">All'orario stabilito lo sciame lavora sulla richiesta e il risultato resta qui, tra le esecuzioni dell'attività. I membri agentici useranno gli strumenti attivi ora nelle impostazioni della chat (${enabledTools().length}).</p>
    <div class="buttons"><button class="btn primary" type="submit">Salva</button><button class="btn" type="button" data-act="cancel">Annulla</button></div>
  </form>`;
}

function syncKind() {
  const form = $('itemForm'), kind = form?.elements.kind?.value;
  if (kind) form.querySelectorAll('[data-kind]').forEach(l => { l.hidden = l.dataset.kind !== kind; });
  const target = form?.elements.target?.value;
  if (target) form.querySelectorAll('[data-target]').forEach(l => { l.hidden = l.dataset.target !== target; });
}

/* ------------------------------------------------------------ plugin */
async function loadPlugins() {
  const data = await api('/api/plugins');
  P.plugins = data.plugins; P.dirs.plugins = data.dir;
  if (P.view !== 'plugins') return;
  $('pageList').innerHTML = (P.plugins.length ? P.plugins.map(p => `<div class="card" data-id="${esc(p.id)}">
      <div class="card-head"><div class="grow"><h3>${esc(p.id)}</h3><p>${esc(p.description || 'Nessuna descrizione')} · <code>${esc(p.file)}</code></p></div>
      <div class="actions">${p.error ? '<span class="chip err">errore</span>' : ''}<label class="switch"><input type="checkbox" data-act="toggle"${p.enabled ? ' checked' : ''}> Attivo</label></div></div>
      ${p.error ? `<p class="form-error">${esc(p.error)}</p>` : ''}
      ${p.tools.map(t => `<p>🔧 <code>${esc(t.name)}</code> — ${esc(t.description)}</p>`).join('')}
      ${(p.settings || []).length ? `<form class="form plug-settings" data-plugin="${esc(p.id)}"><h4>Impostazioni</h4>${p.settings.map(s => `<label>${esc(s.label)}<input type="${s.secret ? 'password' : 'text'}" name="${esc(s.key)}" autocomplete="off" value="${esc(s.value || '')}" placeholder="${s.secret ? (s.set ? 'Valore salvato: lascia vuoto per mantenerlo, scrivi - per rimuoverlo' : 'Non impostato') : ''}"></label>`).join('')}<div class="buttons"><button class="btn primary" type="submit">Salva impostazioni</button>${P.plugSaved === p.id ? '<span class="note" role="status">Impostazioni salvate.</span>' : ''}</div><p class="note">I valori restano in un file su questo computer e non vengono mostrati di nuovo.</p></form>` : ''}</div>`).join('')
    : '<div class="card"><p>Nessun plugin trovato.</p></div>')
    + `<div class="card"><h3>Aggiungere un plugin</h3><p>Copia un file <code>.py</code> nella cartella <code>${esc(data.dir)}</code>, premi «Ricarica» e attivalo. Il file deve definire una lista <code>TOOLS</code> con nome, descrizione, parametri e funzione di ogni strumento: usa <code>sistema.py</code> come modello. Dopo aver modificato un plugin attivo, premi «Ricarica».</p></div>`;
}

/* ------------------------------------------------------------ skills */
async function loadSkills() {
  const data = await api('/api/skills');
  P.skills = data.skills; P.dirs.skills = data.dir;
  if (P.view !== 'skills') return;
  const install = `<form class="card form" id="skillInstall"><h3>Installa skill da GitHub</h3>
      <p class="note">Formato <a href="https://agentskills.io" target="_blank" rel="noopener">Agent Skills</a> (cartelle con un file <code>SKILL.md</code>). Una skill sono istruzioni che l'agente segue: installa solo da repository di cui ti fidi. Si scaricano solo i file di testo; gli script non vengono scaricati né eseguiti. Le skill nuove arrivano disattivate: attiva quelle che ti servono.</p>
      <div class="row"><label style="flex:1">Repository<input type="text" name="url" required placeholder="obsidianmd/obsidian-skills" value="${esc(P.installUrl || '')}"></label></div>
      <div class="buttons"><button class="btn primary" type="submit">Installa</button></div>${P.installMsg ? `<p class="note" role="status">${esc(P.installMsg)}</p>` : ''}</form>`;
  $('pageList').innerHTML = install + (P.skills.length ? P.skills.map(s => `<div class="card" data-id="${esc(s.slug)}">
      <div class="card-head"><div class="grow"><h3>${esc(s.name)}</h3><p>${esc(s.description || 'Nessuna descrizione')} · richiamo: <code>/${esc(s.slug)}</code></p></div>
      <div class="actions">${s.format === 'agent' ? '<span class="chip">Agent Skills</span>' : ''}<label class="switch"><input type="checkbox" data-act="toggle"${s.enabled ? ' checked' : ''}> Attiva</label>${s.format === 'agent' ? '' : '<button type="button" class="btn" data-act="edit">Modifica</button>'}<button type="button" class="btn danger" data-act="delete">Elimina</button></div></div>
      ${s.format === 'agent' ? `<p class="note">${s.source ? `Origine: ${esc(s.source)} · ` : ''}${s.files.length ? `file di riferimento: ${esc(s.files.join(', '))}` : 'nessun file di riferimento'} · ${Math.round(s.body.length / 1000)} mila caratteri di istruzioni</p><details class="step"><summary><span class="name">Mostra le istruzioni</span></summary><div class="body"><div class="prompt">${esc(s.body)}</div></div></details>`
        : `<div class="prompt">${esc(s.body)}</div>`}</div>`).join('')
    : '<div class="card"><p>Nessuna skill. Creane una con «Nuova skill».</p></div>');
}

function skillForm(s = {}) {
  return `<form class="card form" id="itemForm" data-id="${esc(s.slug || '')}">
    <h3>${s.slug ? 'Modifica skill' : 'Nuova skill'}</h3>
    <label>Nome<input type="text" name="name" required maxlength="60" value="${esc(s.name || '')}"></label>
    <label>Quando usarla (descrizione che l'agente legge per decidere)<input type="text" name="description" maxlength="200" value="${esc(s.description || '')}" placeholder="Es. Scrivere email formali in italiano"></label>
    <label>Istruzioni<textarea name="body" required rows="8" placeholder="Passi e regole che l'agente deve seguire…">${esc(s.body || '')}</textarea></label>
    <div class="buttons"><button class="btn primary" type="submit">Salva</button><button class="btn" type="button" data-act="cancel">Annulla</button></div>
  </form>`;
}

/* ------------------------------------------------------------ eventi */
function openForm(item) {
  $('pageForm').innerHTML = PAGES[P.view].form(item);
  syncKind();
  $('itemForm').elements.name.focus();
  $('page').scrollTop = 0;
}

$('nav').addEventListener('click', e => { const b = e.target.closest('button[data-view]'); if (b) showView(b.dataset.view); });
$('newChat').addEventListener('click', () => { if (P.view !== 'chat') showView('chat'); });
$('convList').addEventListener('click', () => { if (P.view !== 'chat') showView('chat'); });

$('pageActions').addEventListener('click', async e => {
  if (e.target.id !== 'pageAdd') return;
  $('pageError').hidden = true;
  if (P.view === 'plugins') {
    try { await api('/api/plugins/reload', {}); await loadPlugins(); } catch (err) { pageError(err); }
  } else openForm();
});

$('pageBody').addEventListener('change', async e => {
  if (PAGES[P.view].own) return;
  if (e.target.name === 'kind' || e.target.name === 'target') return syncKind();
  if (e.target.dataset.act !== 'toggle') return;
  const id = e.target.closest('.card').dataset.id;
  $('pageError').hidden = true;
  try {
    if (P.view === 'plugins') await api('/api/plugins/toggle', { id, enabled: e.target.checked });
    else if (P.view === 'skills') await api('/api/skills', { ...P.skills.find(s => s.slug === id), enabled: e.target.checked });
  } catch (err) { pageError(err); }
  PAGES[P.view].load().catch(pageError);
});

$('pageBody').addEventListener('click', async e => {
  const btn = e.target.closest('button[data-act]');
  if (!btn) return;
  const act = btn.dataset.act;
  if (act === 'cancel') { $('pageForm').innerHTML = ''; return; }
  if (PAGES[P.view].own) return;   // gestito dal file della sezione
  const id = btn.closest('.card').dataset.id;
  $('pageError').hidden = true;
  try {
    if (P.view === 'tasks') {
      const task = P.tasks.find(t => t.id === id);
      if (act === 'edit') return openForm(task);
      if (act === 'run') { await api('/api/tasks/run', { id }); S.open.add(`task:${id}:latest`); }
      if (act === 'toggle') await api('/api/tasks/toggle', { id, enabled: !task.enabled });
      if (act === 'delete') { if (!confirm(`Eliminare l'attività «${task.name}»?`)) return; await api('/api/tasks/delete', { id }); }
    } else if (P.view === 'skills') {
      const skill = P.skills.find(s => s.slug === id);
      if (act === 'edit') return openForm(skill);
      if (act === 'delete') { if (!confirm(`Eliminare la skill «${skill.name}»?`)) return; await api('/api/skills/delete', { slug: id }); }
    }
    await PAGES[P.view].load();
  } catch (err) { pageError(err); }
});

$('pageBody').addEventListener('submit', async e => {
  if (PAGES[P.view].own) return;   // gestito dal file della sezione
  e.preventDefault();
  const form = e.target, data = Object.fromEntries(new FormData(form));
  $('pageError').hidden = true;
  if (form.id === 'skillInstall') {
    const button = form.querySelector('button[type=submit]');
    button.disabled = true; button.textContent = 'Installo…';
    P.installUrl = data.url; P.installMsg = '';
    try {
      const r = await api('/api/skills/install', { url: data.url });
      P.installMsg = `Installate ${r.installed.length} skill${r.installed.length ? ': ' + r.installed.join(', ') : ''}.` + (r.skipped.length ? ` Saltate: ${r.skipped.join('; ')}.` : '');
      P.installUrl = '';
    } catch (err) { pageError(err); }
    return loadSkills().catch(pageError);
  }
  if (form.classList.contains('plug-settings')) {
    try { await api('/api/plugins/settings', { id: form.dataset.plugin, values: data }); P.plugSaved = form.dataset.plugin; } catch (err) { pageError(err); }
    return loadPlugins().catch(pageError);
  }
  try {
    if (P.view === 'tasks') {
      const old = P.tasks.find(t => t.id === form.dataset.id);
      const target_id = data.target === 'dot' ? data.target_dot : data.target === 'swarm' ? data.target_swarm : '';
      await api('/api/tasks', { ...data, target_id, id: form.dataset.id || undefined, tools: enabledTools(), enabled: old ? old.enabled : true });
    } else {
      const old = P.skills.find(s => s.slug === form.dataset.id);
      await api('/api/skills', { ...data, slug: form.dataset.id || undefined, enabled: old ? old.enabled : true });
    }
    $('pageForm').innerHTML = '';
    await PAGES[P.view].load();
  } catch (err) { pageError(err); }
});
