'use strict';
/* Sezione Dot: agenti proattivi sempre attivi. Usa gli helper di app.js e pages.js. */

const DOT = { list: [], openId: null, detail: null, msgCount: -1 };

PAGES.dots = {
  own: true, poll: true, title: 'Dot', add: '+ Nuovo dot', load: loadDots, form: dotForm,
  note: 'Un dot è un agente proattivo sempre attivo: si risveglia da solo a intervalli o quando succede qualcosa (un tuo messaggio, un file cambiato, un evento esterno), ricorda il lavoro tra un risveglio e l\'altro, opera in un perimetro ristretto e chiede la tua approvazione per le azioni che scegli. Lavora finché il server dell\'agente è acceso, anche a pagina chiusa.',
};

const KIND_LABEL = { heartbeat: 'heartbeat', manual: 'risveglio manuale', message: 'messaggio', file: 'file cambiati', webhook: 'evento esterno', approval: 'approvazione' };
const STATUS_CHIP = { aperto: '<span class="chip ok">aperto</span>', in_attesa: '<span class="chip warn">in attesa</span>', completato: '<span class="chip">completato</span>' };

function heartbeatText(hb) {
  if (!hb || hb.kind === 'none') return 'nessun heartbeat';
  if (hb.kind === 'daily') return `heartbeat ogni giorno alle ${hb.time}`;
  return hb.minutes % 60 === 0 ? `heartbeat ogni ${hb.minutes / 60} ${hb.minutes === 60 ? 'ora' : 'ore'}` : `heartbeat ogni ${hb.minutes} minuti`;
}

async function loadDots() {
  DOT.list = (await api('/api/dots')).dots;
  if (P.view !== 'dots') return;
  $('pageList').innerHTML = DOT.list.length ? DOT.list.map(d => {
    const state = d.running ? `<span class="chip ok">al lavoro: ${esc(KIND_LABEL[d.running_event] || '')}</span>` : d.enabled ? '<span class="chip ok">attivo</span>' : '<span class="chip">in pausa</span>';
    return `<div class="card" data-id="${d.id}">
      <div class="card-head"><div class="grow"><h3>🟢 ${esc(d.name)}</h3><p>${esc(heartbeatText(d.heartbeat))}${d.enabled && d.next_run ? ` (prossimo: ${when(d.next_run)})` : ''} · ${esc(d.model_light)}${d.model_heavy ? ` + ${esc(d.model_heavy)}` : ''}</p></div>
      <div class="actions">${state}${d.pending ? `<span class="chip warn">${d.pending} da approvare</span>` : ''}<span class="chip">${d.open_tasks} compiti aperti</span></div></div>
      <div class="prompt">${esc(d.instructions)}</div>
      <div class="actions" style="margin-top:10px"><button type="button" class="btn primary" data-act="open">Apri</button><button type="button" class="btn" data-act="wake">⚡ Sveglia ora</button><button type="button" class="btn" data-act="toggle">${d.enabled ? 'Pausa' : 'Riattiva'}</button><button type="button" class="btn" data-act="edit">Modifica</button><button type="button" class="btn danger" data-act="delete">Elimina</button></div>
    </div>`;
  }).join('') : '<div class="card"><p>Nessun dot. Creane uno con «Nuovo dot».</p></div>';
  if (DOT.openId) await loadDotDetail();
}

/* ------------------------------------------------------------ pannello */
function openDot(id) {
  DOT.openId = id; DOT.msgCount = -1;
  const d = DOT.list.find(x => x.id === id);
  $('pageForm').innerHTML = `<div id="dotPanel" class="turns" style="margin-top:0">
    <div class="card"><div class="card-head"><div class="grow"><h3>🟢 ${esc(d.name)}</h3><p id="dotStatus"></p></div>
      <div class="actions"><button type="button" class="btn" data-act="wake-open">⚡ Sveglia ora</button><button type="button" class="btn" data-act="close-dot">Chiudi</button></div></div>
      <div id="dotApprovals" style="margin-top:10px"></div></div>
    <div class="dot-grid">
      <div class="card"><h4>Messaggi</h4><div id="dotMsgs" class="dot-msgs"></div>
        <form id="dotSend" class="dot-send"><input name="text" autocomplete="off" placeholder="Scrivi al dot: risponde quando ha finito" aria-label="Messaggio per il dot"><button class="btn primary" type="submit">Invia</button></form></div>
      <div class="card"><h4>Compiti</h4><div id="dotTasks" class="scroll-box"></div></div>
      <div class="card"><h4>Diario dei risvegli</h4><div id="dotLog" class="scroll-box"></div></div>
      <div class="card"><h4>Memoria</h4><div id="dotMem" class="scroll-box"></div></div>
    </div>
    <div class="card"><h4>Perimetro e canali</h4><div id="dotInfo"></div></div>
  </div>`;
  $('page').scrollTop = 0;
  loadDotDetail().catch(pageError);
}

async function loadDotDetail() {
  const id = DOT.openId;
  if (!id || !$('dotPanel')) return;
  const data = await api('/api/dots/detail', { id });
  if (DOT.openId !== id || !$('dotPanel')) return;
  DOT.detail = data;
  const d = data.dot;
  $('dotStatus').textContent = (d.running ? `Al lavoro (${KIND_LABEL[d.running_event] || ''})…` : d.enabled ? 'Attivo' : 'In pausa: risponde solo a messaggi, approvazioni e risvegli manuali')
    + (d.queued ? ` · ${d.queued} eventi in coda` : '') + (d.enabled && d.next_run ? ` · prossimo heartbeat: ${when(d.next_run)}` : '');

  const pending = data.approvals.filter(a => a.status === 'pending');
  $('dotApprovals').innerHTML = pending.map(a => `<div class="approval" data-approval="${esc(a.id)}"><strong>Richiesta di approvazione #${esc(a.id)}</strong> · ${when(a.created)}<br>Il dot vuole usare «${esc(toolLabel(a.tool))}» con questi argomenti:<pre>${esc(JSON.stringify(a.args, null, 2))}</pre><div class="actions"><button type="button" class="btn primary" data-act="approve">Approva</button><button type="button" class="btn" data-act="deny">Rifiuta</button></div></div>`).join('');

  const box = $('dotMsgs'), stick = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.innerHTML = data.messages.length ? data.messages.map(m => `<div class="dot-msg ${m.role === 'user' ? 'user' : 'dot'}${m.kind === 'approval' ? ' approval' : ''}">${m.role === 'user' ? esc(m.text) : `<div class="md">${md(m.text)}</div>`}<small>${when(m.time)}${m.via === 'telegram' ? ' · Telegram' : ''}${m.kind === 'notify' ? ' · notifica' : ''}</small></div>`).join('') : '<p class="note">Nessun messaggio. Scrivi qui sotto per dare istruzioni al dot.</p>';
  if (stick || data.messages.length !== DOT.msgCount) box.scrollTop = box.scrollHeight;
  DOT.msgCount = data.messages.length;

  const open = data.tasks.filter(t => t.status !== 'completato'), done = data.tasks.filter(t => t.status === 'completato').slice(-8).reverse();
  $('dotTasks').innerHTML = (open.concat(done)).map(t => `<div class="task-row">${STATUS_CHIP[t.status] || ''}<span>#${t.id} ${esc(t.title)}${t.note ? `<br><small>${esc(t.note)}</small>` : ''}</span></div>`).join('') || '<p class="note">Nessun compito registrato.</p>';

  $('dotLog').innerHTML = data.log.map(e => {
    const key = `dot:${id}:${e.time}`;
    return `<details class="step" data-key="${key}"${S.open.has(key) ? ' open' : ''}><summary><span class="name">${when(e.time)}</span><span class="preview">${esc(KIND_LABEL[e.kind] || e.kind)}${e.tools && e.tools.length ? ' · ' + esc([...new Set(e.tools)].map(toolLabel).join(', ')) : ''}</span><span class="state">${e.ok ? 'ok' : 'errore'}</span></summary><div class="body">${e.event ? `<h5>Evento</h5><pre>${esc(e.event)}</pre>` : ''}${e.escalated ? `<h5>Passato al modello più capace</h5><pre>${esc(e.escalated)}</pre>` : ''}${e.error ? `<div class="form-error">${esc(e.error)}</div>` : ''}<h5>Resoconto · ${esc(e.model)}</h5><div class="md">${md(e.output || '(nessun resoconto)')}</div></div></details>`;
  }).join('') || '<p class="note">Nessun risveglio finora.</p>';

  $('dotMem').innerHTML = (data.summary ? `<details class="step" data-key="dot:${id}:summary"${S.open.has(`dot:${id}:summary`) ? ' open' : ''}><summary><span class="name">Riassunto della storia</span></summary><div class="body md">${md(data.summary)}</div></details>` : '')
    + data.notes.map(n => { const key = `dot:${id}:note:${n.title}`; return `<details class="step" data-key="${esc(key)}"${S.open.has(key) ? ' open' : ''}><summary><span class="name">${esc(n.title)}</span></summary><div class="body md">${md(n.content)}</div></details>`; }).join('')
    || '<p class="note">La memoria è vuota: il dot salva qui fatti e preferenze da ricordare.</p>';

  const confirm = Object.entries(d.tools).filter(([, v]) => v === 'confirm').map(([n]) => toolLabel(n));
  const auto = Object.entries(d.tools).filter(([, v]) => v === 'auto').map(([n]) => toolLabel(n));
  $('dotInfo').innerHTML = `<p>Cartella di lavoro: <code>${esc(d.workspace)}</code>${d.dirs_rw.length ? ` · scrittura anche in: ${d.dirs_rw.map(x => `<code>${esc(x)}</code>`).join(', ')}` : ''}${d.dirs_ro.length ? ` · sola lettura: ${d.dirs_ro.map(x => `<code>${esc(x)}</code>`).join(', ')}` : ''}${d.watch_dir ? ` · cartella osservata: <code>${esc(d.watch_dir)}</code>` : ''}</p>
    <p>Strumenti automatici: ${esc(auto.join(', ') || 'nessuno')} · con approvazione: ${esc(confirm.join(', ') || 'nessuno')}</p>
    <p>Telegram: ${d.telegram_set ? (d.telegram_chat ? 'configurato' : 'token salvato, manca l\'ID della chat: scrivi al bot e ti risponderà con l\'ID da inserire') : 'non configurato'}${data.tg_error ? ` · <span class="form-error">${esc(data.tg_error)}</span>` : ''}</p>
    <p>Evento esterno (da programmi su questo PC): <code>POST ${esc(location.origin)}/api/dots/event</code> con JSON <code>{"id": "${esc(d.id)}", "key": "${esc(d.hook_key)}", "text": "…"}</code></p>`;
}

/* ------------------------------------------------------------ modulo */
function dotForm(d = {}) {
  const models = sel => S.models.map(m => `<option${m.name === sel ? ' selected' : ''}>${esc(m.name)}</option>`).join('');
  const hb = d.heartbeat || { kind: 'interval', minutes: 30 };
  const policy = d.id ? d.tools : Object.fromEntries(S.tools.filter(t => !t.risky && !t.plugin).map(t => [t.name, 'auto']));
  const opt = (v, label, cur) => `<option value="${v}"${v === cur ? ' selected' : ''}>${label}</option>`;
  return `<form class="card form" id="itemForm" data-id="${d.id || ''}">
    <h3>${d.id ? 'Modifica dot' : 'Nuovo dot'}</h3>
    <label>Nome<input type="text" name="name" required maxlength="60" value="${esc(d.name || '')}"></label>
    <label>Missione (cosa deve fare, per chi, con quali priorità)<textarea name="instructions" required rows="5" placeholder="Es. Tieni d'occhio la cartella dei documenti in arrivo: quando compare un file nuovo leggilo, salvane un riassunto e avvisami se richiede una mia azione.">${esc(d.instructions || '')}</textarea></label>
    <div class="row">
      <label>Modello leggero (routine)<select name="model_light">${models(d.model_light || $('model').value)}</select></label>
      <label>Modello grande (messaggi diretti e problemi)<select name="model_heavy"><option value="">— nessuno: usa sempre il leggero —</option>${models(d.model_heavy)}</select></label>
    </div>
    <div class="row">
      <label>Heartbeat<select name="kind">${opt('interval', 'A intervalli regolari', hb.kind)}${opt('daily', 'Ogni giorno a un orario', hb.kind)}${opt('none', 'Nessuno: solo eventi e messaggi', hb.kind)}</select></label>
      <label data-kind="interval">Ogni quanti minuti<input type="number" name="minutes" min="1" max="10080" value="${hb.minutes || 30}"></label>
      <label data-kind="daily">Orario<input type="time" name="time" value="${esc(hb.time || '08:00')}"></label>
      <label>Contesto (token)<select name="num_ctx">${[4096, 8192, 16384, 32768].map(n => opt(String(n), n.toLocaleString('it-IT'), String(d.num_ctx || 8192))).join('')}</select></label>
    </div>
    <h4>Strumenti e politica di approvazione</h4>
    <div class="tool-policy">${S.tools.map(t => `<span>${esc(t.label)}${t.risky ? ' <span class="risk" style="color:var(--danger)">⚠</span>' : ''}${t.plugin ? ' <span class="chip">plugin</span>' : ''}<small>${esc(t.info)}</small></span><select name="tool_${esc(t.name)}" aria-label="Politica per ${esc(t.label)}">${opt('off', 'Disattivato', policy[t.name] || 'off')}${opt('auto', 'Automatico', policy[t.name])}${opt('confirm', 'Chiedi conferma', policy[t.name])}</select>`).join('')}</div>
    <p class="note">«Chiedi conferma» sospende l'azione finché non approvi. Il dot ha sempre i propri strumenti per compiti, memoria e notifiche. «Esegui Python» non è isolato dal resto del PC: lascialo disattivato o su «Chiedi conferma».</p>
    <h4>Perimetro</h4>
    <p class="note">Il dot lavora nella propria cartella. Qui puoi aprirgli altre cartelle (un percorso completo per riga).</p>
    <div class="row">
      <label>Cartelle in sola lettura<textarea name="dirs_ro" rows="2" style="min-height:0">${esc((d.dirs_ro || []).join('\n'))}</textarea></label>
      <label>Cartelle in lettura e scrittura<textarea name="dirs_rw" rows="2" style="min-height:0">${esc((d.dirs_rw || []).join('\n'))}</textarea></label>
    </div>
    <label>Cartella da osservare (il dot si risveglia quando i file cambiano; facoltativa)<input type="text" name="watch_dir" value="${esc(d.watch_dir || '')}"></label>
    <h4>Telegram (facoltativo)</h4>
    <p class="note">Per parlare col dot dal telefono crea un bot con @BotFather e incolla qui il token. I messaggi passano dai server di Telegram.</p>
    <div class="row">
      <label>Token del bot<input type="password" name="telegram_token" autocomplete="off" placeholder="${d.telegram_set ? 'Token salvato: lascia vuoto per mantenerlo, scrivi - per rimuoverlo' : '123456:ABC…'}"></label>
      <label>ID della tua chat (te lo comunica il bot al primo messaggio)<input type="text" name="telegram_chat" inputmode="numeric" value="${esc(d.telegram_chat || '')}"></label>
    </div>
    <div class="buttons"><button class="btn primary" type="submit">Salva</button><button class="btn" type="button" data-act="cancel">Annulla</button></div>
  </form>`;
}

/* ------------------------------------------------------------ eventi */
$('pageBody').addEventListener('change', e => { if (P.view === 'dots' && e.target.name === 'kind') syncKind(); });

$('pageBody').addEventListener('click', async e => {
  if (P.view !== 'dots') return;
  const btn = e.target.closest('button[data-act]');
  if (!btn) return;
  const act = btn.dataset.act;
  $('pageError').hidden = true;
  try {
    if (act === 'cancel') return;
    if (act === 'close-dot') { DOT.openId = null; $('pageForm').innerHTML = ''; return; }
    if (act === 'wake-open') { await api('/api/dots/wake', { id: DOT.openId }); return loadDots(); }
    if (act === 'approve' || act === 'deny') {
      await api('/api/dots/approve', { id: DOT.openId, approval: btn.closest('.approval').dataset.approval, ok: act === 'approve' });
      return loadDots();
    }
    const dot = DOT.list.find(d => d.id === btn.closest('.card').dataset.id);
    if (!dot) return;
    if (act === 'open') return openDot(dot.id);
    if (act === 'edit') { DOT.openId = null; return openForm(dot); }
    if (act === 'wake') await api('/api/dots/wake', { id: dot.id });
    if (act === 'toggle') await api('/api/dots/toggle', { id: dot.id, enabled: !dot.enabled });
    if (act === 'delete') {
      if (!confirm(`Eliminare il dot «${dot.name}» con tutta la sua memoria, i compiti e i file della sua cartella di lavoro?`)) return;
      await api('/api/dots/delete', { id: dot.id });
      if (DOT.openId === dot.id) { DOT.openId = null; $('pageForm').innerHTML = ''; }
    }
    await loadDots();
  } catch (err) { pageError(err); }
});

$('pageBody').addEventListener('submit', async e => {
  if (P.view !== 'dots') return;
  e.preventDefault();
  const form = e.target, el = form.elements;
  $('pageError').hidden = true;
  try {
    if (form.id === 'dotSend') {
      const text = el.text.value.trim();
      if (!text) return;
      el.text.value = '';
      await api('/api/dots/message', { id: DOT.openId, text });
      return loadDots();
    }
    const lines = v => v.split('\n').map(x => x.trim()).filter(Boolean);
    const tools = {};
    S.tools.forEach(t => { const v = el['tool_' + t.name]?.value; if (v && v !== 'off') tools[t.name] = v; });
    const old = DOT.list.find(d => d.id === form.dataset.id);
    const saved = await api('/api/dots', {
      id: form.dataset.id || undefined, name: el.name.value, instructions: el.instructions.value,
      model_light: el.model_light.value, model_heavy: el.model_heavy.value, num_ctx: el.num_ctx.value,
      heartbeat: { kind: el.kind.value, minutes: el.minutes.value, time: el.time.value },
      tools, dirs_ro: lines(el.dirs_ro.value), dirs_rw: lines(el.dirs_rw.value), watch_dir: el.watch_dir.value,
      telegram_token: el.telegram_token.value, telegram_chat: el.telegram_chat.value, enabled: old ? old.enabled : true,
    });
    $('pageForm').innerHTML = '';
    await loadDots();
    if (!old) openDot(saved.dot.id);
  } catch (err) { pageError(err); }
});
