'use strict';
/* Sezione Swarm: sciami di modelli Ollama con ruoli. Usa gli helper di app.js e pages.js. */

const SW = { list: [], run: null, frame: 0 };
const RUNS_KEY = 'oa.swarmRuns';
const DONE_MARK = '[COMPLETATO]';

PAGES.swarm = {
  own: true,
  title: 'Swarm', add: '+ Nuovo sciame', load: loadSwarms, form: swarmForm,
  note: 'Uno sciame è un gruppo di modelli, ciascuno con un ruolo, che lavorano a turno sullo stesso compito leggendo i contributi degli altri. Con «Apri» affidi il compito e poi continui a scrivere allo sciame nella stessa conversazione. Per ogni membro decidi se attivare la modalità agentica (può usare gli strumenti e i connettori) o lasciarlo lavorare solo sul testo.',
};

const agenticChip = on => on ? '<span class="chip ok">agentico</span>' : '<span class="chip">solo testo</span>';

async function loadSwarms() {
  const [swarms, tasks] = await Promise.all([api('/api/swarms'), api('/api/tasks')]);
  SW.list = swarms.swarms; P.tasks = tasks.tasks;
  if (P.view !== 'swarm') return;
  const installed = new Set(S.models.map(m => m.name));
  $('pageList').innerHTML = SW.list.length ? SW.list.map(s => `<div class="card" data-id="${esc(s.id)}">
      <div class="card-head"><div class="grow"><h3>🐝 ${esc(s.name)}</h3><p>${esc(s.description || 'Nessuna descrizione')} · ${s.members.length} membri · ${s.rounds} ${s.rounds === 1 ? 'giro' : 'giri'}${(s.connectors || []).length ? ` · 🔌 ${s.connectors.map(c => esc(CONN_LABEL[c.type] + ' «' + c.name + '»')).join(', ')}` : ''}</p></div>
      <div class="actions"><button type="button" class="btn primary" data-act="open">▶ Apri</button><button type="button" class="btn" data-act="schedule">⏰ Pianifica</button><button type="button" class="btn" data-act="edit">Modifica</button><button type="button" class="btn danger" data-act="delete">Elimina</button></div></div>
      ${plannedHtml('swarm', s.id)}
      ${s.members.map(m => `<div class="member-row"><div class="turn-head"><strong>${esc(m.name)}</strong><span class="chip">${esc(m.model)}</span>${agenticChip(m.agentic)}${S.models.length && !installed.has(m.model) ? '<span class="chip err">modello non installato</span>' : ''}</div><p>${esc(m.role)}</p></div>`).join('')}
    </div>`).join('') : '<div class="card"><p>Nessuno sciame. Creane uno con «Nuovo sciame».</p></div>';
}

/* ------------------------------------------------------------ modulo */
function memberBlock(m = {}) {
  const names = S.models.map(x => x.name);
  const options = (m.model && !names.includes(m.model) ? [m.model, ...names] : names)
    .map(n => `<option value="${esc(n)}"${n === m.model ? ' selected' : ''}>${esc(n)}${names.includes(n) ? '' : ' (non installato)'}</option>`).join('');
  return `<fieldset class="member">
    <div class="row"><label>Nome del membro<input type="text" class="m-name" maxlength="40" required value="${esc(m.name || '')}" placeholder="Es. Critico"></label>
    <label>Modello<select class="m-model">${options}</select></label></div>
    <label>Ruolo (istruzioni per questo membro)<textarea class="m-role" required rows="3" placeholder="Cosa deve fare e cosa deve lasciare agli altri">${esc(m.role || '')}</textarea></label>
    <div class="buttons"><label class="switch"><input type="checkbox" class="m-agentic"${m.agentic ? ' checked' : ''}> Modalità agentica (può usare gli strumenti)</label><span class="spacer"></span><button type="button" class="btn danger" data-act="del-member">Rimuovi membro</button></div>
  </fieldset>`;
}

function swarmForm(s = {}) {
  const members = s.members && s.members.length ? s.members : [{}, {}];
  return `<form class="card form" id="itemForm" data-id="${esc(s.id || '')}">
    <h3>${s.id ? 'Modifica sciame' : 'Nuovo sciame'}</h3>
    <div class="row"><label>Nome<input type="text" name="name" required maxlength="80" value="${esc(s.name || '')}"></label>
    <label style="flex:0 0 150px">Giri di conversazione<input type="number" name="rounds" min="1" max="6" value="${s.rounds || 2}"></label></div>
    <label>Descrizione<input type="text" name="description" maxlength="300" value="${esc(s.description || '')}"></label>
    <p class="note">A ogni giro i membri intervengono nell'ordine in cui sono elencati (da 2 a 6 membri).</p>
    <div id="members">${members.map(memberBlock).join('')}</div>
    <div class="buttons"><button class="btn" type="button" data-act="add-member">+ Aggiungi membro</button></div>
    <h4>Connettori (facoltativi)</h4>
    <p class="note">Servizi esterni che i membri agentici possono usare, ad esempio GitHub o un'API. Token e chiavi restano su questo computer e non vengono mostrati di nuovo. Con «Modifiche libere» lo sciame agisce senza chiedere conferma, anche nelle attività pianificate.</p>
    <div id="conns">${(s.connectors || []).map(c => connBlock(c, true)).join('')}</div>
    <div class="buttons"><button class="btn" type="button" data-act="add-conn" data-type="github">+ GitHub</button><button class="btn" type="button" data-act="add-conn" data-type="http">+ API HTTP</button></div>
    <div class="buttons"><button class="btn primary" type="submit">Salva</button><button class="btn" type="button" data-act="cancel">Annulla</button></div>
  </form>`;
}

const readMembers = form => [...form.querySelectorAll('.member')].map(f => ({
  name: f.querySelector('.m-name').value, model: f.querySelector('.m-model').value,
  role: f.querySelector('.m-role').value, agentic: f.querySelector('.m-agentic').checked,
}));

/* ------------------------------------------------------------ conversazione */
/* r.turns alterna i messaggi dell'utente ({ user }) agli interventi dei membri ({ member, conv, … }). */
function openRun(swarm) {
  const saved = load(RUNS_KEY, {})[swarm.id] || {};
  const turns = saved.turns || [];
  if (saved.task && turns.length && !turns.some(t => t.user)) turns.unshift({ user: saved.task });   // formato precedente
  SW.run = { swarm, turns, status: saved.status || '', error: '', busy: false, ctrl: null };
  const agentic = swarm.members.filter(m => m.agentic).map(m => m.name);
  const conns = (swarm.connectors || []).map(c => `${CONN_LABEL[c.type]} «${c.name}»`);
  $('pageForm').innerHTML = `<div class="card">
      <div class="card-head"><div class="grow"><h3>🐝 ${esc(swarm.name)}</h3>
      <p>${agentic.length ? `Membri agentici: ${esc(agentic.join(', '))}. Usano gli strumenti attivi nelle impostazioni della chat (${enabledTools().length})${conns.length ? ` e i connettori ${esc(conns.join(', '))}` : ''}.` : 'Nessun membro è agentico: lo sciame lavora solo sul testo.'} Il passaggio da un modello all'altro richiede qualche secondo di caricamento.</p></div>
      <div class="actions"><button class="btn" type="button" data-act="new-run">Nuova conversazione</button><button class="btn" type="button" data-act="close-run">← Torna agli sciami</button></div></div>
    </div>
    <div id="swarmTurns" class="turns"></div>
    <form class="card form swarm-composer" id="swarmRunForm">
      <label><span id="swarmLabel"></span><textarea name="task" rows="3"></textarea></label>
      <div class="buttons"><button class="btn primary" type="submit" id="swarmGo">Invia</button><span class="note" id="swarmStatus"></span></div>
    </form>`;
  renderTurns();
  const page = $('page');
  page.scrollTop = turns.length ? page.scrollHeight : 0;
}

function renderTurns() {
  const r = SW.run, box = $('swarmTurns');
  if (!r || !box) return;
  box.innerHTML = r.turns.map((t, k) => t.user !== undefined ? `<div class="msg user">${esc(t.user)}</div>` : `<div class="card turn">
      <div class="turn-head"><strong>${esc(t.member)}</strong><span class="chip">${esc(t.model)}</span><span class="chip">giro ${t.round}</span>${agenticChip(t.agentic)}</div>
      ${renderRange(t.conv, 0, t.conv.messages.length, r.busy && k === r.turns.length - 1)}</div>`).join('')
    + (r.error ? `<div class="msg error" role="alert">${esc(r.error)}</div>` : '');
  const started = r.turns.length > 0;
  $('swarmStatus').textContent = r.busy ? 'Sciame al lavoro…' : r.status;
  $('swarmLabel').textContent = started ? 'Continua la conversazione con lo sciame' : 'Compito da affidare allo sciame';
  $('swarmRunForm').elements.task.placeholder = started
    ? 'Scrivi allo sciame: una correzione, una domanda, il passo successivo… (Invio per inviare, Maiusc+Invio per andare a capo)'
    : 'Es. Quali sono le novità dell\'ultima versione di Python? Preparami un riassunto con le fonti.';
  const go = $('swarmGo');
  go.textContent = r.busy ? 'Stop' : (started ? 'Invia' : 'Avvia sciame');
  go.classList.toggle('stop', r.busy); go.classList.toggle('primary', !r.busy);
}

function renderTurnsSoon() {
  if (SW.frame) return;
  SW.frame = requestAnimationFrame(() => {
    SW.frame = 0;
    const page = $('page'), stick = page.scrollHeight - page.scrollTop - page.clientHeight < 80;
    renderTurns();
    if (stick) page.scrollTop = page.scrollHeight;
  });
}

function swarmEvent(r, ev) {
  const turn = r.turns[r.turns.length - 1];
  if (ev.type === 'turn_start') {
    r.turns.push({ member: ev.member, model: ev.model, round: ev.round, agentic: ev.agentic,
                   conv: { id: `swarm:${r.swarm.id}:${r.turns.length}`, messages: [] } });
  } else if (ev.type === 'turn_end') {
    turn.conv.messages.forEach(m => { if (m.role === 'assistant') m.content = m.content.replace(DONE_MARK, '').trimEnd(); });
  } else if (ev.type === 'swarm_done') {
    r.status = ev.reason;
  } else if (ev.type === 'error') {
    r.error = ev.text;
  } else if (turn && turn.conv && ev.type !== 'done' && ev.type !== 'notice') {
    handle(turn.conv, ev);
  }
}

/* Gli scambi già avvenuti, come li riceve il server: messaggi dell'utente e risposta finale di ogni membro. */
function runHistory(turns) {
  return turns.map(t => {
    if (t.user !== undefined) return { role: 'user', text: t.user };
    const last = [...t.conv.messages].reverse().find(m => m.role === 'assistant' && m.content);
    return last ? { role: 'member', name: t.member, text: last.content } : null;
  }).filter(Boolean);
}

function saveRun(r) {
  try {
    const all = load(RUNS_KEY, {});
    all[r.swarm.id] = { turns: r.turns, status: r.status };
    localStorage.setItem(RUNS_KEY, JSON.stringify(all));
  } catch { /* spazio del browser esaurito: la conversazione resta solo a schermo */ }
}

async function startRun(task) {
  const r = SW.run, history = runHistory(r.turns);
  r.turns.push({ user: task });
  Object.assign(r, { status: '', error: '', busy: true, ctrl: new AbortController() });
  renderTurns();
  $('page').scrollTop = $('page').scrollHeight;
  try {
    const res = await fetch('/api/swarms/run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: r.ctrl.signal,
      body: JSON.stringify({ id: r.swarm.id, task, history, tools: enabledTools(), temperature: S.settings.temperature, num_ctx: S.settings.num_ctx }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `Errore del server (${res.status})`);
    const reader = res.body.getReader(), dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
        if (line.trim()) swarmEvent(r, JSON.parse(line));
      }
      renderTurnsSoon();
    }
  } catch (e) {
    if (e.name === 'AbortError') r.status = 'Interrotto.';
    else r.error = e.message === 'Failed to fetch' ? 'Server dell\'agente non raggiungibile.' : e.message;
  } finally {
    r.busy = false; r.ctrl = null;
    r.turns.forEach(t => { if (t.conv) t.conv.messages = t.conv.messages.filter(m => m.role !== 'assistant' || m.content || m.thinking || m.tool_calls); });
    r.turns = r.turns.filter(t => t.user !== undefined || t.conv.messages.length);
    saveRun(r);
    if (SW.run === r) renderTurns();
  }
}

function stopSwarmRun() { if (SW.run && SW.run.ctrl) SW.run.ctrl.abort(); }

/* ------------------------------------------------------------ eventi */
$('pageBody').addEventListener('click', async e => {
  if (P.view !== 'swarm') return;
  const btn = e.target.closest('button[data-act]');
  if (!btn) return;
  const act = btn.dataset.act, form = btn.closest('form');
  $('pageError').hidden = true;
  if (act === 'add-member') {
    if (form.querySelectorAll('.member').length >= 6) return pageError(new Error('Uno sciame può avere al massimo 6 membri.'));
    $('members').insertAdjacentHTML('beforeend', memberBlock());
    return;
  }
  if (act === 'del-member') {
    if (form.querySelectorAll('.member').length <= 2) return pageError(new Error('Uno sciame deve avere almeno 2 membri.'));
    btn.closest('.member').remove();
    return;
  }
  if (act === 'add-conn') {
    if (btn.dataset.type === 'github' && $('conns').querySelector('[data-type="github"]')) return pageError(new Error('Questo sciame ha già un connettore GitHub.'));
    $('conns').insertAdjacentHTML('beforeend', connBlock({ type: btn.dataset.type }, true));
    return $('conns').lastElementChild.querySelector('.c-name').focus();
  }
  if (act === 'del-conn') { btn.closest('.conn').remove(); return; }
  if (act === 'new-run') {
    if (SW.run.turns.length && !confirm('Cancellare la conversazione con questo sciame e ricominciare?')) return;
    stopSwarmRun();
    Object.assign(SW.run, { turns: [], status: '', error: '' });
    saveRun(SW.run); renderTurns();
    return $('swarmRunForm').elements.task.focus();
  }
  if (act === 'close-run') { stopSwarmRun(); SW.run = null; $('pageForm').innerHTML = ''; return; }
  if (act === 'cancel') return;   // gestito da pages.js
  const swarm = SW.list.find(s => s.id === btn.closest('.card').dataset.id);
  if (!swarm) return;
  try {
    if (act === 'schedule') return planFor('swarm', swarm);
    if (act === 'open') { stopSwarmRun(); openRun(swarm); }
    if (act === 'edit') { stopSwarmRun(); SW.run = null; openForm(swarm); }
    if (act === 'delete') {
      if (!confirm(`Eliminare lo sciame «${swarm.name}»?`)) return;
      await api('/api/swarms/delete', { id: swarm.id });
      await loadSwarms();
    }
  } catch (err) { pageError(err); }
});

$('pageBody').addEventListener('submit', async e => {
  if (P.view !== 'swarm') return;
  e.preventDefault();
  const form = e.target;
  $('pageError').hidden = true;
  if (form.id === 'swarmRunForm') {
    if (SW.run.busy) return stopSwarmRun();
    const task = form.elements.task.value.trim();
    if (task) { form.elements.task.value = ''; startRun(task); }
    return;
  }
  try {
    await api('/api/swarms', {
      id: form.dataset.id || undefined, name: form.elements.name.value, description: form.elements.description.value,
      rounds: form.elements.rounds.value, members: readMembers(form), connectors: readConns(form),
    });
    $('pageForm').innerHTML = '';
    await loadSwarms();
  } catch (err) { pageError(err); }
});

$('pageBody').addEventListener('keydown', e => {
  if (P.view !== 'swarm' || e.key !== 'Enter' || e.shiftKey || e.isComposing) return;
  if (!e.target.matches('#swarmRunForm textarea') || SW.run.busy) return;
  e.preventDefault();
  $('swarmRunForm').requestSubmit();
});
