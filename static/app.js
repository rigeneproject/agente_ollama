'use strict';
const $ = id => document.getElementById(id);
const KEY = { convs: 'oa.convs', settings: 'oa.settings', current: 'oa.current' };
const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } };

const S = {
  models: [], tools: [], defaultSystem: '',
  convs: load(KEY.convs, []),
  currentId: load(KEY.current, null),
  settings: Object.assign({ model: '', system: '', temperature: 0.7, num_ctx: 8192, think: true, continuous: true, tools: {} }, load(KEY.settings, {})),
  busy: false, ctrl: null, elevated: false, liveStart: 0, open: new Set(), frame: 0,
};

const save = () => {
  try {
    localStorage.setItem(KEY.convs, JSON.stringify(S.convs));
    localStorage.setItem(KEY.current, JSON.stringify(S.currentId));
    localStorage.setItem(KEY.settings, JSON.stringify(S.settings));
  } catch { showNotice('Spazio di archiviazione del browser esaurito: elimina qualche conversazione.'); }
};
const current = () => S.convs.find(c => c.id === S.currentId);
const modelInfo = () => S.models.find(m => m.name === $('model').value);
const can = cap => { const m = modelInfo(); return !m || !m.capabilities || m.capabilities.includes(cap); };

/* ------------------------------------------------------------ markdown */
const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function inline(s) {
  const codes = [];
  s = s.replace(/`([^`\n]+)`/g, (_, c) => { codes.push(c); return '\u0000' + (codes.length - 1) + '\u0000'; });
  s = esc(s)
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*\w])\*([^*\s][^*\n]*)\*(?!\w)/g, '$1<em>$2</em>');
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => '<code>' + esc(codes[+i]) + '</code>');
}

const LI = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const FENCE = /^\s*```/;
const HEAD = /^(#{1,6})\s+(.*)/;
const TSEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const cells = row => row.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());

function md(src) {
  const lines = String(src).replace(/\r/g, '').split('\n');
  let out = '', i = 0, m;
  while (i < lines.length) {
    const line = lines[i];
    if (FENCE.test(line)) {
      const buf = []; i++;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) buf.push(lines[i++]);
      i++;
      out += '<pre><button type="button" class="btn copy">Copia</button><code>' + esc(buf.join('\n')) + '</code></pre>';
    } else if (!line.trim()) {
      i++;
    } else if ((m = line.match(HEAD))) {
      const l = Math.min(m[1].length, 4);
      out += `<h${l}>${inline(m[2])}</h${l}>`; i++;
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      out += '<hr>'; i++;
    } else if (line.includes('|') && i + 1 < lines.length && TSEP.test(lines[i + 1])) {
      let t = '<div class="table-wrap"><table><thead><tr>' + cells(line).map(c => `<th>${inline(c)}</th>`).join('') + '</tr></thead><tbody>';
      i += 2;
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
        t += '<tr>' + cells(lines[i]).map(c => `<td>${inline(c)}</td>`).join('') + '</tr>'; i++;
      }
      out += t + '</tbody></table></div>';
    } else if (/^\s*>/.test(line)) {
      const buf = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) buf.push(lines[i++].replace(/^\s*>\s?/, ''));
      out += '<blockquote>' + md(buf.join('\n')) + '</blockquote>';
    } else if ((m = line.match(LI))) {
      const base = m[1].length, ordered = /\d/.test(m[2]), items = [];
      while (i < lines.length) {
        const l = lines[i], mm = l.match(LI), indent = l.match(/^\s*/)[0].length;
        if (mm && indent <= base + 1) {
          if (/\d/.test(mm[2]) !== ordered) break;
          items.push({ text: mm[3], child: [] }); i++;
        } else if (l.trim() && indent > base) {
          items[items.length - 1].child.push(l); i++;
        } else if (!l.trim() && i + 1 < lines.length && lines[i + 1].trim() &&
                   (lines[i + 1].match(/^\s*/)[0].length > base || (LI.test(lines[i + 1]) && /\d/.test(lines[i + 1].match(LI)[2]) === ordered))) {
          i++;
        } else break;
      }
      const tag = ordered ? 'ol' : 'ul';
      out += `<${tag}>` + items.map(it => {
        let child = '';
        if (it.child.length) {
          const min = Math.min(...it.child.map(c => c.match(/^\s*/)[0].length));
          child = md(it.child.map(c => c.slice(min)).join('\n'));
        }
        return `<li>${inline(it.text)}${child}</li>`;
      }).join('') + `</${tag}>`;
    } else {
      const buf = [];
      while (i < lines.length && lines[i].trim() && !FENCE.test(lines[i]) && !HEAD.test(lines[i]) &&
             !/^\s*>/.test(lines[i]) && !(buf.length && LI.test(lines[i]))) buf.push(lines[i++]);
      out += '<p>' + buf.map(inline).join('<br>') + '</p>';
    }
  }
  return out;
}

/* ------------------------------------------------------------ rendering */
function toolLabel(name) { if (name === 'use_skill') return 'Skill'; if (name === 'task_done') return 'Lavoro concluso'; const t = S.tools.find(t => t.name === name); return t ? t.label : name; }

function renderRange(conv, from, to, streaming) {
  const msgs = conv.messages;
  let html = '';
  for (let i = from; i < to; i++) {
    const m = msgs[i], last = i === msgs.length - 1;
    if (conv.ctx && i === conv.ctx.start) {
      const key = `${conv.id}:ctx`;
      html += `<details class="compact-line" data-key="${key}"${S.open.has(key) ? ' open' : ''}><summary>Contesto compattato: i messaggi precedenti sono stati riassunti</summary><div class="md">${md(conv.ctx.summary)}</div></details>`;
    }
    if (m.role === 'user' && m.auto) {
      html += '<div class="auto-line">↻ Prosecuzione automatica</div>';
    } else if (m.role === 'user') {
      html += `<div class="msg user">${esc(m.content)}</div>`;
    } else if (m.role === 'error') {
      html += `<div class="msg error" role="alert">${esc(m.content)}</div>`;
    } else if (m.role === 'assistant') {
      html += '<div class="msg assistant">';
      if (m.thinking) {
        const key = `${conv.id}:${i}:t`;
        const live = streaming && last && !m.content;
        html += `<details class="step think" data-key="${key}"${S.open.has(key) ? ' open' : ''}><summary><span class="name">${live ? 'Sto ragionando…' : 'Ragionamento'}</span></summary><div class="body">${esc(m.thinking.trim())}</div></details>`;
      }
      if (m.content.trim()) html += `<div class="md">${md(m.content)}</div>`;
      (m.tool_calls || []).forEach((call, k) => {
        const fn = call.function || {}, res = msgs[i + 1 + k];
        const done = res && res.role === 'tool';
        const key = `${conv.id}:${i}:c${k}`;
        const args = typeof fn.arguments === 'string' ? fn.arguments : JSON.stringify(fn.arguments ?? {}, null, 2);
        const preview = Object.values(typeof fn.arguments === 'object' && fn.arguments ? fn.arguments : {}).map(v => typeof v === 'string' ? v : JSON.stringify(v)).join(' · ');
        const state = done ? (/^Errore/.test(res.content) ? 'errore' : 'fatto') : (streaming ? 'in esecuzione…' : 'interrotto');
        html += `<details class="step tool" data-key="${key}"${S.open.has(key) ? ' open' : ''}><summary>🔧 <span class="name">${esc(toolLabel(fn.name))}</span><span class="preview">${esc(preview.slice(0, 200))}</span><span class="state">${state}</span></summary><div class="body"><h5>Argomenti</h5><pre>${esc(args)}</pre>${done ? `<h5>Risultato</h5><pre>${esc(res.content)}</pre>` : ''}</div></details>`;
      });
      if (m.stats && !m.tool_calls && m.stats.eval_count) {
        const speed = m.stats.eval_duration ? ` · ${(m.stats.eval_count / (m.stats.eval_duration / 1e9)).toFixed(1)} token/s` : '';
        html += `<div class="meta">${esc(m.model || '')} · ${m.stats.eval_count} token${speed}</div>`;
      }
      html += '</div>';
    }
  }
  if (streaming) html += '<div class="typing" aria-label="Elaborazione in corso"><i></i><i></i><i></i></div>';
  return html;
}

const SUGGESTIONS = [
  'Che giorno è oggi e quanti giorni mancano a Capodanno?',
  'Cerca sul web le ultime novità su Ollama e riassumile',
  'Quanto fa 1234 × 5678 + √2?',
  'Crea un file appunti.md con una lista della spesa per una carbonara',
];

function renderAll() {
  const conv = current(), box = $('messages');
  if (!conv || !conv.messages.length) {
    box.innerHTML = `<div class="empty"><h1>Come posso aiutarti?</h1><p>Un agente che gira interamente sul tuo PC con i modelli Ollama: può cercare sul web, fare calcoli e lavorare con i file.</p><div class="suggest">${SUGGESTIONS.map(s => `<button type="button" class="btn">${esc(s)}</button>`).join('')}</div></div>`;
  } else {
    const split = S.busy ? S.liveStart : conv.messages.length;
    box.innerHTML = `<div id="past" style="display:contents">${renderRange(conv, 0, split, false)}</div><div id="live" style="display:contents">${S.busy ? renderRange(conv, split, conv.messages.length, true) : ''}</div>`;
  }
  renderConvs(); renderModes();
}

function renderLive() {
  if (S.frame) return;
  S.frame = requestAnimationFrame(() => {
    S.frame = 0;
    const conv = current(), live = $('live'), chat = $('chat');
    if (!conv || !live || !S.busy) return;
    const stick = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 80;
    live.innerHTML = renderRange(conv, S.liveStart, conv.messages.length, true);
    if (stick) chat.scrollTop = chat.scrollHeight;
  });
}

function renderConvs() {
  $('convList').innerHTML = S.convs.map(c =>
    `<div class="conv${c.id === S.currentId ? ' active' : ''}" data-id="${c.id}"><button type="button" class="title" title="${esc(c.title)}">${esc(c.title)}</button><button type="button" class="del" aria-label="Elimina conversazione" title="Elimina">✕</button></div>`).join('');
}

function renderCaps() {
  const m = modelInfo();
  if (!m) { $('caps').innerHTML = ''; return; }
  let html = m.params ? `<span class="chip">${esc(m.params)}</span>` : '';
  if (!can('tools')) html += '<span class="chip warn">senza strumenti</span>';
  else html += `<span class="chip">${enabledTools().length} strumenti attivi</span>`;
  if (m.capabilities && m.capabilities.includes('thinking')) html += '<span class="chip">ragionamento</span>';
  $('caps').innerHTML = html;
}

function showNotice(text) {
  const n = $('notice');
  n.textContent = text; n.hidden = !text;
}

/* ------------------------------------------------------------ chat */
const enabledTools = () => S.tools.filter(t => S.settings.tools[t.name] ?? t.default).map(t => t.name);

function newConv() {
  const conv = { id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), title: 'Nuova chat', messages: [] };
  S.convs.unshift(conv); S.currentId = conv.id;
  return conv;
}

function handle(conv, ev) {
  const msgs = conv.messages, last = msgs[msgs.length - 1];
  switch (ev.type) {
    case 'assistant_start': msgs.push({ role: 'assistant', content: '' }); break;
    case 'thinking': last.thinking = (last.thinking || '') + ev.text; break;
    case 'token': last.content += ev.text; break;
    case 'assistant_end':
      last.stats = ev.stats; last.model = ev.model;
      if (ev.stats && ev.stats.prompt_eval_count && ev.num_ctx) {
        conv.usage = Math.min(1, (ev.stats.prompt_eval_count + (ev.stats.eval_count || 0)) / ev.num_ctx);
        renderModes();
      }
      break;
    case 'auto_continue': msgs.push({ role: 'user', content: ev.text, auto: true }); break;
    case 'compacting': showNotice('Compatto il contesto: riassumo la parte più vecchia della conversazione…'); break;
    case 'compact': {
      // ev.keep = quanti messaggi recenti restano nel contesto; il resto è sostituito dal riassunto
      let i = msgs.length, n = ev.keep;
      while (i > 0 && n > 0) { i--; if (msgs[i].role !== 'error') n--; }
      conv.ctx = { summary: ev.summary, start: i };
      showNotice('');
      break;
    }
    case 'tool_call': {
      const a = msgs.findLast(m => m.role === 'assistant');
      (a.tool_calls ||= []).push({ function: { name: ev.name, arguments: ev.args } });
      break;
    }
    case 'tool_result': msgs.push({ role: 'tool', tool_name: ev.name, content: ev.content }); break;
    case 'notice': showNotice(ev.text); break;
    case 'error': msgs.push({ role: 'error', content: ev.text }); break;
  }
}

async function send(text) {
  text = text.trim();
  if (S.busy || !text) return;
  const model = $('model').value;
  if (!model) { showNotice('Nessun modello Ollama disponibile.'); return; }
  showNotice('');
  const conv = current() || newConv();
  if (!conv.messages.length) conv.title = text.replace(/\s+/g, ' ').slice(0, 60);
  conv.messages.push({ role: 'user', content: text });
  S.convs = [conv, ...S.convs.filter(c => c !== conv)];
  S.liveStart = conv.messages.length;
  S.busy = true; S.ctrl = new AbortController();
  setBusyUi(); renderAll();
  $('chat').scrollTop = $('chat').scrollHeight;

  const body = {
    model,
    summary: conv.ctx ? conv.ctx.summary : '',
    continuous: S.settings.continuous,
    elevated: S.elevated,
    messages: conv.messages.slice(conv.ctx ? conv.ctx.start : 0).filter(m => m.role !== 'error')
      .map(({ role, content, tool_calls, tool_name }) => ({ role, content, tool_calls, tool_name })),
    tools: can('tools') ? enabledTools() : [],
    tools_ok: can('tools'),
    system: S.settings.system,
    temperature: S.settings.temperature,
    num_ctx: S.settings.num_ctx,
    think: (modelInfo()?.capabilities || []).includes('thinking') ? S.settings.think : null,
  };
  try {
    const res = await fetch('/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: S.ctrl.signal });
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
        if (line.trim()) handle(conv, JSON.parse(line));
      }
      renderLive();
    }
  } catch (e) {
    if (e.name !== 'AbortError') conv.messages.push({ role: 'error', content: e.message === 'Failed to fetch' ? 'Server dell\'agente non raggiungibile.' : e.message });
  } finally {
    const last = conv.messages[conv.messages.length - 1];
    if (last && last.role === 'assistant' && !last.content && !last.thinking && !last.tool_calls) conv.messages.pop();
    S.busy = false; S.ctrl = null;
    const chat = $('chat'), stick = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 80;
    setBusyUi(); save(); renderAll();
    if (stick) chat.scrollTop = chat.scrollHeight;
    $('input').focus();
  }
}

function renderModes() {
  const c = $('contBtn'), e = $('elevBtn'), conv = current();
  c.setAttribute('aria-pressed', String(!!S.settings.continuous));
  e.setAttribute('aria-pressed', String(S.elevated));
  e.textContent = (S.elevated ? '🔓' : '🔒') + ' Permessi elevati' + (S.elevated ? ' attivi' : '');
  $('ctxInfo').textContent = conv && conv.usage ? `Contesto ${Math.round(conv.usage * 100)}%` : '';
}

function setBusyUi() {
  const b = $('send');
  b.textContent = S.busy ? 'Stop' : 'Invia';
  b.classList.toggle('stop', S.busy);
  b.classList.toggle('primary', !S.busy);
}

/* ------------------------------------------------------------ impostazioni */
function renderSettings() {
  $('toolList').innerHTML = S.tools.map(t =>
    `<label class="check"><input type="checkbox" data-tool="${t.name}"${(S.settings.tools[t.name] ?? t.default) ? ' checked' : ''}><span>${esc(t.label)}${t.risky ? ' <span class="risk">⚠</span>' : ''}${t.plugin ? ' <span class="chip">plugin</span>' : ''}<small${t.risky ? ' class="risk"' : ''}>${esc(t.info)}</small></span></label>`).join('');
  $('think').checked = S.settings.think;
  $('temperature').value = S.settings.temperature;
  $('tempOut').textContent = Number(S.settings.temperature).toFixed(1);
  $('numCtx').value = String(S.settings.num_ctx);
  $('system').value = S.settings.system;
  $('system').placeholder = S.defaultSystem || $('system').placeholder;
}

async function loadModels() {
  const banner = $('banner');
  try {
    const res = await fetch('/api/models');
    const data = await res.json();
    if (!res.ok) throw new Error(data.error);
    S.models = data.models;
    $('hostInfo').textContent = 'Ollama: ' + data.host;
    if (!S.models.length) throw new Error('Ollama è attivo ma non ha modelli installati. Scaricane uno, ad esempio: ollama pull qwen3:4b, oppure collega un servizio nella sezione Modelli online.');
    banner.hidden = true;
  } catch (e) {
    S.models = [];
    banner.innerHTML = esc(e.message || 'Ollama non raggiungibile.') + ' <button type="button" class="btn" id="retry">Riprova</button>';
    banner.hidden = false;
  }
  const sel = $('model');
  const option = m => `<option value="${esc(m.name)}">${esc(m.online ? m.label + ' · ' + m.params : m.name)}${m.capabilities && !m.capabilities.includes('tools') ? ' (senza strumenti)' : ''}</option>`;
  const local = S.models.filter(m => !m.online), online = S.models.filter(m => m.online);
  sel.innerHTML = online.length
    ? `<optgroup label="Locali (Ollama)">${local.map(option).join('')}</optgroup><optgroup label="Online">${online.map(option).join('')}</optgroup>`
    : local.map(option).join('');
  if (S.models.some(m => m.name === S.settings.model)) sel.value = S.settings.model;
  S.settings.model = sel.value;
  renderCaps();
}

async function loadTools() {
  try {
    const data = await (await fetch('/api/tools')).json();
    S.tools = data.tools; S.defaultSystem = data.default_system;
    $('workspaceInfo').textContent = 'L\'agente può leggere e scrivere file in ' + data.workspace + ' e nelle cartelle che aggiungi qui (sottocartelle comprese).';
    loadFolders();
  } catch { /* il banner dei modelli segnalerà il problema */ }
  renderSettings(); renderCaps();
}

async function loadFolders() {
  try {
    const data = await (await fetch('/api/folders')).json();
    $('folderList').innerHTML = data.folders.map(f =>
      `<div class="folder"><span title="${esc(f)}">${esc(f)}</span><button type="button" class="icon-btn" data-folder="${esc(f)}" aria-label="Rimuovi ${esc(f)}" title="Rimuovi">✕</button></div>`).join('');
  } catch { /* server non raggiungibile */ }
}

async function changeFolder(url, path) {
  const err = $('folderError');
  err.hidden = true;
  const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path }) });
  if (!res.ok) { err.textContent = (await res.json().catch(() => ({}))).error || 'Operazione non riuscita.'; err.hidden = false; }
  await loadFolders();
  return res.ok;
}

async function init() {
  if (!current()) S.currentId = S.convs[0]?.id ?? null;
  renderAll(); setBusyUi();
  await loadTools();
  await loadModels();
  renderAll();
}

/* ------------------------------------------------------------ eventi */
const input = $('input');
const autosize = () => { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 200) + 'px'; input.style.overflowY = input.scrollHeight > 200 ? 'auto' : 'hidden'; };
input.addEventListener('input', autosize);
input.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); $('composer').requestSubmit(); }
});
$('composer').addEventListener('submit', e => {
  e.preventDefault();
  if (S.busy) { S.ctrl?.abort(); return; }
  const text = input.value;
  if (!text.trim()) return;
  input.value = ''; autosize();
  send(text);
});

$('contBtn').addEventListener('click', () => { S.settings.continuous = !S.settings.continuous; save(); renderModes(); });
$('elevBtn').addEventListener('click', () => {
  if (!S.elevated && !confirm('Con i permessi elevati l\'agente può leggere, creare e sovrascrivere file in qualunque cartella del computer, non solo in quelle consentite.\n\nRestano attivi finché non li disattivi o non ricarichi la pagina. Attivarli?')) return;
  S.elevated = !S.elevated; renderModes();
});

$('newChat').addEventListener('click', () => {
  if (S.busy) return;
  const empty = S.convs.find(c => !c.messages.length);
  if (empty) S.currentId = empty.id; else newConv();
  $('app').classList.remove('side-open');
  save(); renderAll(); input.focus();
});
$('convList').addEventListener('click', e => {
  const row = e.target.closest('.conv');
  if (!row || S.busy) return;
  if (e.target.closest('.del')) {
    if (!confirm('Eliminare questa conversazione?')) return;
    S.convs = S.convs.filter(c => c.id !== row.dataset.id);
    if (S.currentId === row.dataset.id) S.currentId = S.convs[0]?.id ?? null;
  } else {
    S.currentId = row.dataset.id;
    $('app').classList.remove('side-open');
  }
  save(); renderAll();
  $('chat').scrollTop = $('chat').scrollHeight;
});
$('messages').addEventListener('click', e => {
  const copy = e.target.closest('.copy'), sug = e.target.closest('.suggest button');
  if (copy) {
    navigator.clipboard.writeText(copy.parentElement.querySelector('code').textContent)
      .then(() => { copy.textContent = 'Copiato'; setTimeout(() => { copy.textContent = 'Copia'; }, 1500); });
  } else if (sug) send(sug.textContent);
});
document.addEventListener('toggle', e => {
  const key = e.target.dataset && e.target.dataset.key;
  if (key) e.target.open ? S.open.add(key) : S.open.delete(key);
}, true);

$('model').addEventListener('change', () => { S.settings.model = $('model').value; save(); renderCaps(); });
$('banner').addEventListener('click', e => { if (e.target.id === 'retry') loadModels(); });
document.querySelectorAll('.menu-btn').forEach(b => b.addEventListener('click', () => $('app').classList.toggle('side-open')));
document.querySelector('main').addEventListener('click', e => { if (!e.target.closest('.menu-btn')) $('app').classList.remove('side-open'); });

const toggleSettings = show => {
  $('settings').hidden = !show;
  $('settingsBtn').setAttribute('aria-expanded', String(show));
};
$('settingsBtn').addEventListener('click', () => toggleSettings($('settings').hidden));
$('closeSettings').addEventListener('click', () => toggleSettings(false));
$('toolList').addEventListener('change', e => {
  const name = e.target.dataset.tool;
  if (!name) return;
  S.settings.tools[name] = e.target.checked; save(); renderCaps();
});
$('folderForm').addEventListener('submit', async e => {
  e.preventDefault();
  const path = $('folderPath').value.trim();
  if (path && await changeFolder('/api/folders', path)) $('folderPath').value = '';
});
$('folderList').addEventListener('click', e => {
  const b = e.target.closest('button[data-folder]');
  if (b) changeFolder('/api/folders/delete', b.dataset.folder);
});
$('think').addEventListener('change', e => { S.settings.think = e.target.checked; save(); });
$('temperature').addEventListener('input', e => {
  S.settings.temperature = Number(e.target.value);
  $('tempOut').textContent = S.settings.temperature.toFixed(1); save();
});
$('numCtx').addEventListener('change', e => { S.settings.num_ctx = Number(e.target.value); save(); });
$('system').addEventListener('input', e => { S.settings.system = e.target.value; save(); });

init();
