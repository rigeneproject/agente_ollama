"""Dot: agenti AI proattivi e sempre attivi.

Un dot unisce un modello Ollama a un'architettura persistente e guidata dagli eventi:
  1. ciclo asincrono: heartbeat (intervallo/orario) ed eventi (file, webhook locale, messaggi);
  2. memoria su disco: diario (episodica), note ricercabili (semantica), registro dei compiti;
  3. strumenti: quelli dell'agente, i plugin e strumenti propri (memoria, compiti, notifiche);
  4. perimetro ristretto: cartella di lavoro propria + cartelle extra in sola lettura o scrittura;
  5. approvazione umana: gli strumenti marcati «chiedi conferma» sospendono l'azione;
  6. contesto: ogni risveglio parte da uno stato compatto; il diario vecchio viene riassunto;
     modello leggero per la routine, modello grande su richiesta (escalation);
  7. canale asincrono: messaggi nell'interfaccia e, se configurato, bot Telegram.

Dati di ogni dot in data/dots/<id>/: dot.json, state.json, log.jsonl, messages.jsonl,
memory/ (vault di note: Notes/, Categories/, Daily/), workspace/."""

import datetime
import json
import queue
import re
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import agent
import connectors
import tools

DIR = Path(__file__).resolve().parent / "data" / "dots"
DIR.mkdir(parents=True, exist_ok=True)

RECENT = 8            # risvegli recenti mostrati per intero al modello
COMPACT_AFTER = 24    # oltre questa soglia il diario più vecchio viene riassunto
STATUSES = ("aperto", "in_attesa", "completato")
ROUTINE = ("heartbeat", "file", "webhook", "manual")
DIRECT = ("message", "scheduled")   # richieste dirette dell'utente: usano il modello grande, l'esito va in chat

_lock = threading.RLock()
_events = queue.Queue()
_queued = set()                 # (dot_id, tipo) già in coda, per non accodare doppioni
_running = {"id": None, "event": ""}
_live = {}                      # avanzamento del risveglio in corso, mostrato nella chat
_stop = set()                   # dot di cui l'utente ha chiesto di interrompere il risveglio
CHAT_CONTEXT = 12               # messaggi recenti della conversazione mostrati al modello


class Stopped(Exception):
    """Risveglio interrotto dall'utente."""


def _now():
    return datetime.datetime.now().replace(microsecond=0)


# ------------------------------------------------------------------ archivio

def _path(dot_id, name=""):
    if not re.fullmatch(r"[a-z0-9]{6,20}", str(dot_id or "")):
        raise ValueError("Dot inesistente.")
    return DIR / dot_id / name


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _append_jsonl(path, item):
    with _lock, open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(item, ensure_ascii=False) + "\n")


def _read_jsonl(path):
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


def get(dot_id):
    try:
        return _read_json(_path(dot_id, "dot.json"), None)
    except ValueError:
        return None


def _all():
    dots = [_read_json(p / "dot.json", None) for p in sorted(DIR.iterdir()) if p.is_dir()]
    return sorted((d for d in dots if d), key=lambda d: d.get("created", ""))


def _state(dot_id):
    state = _read_json(_path(dot_id, "state.json"), {})
    for key, default in (("tasks", []), ("approvals", []), ("summary", ""), ("summarized", 0),
                         ("next_run", None), ("tg_offset", 0), ("snapshot", None), ("seq", 0), ("tg_error", ""), ("chat_seen", 0)):
        state.setdefault(key, default)
    return state


def _update_state(dot_id, change):
    """Legge, modifica e salva lo stato in modo atomico rispetto agli altri thread."""
    with _lock:
        state = _state(dot_id)
        result = change(state)
        _write_json(_path(dot_id, "state.json"), state)
        return result


# ------------------------------------------------------------- configurazione

def _next_heartbeat(dot, after):
    hb = dot.get("heartbeat") or {}
    if hb.get("kind") == "interval":
        return after + datetime.timedelta(minutes=hb["minutes"])
    if hb.get("kind") == "daily":
        hour, minute = map(int, hb["time"].split(":"))
        candidate = after.replace(hour=hour, minute=minute, second=0)
        return candidate if candidate > after else candidate + datetime.timedelta(days=1)
    return None


def _schedule(dot):
    nxt = _next_heartbeat(dot, _now()) if dot.get("enabled") else None
    _update_state(dot["id"], lambda s: s.update(next_run=nxt.isoformat() if nxt else None))


def _public(dot):
    state = _state(dot["id"])
    view = {k: v for k, v in dot.items() if k != "telegram_token"}
    view.update(
        connectors=connectors.public(dot.get("connectors")),
        full_access=bool(dot.get("full_access")),
        telegram_set=bool(dot.get("telegram_token")),
        running=_running["id"] == dot["id"],
        running_event=_running["event"] if _running["id"] == dot["id"] else "",
        queued=sum(1 for d, _ in _queued if d == dot["id"]),
        next_run=state["next_run"],
        open_tasks=sum(1 for t in state["tasks"] if t["status"] != "completato"),
        pending=sum(1 for a in state["approvals"] if a["status"] == "pending"),
        workspace=str(_path(dot["id"], "workspace")),
    )
    return view


def list_dots():
    return [_public(d) for d in _all()]


def detail(dot_id):
    dot = get(dot_id)
    if not dot:
        raise ValueError("Dot inesistente.")
    state = _state(dot_id)
    approvals = sorted(state["approvals"], key=lambda a: (a["status"] != "pending", a["created"]), reverse=False)
    pending = [a for a in approvals if a["status"] == "pending"]
    resolved = sorted((a for a in approvals if a["status"] != "pending"), key=lambda a: a.get("resolved", ""), reverse=True)[:8]
    messages = _read_jsonl(_path(dot_id, "messages.jsonl"))
    first = max(0, len(messages) - 200)
    live = dict(_live, steps=list(_live.get("steps", []))) if _running["id"] == dot_id and _live else None
    return {
        "dot": _public(dot),
        "tasks": state["tasks"],
        "approvals": pending + resolved,
        "messages": [dict(m, i=first + k) for k, m in enumerate(messages[first:])],
        "chat_seen": state["chat_seen"],
        "live": live,
        "log": _read_jsonl(_path(dot_id, "log.jsonl"))[-30:][::-1],
        "notes": _notes(dot_id),
        "vault": str(_path(dot_id, "memory")),
        "summary": state["summary"],
        "tg_error": state["tg_error"],
    }


def save_dot(data):
    name = " ".join(str(data.get("name") or "").split())[:60]
    instructions = str(data.get("instructions") or "").strip()
    model_light = str(data.get("model_light") or "").strip()
    if not name or not instructions or not model_light:
        raise ValueError("Servono nome, missione e modello.")

    hb_in = data.get("heartbeat") or {}
    heartbeat = {"kind": hb_in.get("kind") if hb_in.get("kind") in ("interval", "daily") else "none"}
    if heartbeat["kind"] == "interval":
        try:
            heartbeat["minutes"] = max(1, min(60 * 24 * 7, int(hb_in.get("minutes"))))
        except (TypeError, ValueError):
            raise ValueError("Indica ogni quanti minuti il dot deve risvegliarsi.") from None
    elif heartbeat["kind"] == "daily":
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(hb_in.get("time") or "")):
            raise ValueError("Orario del risveglio non valido (formato HH:MM).")
        heartbeat["time"] = hb_in["time"]

    registry = tools.all_tools()
    policy = {n: v for n, v in (data.get("tools") or {}).items() if n in registry and v in ("auto", "confirm")}

    def dirs(key):
        out = []
        for raw in data.get(key) or []:
            if str(raw).strip():
                out.append(str(tools.validate_dir(raw)))
        return out

    dirs_ro, dirs_rw = dirs("dirs_ro"), dirs("dirs_rw")
    watch = str(tools.validate_dir(data["watch_dir"])) if str(data.get("watch_dir") or "").strip() else ""

    with _lock:
        current = get(data.get("id")) if data.get("id") else None
        dot = current or {"id": uuid.uuid4().hex[:10], "created": _now().isoformat(),
                          "hook_key": secrets.token_urlsafe(18), "telegram_token": ""}
        token = str(data.get("telegram_token") or "").strip()
        if token == "-":
            dot["telegram_token"] = ""
        elif token:
            if not re.fullmatch(r"\d+:[\w-]{20,}", token):
                raise ValueError("Il token del bot Telegram non ha il formato atteso (numero:lettere).")
            dot["telegram_token"] = token
        chat = str(data.get("telegram_chat") or "").strip()
        if chat and not re.fullmatch(r"-?\d+", chat):
            raise ValueError("L'ID della chat Telegram deve essere un numero.")
        try:
            num_ctx = max(2048, min(131072, int(data.get("num_ctx") or 8192)))
        except (TypeError, ValueError):
            num_ctx = 8192
        if "connectors" in data:
            dot["connectors"] = connectors.clean(data.get("connectors"), dot.get("connectors"))
        dot.update(name=name, instructions=instructions, model_light=model_light,
                   model_heavy=str(data.get("model_heavy") or "").strip(), heartbeat=heartbeat,
                   tools=policy, dirs_ro=dirs_ro, dirs_rw=dirs_rw, watch_dir=watch,
                   telegram_chat=chat, num_ctx=num_ctx, enabled=data.get("enabled") is not False)
        folder = _path(dot["id"])
        (folder / "workspace").mkdir(parents=True, exist_ok=True)
        (folder / "memory").mkdir(exist_ok=True)
        _write_json(folder / "dot.json", dot)
        _update_state(dot["id"], lambda s: s.update(snapshot=None))
        _schedule(dot)
    return _public(dot)


def set_enabled(dot_id, on):
    with _lock:
        dot = get(dot_id)
        if not dot:
            raise ValueError("Dot inesistente.")
        dot["enabled"] = bool(on)
        _write_json(_path(dot_id, "dot.json"), dot)
        _schedule(dot)


def set_access(dot_id, on):
    """Permessi totali: file in tutto il computer, Python e tutti gli strumenti, senza perimetro."""
    with _lock:
        dot = get(dot_id)
        if not dot:
            raise ValueError("Dot inesistente.")
        dot["full_access"] = bool(on)
        _write_json(_path(dot_id, "dot.json"), dot)


def scheduled(dot_id, text, name=""):
    """Attività pianificata: consegna la richiesta al dot, che la esegue appena è libero."""
    dot = get(dot_id)
    if not dot:
        raise ValueError("Il dot a cui era destinata l'attività non esiste più.")
    if not dot.get("enabled"):
        raise ValueError(f"Il dot «{dot['name']}» è in pausa: l'attività non è stata eseguita.")
    _enqueue(dot_id, {"kind": "scheduled", "text": str(text)[:8000], "task": str(name)[:80]})
    return (f"Richiesta consegnata al dot «{dot['name']}», che la esegue appena è libero: "
            "l'esito compare nella sua chat e nel suo diario.")


def delete_dot(dot_id):
    with _lock:
        folder = _path(dot_id)
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)


# --------------------------------------------------------------------- eventi

def _enqueue(dot_id, event, dedupe=False):
    key = (dot_id, event["kind"])
    with _lock:
        if dedupe and key in _queued:
            return
        _queued.add(key)
    _events.put((dot_id, event))


def wake(dot_id):
    if not get(dot_id):
        raise ValueError("Dot inesistente.")
    _enqueue(dot_id, {"kind": "manual"}, dedupe=True)


def post_message(dot_id, text, via="web"):
    text = str(text or "").strip()
    if not get(dot_id):
        raise ValueError("Dot inesistente.")
    if not text:
        raise ValueError("Scrivi un messaggio.")
    _append_jsonl(_path(dot_id, "messages.jsonl"),
                  {"time": _now().isoformat(), "role": "user", "text": text[:8000], "via": via})
    _enqueue(dot_id, {"kind": "message", "via": via}, dedupe=True)


def stop(dot_id):
    """Interrompe il risveglio in corso di questo dot (se ce n'è uno)."""
    if _running["id"] != dot_id:
        raise ValueError("Il dot non sta lavorando in questo momento.")
    _stop.add(dot_id)


def clear_chat(dot_id):
    """Svuota la conversazione; memoria, compiti e diario restano."""
    if not get(dot_id):
        raise ValueError("Dot inesistente.")
    with _lock:
        _path(dot_id, "messages.jsonl").unlink(missing_ok=True)
        _update_state(dot_id, lambda s: s.update(chat_seen=0))


def webhook(data):
    """Evento esterno: POST /api/dots/event con {"id", "key", "text"} da un programma su questo PC."""
    dot = get(data.get("id"))
    if not dot or not secrets.compare_digest(str(data.get("key") or ""), dot["hook_key"]):
        raise ValueError("Dot o chiave non validi.")
    text = str(data.get("text") or "").strip() or json.dumps(data.get("payload"), ensure_ascii=False)
    _enqueue(dot["id"], {"kind": "webhook", "text": text[:6000]})


def resolve_approval(dot_id, approval_id, ok):
    def change(state):
        for item in state["approvals"]:
            if item["id"] == str(approval_id).upper() and item["status"] == "pending":
                item["status"] = "approved" if ok else "denied"
                item["resolved"] = _now().isoformat()
                return True
        return False

    if not get(dot_id):
        raise ValueError("Dot inesistente.")
    if not _update_state(dot_id, change):
        raise ValueError("Richiesta di approvazione non trovata o già risolta.")
    _enqueue(dot_id, {"kind": "approval", "approval": str(approval_id).upper(), "ok": bool(ok)})


# ------------------------------------------------------------------- telegram

def _telegram(token, method, params=None, document=None, timeout=20):
    """Chiama la Bot API. Restituisce (risultato, errore): il token non finisce mai nei messaggi d'errore."""
    url = f"https://api.telegram.org/bot{token}/{method}"
    try:
        if document:
            boundary = uuid.uuid4().hex
            body = b""
            for key, value in (params or {}).items():
                body += f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
            filename = document[0].replace('"', "").replace("\r", "").replace("\n", "")
            body += (f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{filename}"\r\n'
                     "Content-Type: application/octet-stream\r\n\r\n").encode() + document[1] + f"\r\n--{boundary}--\r\n".encode()
            req = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        else:
            req = urllib.request.Request(url, data=urllib.parse.urlencode(params or {}).encode())
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        return (data.get("result"), "") if data.get("ok") else (None, str(data.get("description", "risposta non valida")))
    except urllib.error.HTTPError as exc:
        hints = {401: "token non valido", 404: "token non valido", 403: "il bot non può scrivere a questa chat (scrivigli prima tu)"}
        return None, f"Telegram ha risposto {exc.code}: {hints.get(exc.code, 'richiesta rifiutata')}"
    except Exception as exc:
        return None, f"Telegram non raggiungibile ({type(exc).__name__})"


def _send_user(dot, text, kind="message", **meta):
    """Canale verso l'utente: sempre nella casella dell'interfaccia, e su Telegram se configurato."""
    text = str(text).strip()
    if not text:
        return
    _append_jsonl(_path(dot["id"], "messages.jsonl"),
                  dict({"time": _now().isoformat(), "role": "dot", "text": text[:8000], "kind": kind}, **meta))
    if dot.get("telegram_token") and dot.get("telegram_chat"):
        _, error = _telegram(dot["telegram_token"], "sendMessage",
                             {"chat_id": dot["telegram_chat"], "text": f"[{dot['name']}] {text}"[:4000]})
        _update_state(dot["id"], lambda s: s.update(tg_error=error))


def _poll_telegram(dot):
    state = _state(dot["id"])
    updates, error = _telegram(dot["telegram_token"], "getUpdates",
                               {"offset": state["tg_offset"], "timeout": 0, "allowed_updates": '["message"]'}, timeout=15)
    if error != state["tg_error"]:
        _update_state(dot["id"], lambda s: s.update(tg_error=error))
    for update in updates or []:
        _update_state(dot["id"], lambda s, u=update: s.update(tg_offset=u["update_id"] + 1))
        message = update.get("message") or {}
        text, chat = (message.get("text") or "").strip(), str((message.get("chat") or {}).get("id", ""))
        if not text or not chat:
            continue
        if chat != dot.get("telegram_chat"):
            # chat non autorizzata: comunica solo l'ID da inserire nelle impostazioni, senza eseguire nulla
            _telegram(dot["telegram_token"], "sendMessage", {"chat_id": chat, "text":
                      f"Questa chat non è autorizzata. Se sei il proprietario, inserisci l'ID {chat} nelle impostazioni del dot «{dot['name']}»."})
            continue
        answer = re.fullmatch(r"(s[iì]|ok|no)\s+#?(a\d+)", text, re.I)
        if answer:
            try:
                resolve_approval(dot["id"], answer.group(2), answer.group(1).lower() != "no")
                reply = "Ricevuto."
            except ValueError as exc:
                reply = str(exc)
            _telegram(dot["telegram_token"], "sendMessage", {"chat_id": chat, "text": reply})
        elif text == "/start":
            _telegram(dot["telegram_token"], "sendMessage", {"chat_id": chat, "text":
                      f"Ciao, sono il dot «{dot['name']}». Scrivimi qui le tue richieste; per le approvazioni rispondi «sì A1» o «no A1»."})
        else:
            post_message(dot["id"], text, via="telegram")


# --------------------------------------------------------------------- memoria

# La memoria di ogni dot è un vault di note Markdown collegate, apribile anche con Obsidian
# (schema ispirato al vault di kepano): Notes/ una nota per fatto, Categories/ una pagina per
# categoria, Daily/ il diario giorno per giorno. Le note si collegano con [[Titolo]].

def _vault(dot_id):
    root = _path(dot_id, "memory")
    for sub in ("Notes", "Categories", "Daily"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    for old in root.glob("*.md"):          # note nel vecchio formato: "# Titolo" sulla prima riga
        try:
            first, _, body = old.read_text(encoding="utf-8", errors="replace").partition("\n")
            target = root / "Notes" / f"{_note_name(first.lstrip('# ').strip() or old.stem)}.md"
            if not target.exists():
                day = datetime.date.fromtimestamp(old.stat().st_mtime).isoformat()
                target.write_text(f"---\ncreated: {day}\nupdated: {day}\n---\n\n{body.strip()}\n", encoding="utf-8")
            old.unlink()
        except OSError:
            pass
    return root


def _note_name(title):
    """Titolo → nome di file valido su ogni sistema e nei [[collegamenti]]."""
    name = re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]+', " ", str(title or ""))
    return " ".join(name.split()).strip(". ")[:80]


def _split_note(text):
    match = re.match(r"^\ufeff?---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)$", text, re.S)
    return (match.group(1), match.group(2)) if match else ("", text)


def _notes(dot_id):
    notes = []
    for path in sorted((_vault(dot_id) / "Notes").glob("*.md"), key=lambda p: p.stem.lower()):
        try:
            front, body = _split_note(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        block = re.search(r"^categories:(.*?)(?=^\S|\Z)", front, re.S | re.M)
        cats = re.findall(r"\[\[(.+?)\]\]", block.group(1)) if block else []
        updated = re.search(r"^updated:\s*(\S+)", front, re.M)
        notes.append({"title": path.stem, "content": body.strip(), "category": cats[0] if cats else "",
                      "updated": updated.group(1) if updated else "",
                      "links": sorted({_note_name(l.split("|")[0].split("#")[0]) for l in re.findall(r"\[\[(.+?)\]\]", body)} - {""})})
    return notes


def _find_note(dot_id, title):
    wanted = _note_name(title).lower()
    return next((n for n in _notes(dot_id) if n["title"].lower() == wanted), None)


def _memory_save(dot_id, title, content, category=""):
    name, content = _note_name(title), str(content or "").strip()[:6000]
    if not name or not content:
        return "Errore: servono un titolo e un contenuto."
    root, today = _vault(dot_id), datetime.date.today().isoformat()
    category = _note_name(category)[:40]
    existing = _find_note(dot_id, name)
    path = root / "Notes" / f"{existing['title'] if existing else name}.md"
    front = ""
    if existing:
        front, _ = _split_note(path.read_text(encoding="utf-8", errors="replace"))
        category = category or existing["category"]
    # si conservano le altre proprietà che l'utente può aver aggiunto da Obsidian
    front = re.sub(r"^(categories:.*?(?=^\S|\Z)|updated:.*?$\n?)", "", front, flags=re.S | re.M).strip()
    if not re.search(r"^created:", front, re.M):
        front = (front + f"\ncreated: {today}").strip()
    if category:
        front = f'categories:\n  - "[[{category}]]"\n' + front
        page = root / "Categories" / f"{category}.md"
        if not page.exists():
            page.write_text(f"Categoria della memoria del dot. Le note di questa categoria la citano nella proprietà `categories`: "
                            f"in Obsidian le trovi nei collegamenti in entrata di questa pagina.\n", encoding="utf-8")
    path.write_text(f"---\n{front}\nupdated: {today}\n---\n\n{content}\n", encoding="utf-8")
    missing = [l for l in (_find_note(dot_id, name) or {}).get("links", []) if not _find_note(dot_id, l)]
    return (f"Nota «{path.stem}» {'aggiornata' if existing else 'salvata'} in memoria"
            + (f" (categoria: {category})" if category else "") + "."
            + (f" Collegamenti a note che non esistono ancora: {', '.join(missing)}." if missing else ""))


def _backlinks(notes, title):
    return [n["title"] for n in notes if title.lower() in (l.lower() for l in n["links"])]


def _memory_search(dot_id, query):
    words = [w for w in re.findall(r"\w{3,}", str(query or "").lower())]
    notes, scored = _notes(dot_id), []
    for note in notes:
        head = (note["title"] + " " + note["category"]).lower()
        hay = head + " " + note["content"].lower()
        score = sum(hay.count(w) for w in words) + 3 * sum(w in head for w in words)
        if score:
            scored.append((score, note))
    if not scored:
        return "Nessuna nota trovata per questa ricerca."
    scored.sort(key=lambda x: -x[0])
    out = []
    for _, n in scored[:3]:
        related = sorted(set(n["links"]) | set(_backlinks(notes, n["title"])))
        out.append(f"## {n['title']}" + (f" (categoria: {n['category']})" if n["category"] else "") + f"\n{n['content'][:1500]}"
                   + (f"\nNote collegate: {', '.join(related)}" if related else ""))
    if len(scored) > 3:
        out.append("Altre note pertinenti (aprile con memory_read): " + ", ".join(n["title"] for _, n in scored[3:10]))
    return "\n\n".join(out)


def _memory_read(dot_id, title):
    note = _find_note(dot_id, title)
    if not note:
        titles = ", ".join(n["title"] for n in _notes(dot_id)[:60]) or "nessuna"
        return f"Errore: nessuna nota intitolata «{title}». Note esistenti: {titles}."
    back = _backlinks(_notes(dot_id), note["title"])
    return (f"# {note['title']}" + (f"\nCategoria: {note['category']}" if note["category"] else "")
            + (f"\nAggiornata: {note['updated']}" if note["updated"] else "") + f"\n\n{note['content']}"
            + (f"\n\nNote che citano questa: {', '.join(back)}" if back else ""))


def _daily(dot_id, entry):
    """Diario leggibile: una pagina al giorno con il resoconto di ogni risveglio."""
    try:
        path = _vault(dot_id) / "Daily" / f"{entry['time'][:10]}.md"
        text = (entry.get("output") or entry.get("error") or "(nessun resoconto)").strip()
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"## {entry['time'][11:16]} · {entry['kind']}\n\n{text[:3000]}\n\n")
    except OSError:
        pass


# ------------------------------------------------------------ strumenti propri

def _schema(name, description, properties=None, required=None):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties or {}, "required": required or []}}}


def _dot_tools(dot, flags, allow_escalate):
    dot_id = dot["id"]

    def task_add(title, note=""):
        def change(state):
            state["seq"] += 1
            state["tasks"].append({"id": state["seq"], "title": " ".join(str(title).split())[:160], "status": "aperto",
                                   "note": str(note or "")[:600], "updated": _now().isoformat()})
            return state["seq"]
        return f"Compito #{_update_state(dot_id, change)} creato."

    def task_update(id, status="", note=""):
        def change(state):
            for task in state["tasks"]:
                if str(task["id"]) == str(id).lstrip("#"):
                    if status:
                        if status not in STATUSES:
                            return f"Errore: stato non valido. Usa uno tra: {', '.join(STATUSES)}."
                        task["status"] = status
                    if note:
                        task["note"] = str(note)[:600]
                    task["updated"] = _now().isoformat()
                    return f"Compito #{task['id']} aggiornato ({task['status']})."
            return f"Errore: compito #{id} inesistente."
        return _update_state(dot_id, change)

    def notify(text):
        _send_user(dot, text, kind="notify")
        return "Messaggio inviato all'utente."

    def send_file(path, caption=""):
        target = tools._safe_path(path)
        if not target.is_file():
            return "Errore: file non trovato."
        if target.stat().st_size > 20_000_000:
            return "Errore: file troppo grande (massimo 20 MB)."
        note = f"📎 File pronto: {target}" + (f" — {caption}" if caption else "")
        _append_jsonl(_path(dot_id, "messages.jsonl"), {"time": _now().isoformat(), "role": "dot", "text": note, "kind": "file"})
        if dot.get("telegram_token") and dot.get("telegram_chat"):
            _, error = _telegram(dot["telegram_token"], "sendDocument",
                                 {"chat_id": dot["telegram_chat"], "caption": str(caption)[:900]},
                                 document=(target.name, target.read_bytes()), timeout=60)
            if error:
                return f"File segnalato nell'interfaccia, ma l'invio su Telegram è fallito: {error}"
            return "File inviato all'utente su Telegram e segnalato nell'interfaccia."
        return "File segnalato all'utente nell'interfaccia (Telegram non configurato)."

    def escalate(reason):
        flags["escalate"] = str(reason)[:500]
        return "Richiesta registrata: il modello più capace riprenderà questo risveglio. Concludi ora con una frase."

    def entry(fn, schema):
        return {"fn": fn, "schema": schema}

    extra = {
        "task_add": entry(task_add, _schema("task_add", "Registra un nuovo compito da portare avanti nei prossimi risvegli.",
            {"title": {"type": "string", "description": "Cosa va fatto"}, "note": {"type": "string", "description": "Dettagli utili (facoltativo)"}}, ["title"])),
        "task_update": entry(task_update, _schema("task_update", "Aggiorna lo stato o la nota di un compito esistente.",
            {"id": {"type": "integer", "description": "Numero del compito"},
             "status": {"type": "string", "enum": list(STATUSES), "description": "Nuovo stato"},
             "note": {"type": "string", "description": "Avanzamento o motivo dell'attesa"}}, ["id"])),
        "memory_save": entry(lambda title, content, category="": _memory_save(dot_id, title, content, category),
            _schema("memory_save", "Salva o aggiorna una nota duratura in memoria (fatti sull'utente, preferenze, conoscenze di progetto). Una nota per argomento.",
            {"title": {"type": "string", "description": "Titolo breve e specifico; lo stesso titolo aggiorna la nota"},
             "content": {"type": "string", "description": "Contenuto della nota. Per collegarla a un'altra nota scrivi [[Titolo dell'altra nota]]"},
             "category": {"type": "string", "description": "Categoria, es. Persone, Progetti, Preferenze, Riferimenti (facoltativa)"}}, ["title", "content"])),
        "memory_read": entry(lambda title: _memory_read(dot_id, title),
            _schema("memory_read", "Apre per intero una nota della memoria, con le note che la citano.",
            {"title": {"type": "string", "description": "Titolo della nota"}}, ["title"])),
        "memory_search": entry(lambda query: _memory_search(dot_id, query),
            _schema("memory_search", "Cerca nelle note in memoria e restituisce le più pertinenti.",
            {"query": {"type": "string", "description": "Parole chiave"}}, ["query"])),
        "notify": entry(notify, _schema("notify", "Invia un messaggio all'utente (interfaccia e Telegram). Usalo solo per novità che deve conoscere o decisioni che deve prendere.",
            {"text": {"type": "string", "description": "Testo del messaggio"}}, ["text"])),
        "send_file": entry(send_file, _schema("send_file", "Consegna all'utente un file che hai prodotto (report, documento).",
            {"path": {"type": "string", "description": "Percorso del file"}, "caption": {"type": "string", "description": "Breve descrizione"}}, ["path"])),
    }
    if allow_escalate:
        extra["escalate"] = entry(escalate, _schema("escalate",
            "Passa questo risveglio al modello più capace. Usalo solo se c'è un problema reale o un lavoro complesso che non riesci a svolgere bene.",
            {"reason": {"type": "string", "description": "Perché serve il modello più capace"}}, ["reason"]))
    return extra


def _request_approval(dot, name, args):
    """Policy human-in-the-loop: registra la richiesta, avvisa l'utente e sospende l'azione."""
    def change(state):
        for item in state["approvals"]:
            if item["status"] == "pending" and item["tool"] == name and item["args"] == args:
                return item["id"], False
        state["seq"] += 1
        item = {"id": f"A{state['seq']}", "tool": name, "args": args, "status": "pending", "created": _now().isoformat()}
        state["approvals"].append(item)
        state["approvals"] = state["approvals"][-40:]
        return item["id"], True

    approval_id, created = _update_state(dot["id"], change)
    if created:
        known = {**tools.all_tools(), **connectors.tools_for(dot.get("connectors"))}
        label = known.get(name, {}).get("label", name)
        shown = json.dumps(args, ensure_ascii=False)
        _send_user(dot, f"Richiesta di approvazione #{approval_id}: vorrei usare «{label}» con {shown[:700]}. "
                        f"Approva o rifiuta dall'interfaccia, oppure rispondi «sì {approval_id}» / «no {approval_id}».", kind="approval")
    return (f"AZIONE SOSPESA: serve l'approvazione dell'utente (richiesta #{approval_id}), che è stato avvisato. "
            "Non riprovare e non cercare alternative per aggirare il blocco: segna il compito come in_attesa e concludi. "
            "Verrai risvegliato quando l'utente risponde.")


# ---------------------------------------------------------------- ciclo del dot

def _policy(dot):
    """Strumenti del dot e relativa politica; con i permessi totali sono tutti attivi."""
    policy = dict(dot.get("tools", {}))
    if dot.get("full_access"):
        for name in tools.all_tools():
            policy.setdefault(name, "auto")
    return policy


def _perimeter(dot):
    workspace = _path(dot["id"], "workspace")
    workspace.mkdir(parents=True, exist_ok=True)
    rw = [workspace] + [Path(p) for p in dot.get("dirs_rw", []) if Path(p).is_dir()]
    ro = [Path(p) for p in dot.get("dirs_ro", []) if Path(p).is_dir()]
    if dot.get("watch_dir") and Path(dot["watch_dir"]).is_dir():
        ro.append(Path(dot["watch_dir"]))
    return rw, ro


def _system(dot, rw, ro, allow_escalate, kind=""):
    confirm = [n for n, v in _policy(dot).items() if v == "confirm"]
    text = (
        f"Sei «{dot['name']}», un dot: un agente AI proattivo e sempre attivo che lavora in autonomia per l'utente "
        "sul suo computer, anche quando lui non è presente. Vieni risvegliato da eventi (heartbeat periodico, messaggi "
        "dell'utente, file cambiati, eventi esterni). A ogni risveglio riparti da zero: ricordi solo ciò che trovi nello "
        "stato qui sotto, quindi ciò che non salvi nei compiti o in memoria va perso.\n\n"
        f"LA TUA MISSIONE:\n{dot['instructions']}\n\n"
        "COME LAVORI:\n"
        "- Compiti: usa task_add e task_update per tenere traccia del lavoro tra un risveglio e l'altro "
        "(stati: aperto, in_attesa, completato). Chiudi i compiti finiti.\n"
        "- Memoria: è un archivio di note collegate. memory_save per fatti, preferenze e conoscenze durature (una nota per "
        "argomento, con una categoria; collega le note correlate scrivendo [[Titolo]] nel testo); memory_search per cercare, "
        "memory_read per aprire una nota per intero.\n"
        f"- File: la tua cartella di lavoro è {rw[0]} (i percorsi relativi partono da lì)."
    )
    if dot.get("full_access"):
        text += (" L'utente ti ha concesso permessi totali: con un percorso completo puoi leggere e scrivere in "
                 "qualunque cartella del computer (tranne le cartelle interne del programma dell'agente) e puoi "
                 "eseguire codice Python. Usa questa libertà con attenzione: non cancellare né sovrascrivere "
                 "file dell'utente se la missione non lo richiede.\n")
    else:
        if len(rw) > 1:
            text += " Puoi anche leggere e scrivere in: " + ", ".join(str(p) for p in rw[1:]) + "."
        if ro:
            text += " Puoi solo leggere in: " + ", ".join(str(p) for p in ro) + "."
        text += " Non hai accesso ad altre cartelle.\n"
    conns = dot.get("connectors") or []
    if conns:
        text += ("- Servizi collegati: " + ", ".join(
            f"{connectors.TYPES[c['type']]['label']} «{c['name']}»"
            + {"read": " (sola lettura)", "confirm": " (le modifiche chiedono l'approvazione dell'utente)", "auto": ""}[c["mode"]]
            for c in conns) + ". Usa i relativi strumenti quando servono alla missione.\n")
    if confirm:
        text += ("- Questi strumenti richiedono l'approvazione dell'utente a ogni uso: " + ", ".join(confirm) + ". "
                 "Se uno strumento risponde che l'azione è sospesa, non riprovare: metti il compito in_attesa e concludi.\n")
    text += ("- notify manda un messaggio all'utente: usalo solo quando c'è una novità che deve conoscere o una decisione "
             "che deve prendere. Nei risvegli di routine senza novità non disturbarlo.\n")
    if allow_escalate:
        text += "- Sei il modello leggero usato per i controlli di routine: se trovi un problema reale o un lavoro complesso, chiama escalate.\n"
    if kind in ("message", "approval"):
        text += ("- STAI CONVERSANDO CON L'UTENTE: il testo finale che scrivi gli viene recapitato così com'è nella chat. "
                 "Rispondi a lui direttamente, in modo naturale e completo, nella sua lingua, tenendo conto della conversazione "
                 "recente. Non scrivere un resoconto in terza persona e non usare notify per rispondere: basta il testo finale. "
                 "Se hai usato strumenti, di' in breve cosa hai fatto e con quale esito; se qualcosa non è riuscito, dillo.")
    else:
        text += "- Concludi ogni risveglio con un resoconto breve (2-4 frasi) di ciò che hai fatto o trovato: finirà nel tuo diario."
    return text


def _chat_lines(messages, limit=700):
    out = []
    for m in messages:
        who = "Utente" if m.get("role") == "user" else "Tu"
        text = str(m.get("text", "")).strip()
        out.append(f"[{m.get('time', '')[5:16].replace('T', ' ')}] {who}: {text[:limit]}{'…' if len(text) > limit else ''}")
    return "\n".join(out)


def _state_block(dot, event_text, chat_upto=None):
    dot_id = dot["id"]
    state = _state(dot_id)
    log = _read_jsonl(_path(dot_id, "log.jsonl"))
    recent = log[max(state["summarized"], len(log) - RECENT):]
    parts = [f"STATO ATTUALE — {_now().strftime('%A %d/%m/%Y %H:%M')}"]
    if state["summary"]:
        parts.append("Riassunto della tua storia precedente:\n" + state["summary"])
    if recent:
        parts.append("Ultimi risvegli (dal più vecchio):\n" + "\n".join(
            f"- [{e['time'][5:16].replace('T', ' ')}] {e['kind']}: "
            # l'ultimo resoconto per intero o quasi: spesso il messaggio dell'utente risponde proprio a quello
            f"{(e.get('output') or e.get('error') or '')[:2500 if e is recent[-1] else 400]}" for e in recent))
    tasks = [t for t in state["tasks"] if t["status"] != "completato"]
    done = [t for t in state["tasks"] if t["status"] == "completato"][-3:]
    parts.append("Compiti aperti:\n" + ("\n".join(
        f"- #{t['id']} [{t['status']}] {t['title']}" + (f" — {t['note']}" if t["note"] else "") for t in tasks) or "(nessuno)"))
    if done:
        parts.append("Ultimi compiti completati: " + "; ".join(f"#{t['id']} {t['title']}" for t in done))
    pending = [a for a in state["approvals"] if a["status"] == "pending"]
    if pending:
        parts.append("Approvazioni in attesa dell'utente:\n" + "\n".join(
            f"- #{a['id']} {a['tool']} {json.dumps(a['args'], ensure_ascii=False)[:200]}" for a in pending))
    groups = {}
    for n in _notes(dot_id)[:80]:
        groups.setdefault(n["category"] or "Senza categoria", []).append(n["title"])
    parts.append("Note in memoria (titoli per categoria):\n" + ("\n".join(
        f"- {cat}: {'; '.join(titles)}" for cat, titles in sorted(groups.items())) or "(nessuna)"))
    chat = _read_jsonl(_path(dot_id, "messages.jsonl"))[:chat_upto][-CHAT_CONTEXT:]
    if chat:
        parts.append("Conversazione recente con l'utente (dal più vecchio):\n" + _chat_lines(chat))
    parts.append("EVENTO CHE TI HA RISVEGLIATO:\n" + event_text)
    return "\n\n".join(parts)


def _run(dot, model, event, event_text, allow_escalate):
    rw, ro = _perimeter(dot)
    flags = {"escalate": None}
    extra = _dot_tools(dot, flags, allow_escalate)
    linked = connectors.tools_for(dot.get("connectors"))
    extra.update(linked)
    policy = _policy(dot)
    out = {"text": "", "all": "", "tools": [], "notes": []}
    _live.update(model=model, text="", thinking=False)

    def emit(ev):
        if dot["id"] in _stop:
            _live["partial"] = out["text"]
            raise Stopped()
        kind = ev["type"]
        if kind == "assistant_start":
            out["text"] = ""
            _live.update(text="", thinking=False)
        elif kind == "thinking":
            _live["thinking"] = True
        elif kind == "token":
            out["text"] += ev["text"]
            out["all"] += ev["text"]
            _live.update(text=out["text"], thinking=False)
        elif kind == "tool_call":
            out["tools"].append(ev["name"])
            shown = json.dumps(ev.get("args"), ensure_ascii=False) if ev.get("args") else ""
            _live["steps"].append({"name": ev["name"], "args": shown[:160], "done": False})
        elif kind == "tool_result":
            if _live["steps"]:
                _live["steps"][-1].update(done=True, error=str(ev.get("content", "")).startswith("Errore"),
                                          waiting=str(ev.get("content", "")).startswith("AZIONE SOSPESA"))
        elif kind == "notice":
            out["notes"].append(ev["text"])

    def gate(name, args):
        ask = policy.get(name) == "confirm" or (name in linked and linked[name]["confirm"](args))
        return _request_approval(dot, name, args) if ask else None

    tools.set_sandbox(rw, ro)
    try:
        agent.run_agent({
            "model": model, "system": _system(dot, rw, ro, allow_escalate, event["kind"]), "no_files_note": True,
            "messages": [{"role": "user", "content": _state_block(dot, event_text, event.get("chat_upto"))}],
            "tools": list(policy) + list(extra), "num_ctx": dot.get("num_ctx", 8192),
            "elevated": bool(dot.get("full_access")),
        }, emit, extra_tools=extra, gate=gate)
    finally:
        tools.clear_sandbox()
    return {"output": (out["text"] or out["all"]).strip(), "tools": out["tools"], "escalate": flags["escalate"]}


def _event_text(dot, event):
    kind = event["kind"]
    if kind == "heartbeat":
        return "Heartbeat periodico: controlla lo stato dei tuoi compiti e della tua missione e fai ciò che serve."
    if kind == "manual":
        return "Risveglio manuale richiesto dall'utente: controlla compiti e missione e fai ciò che serve."
    if kind == "message":
        return ("Nuovi messaggi dell'utente a cui devi rispondere ora"
                + (" (arrivati da Telegram)" if event.get("via") == "telegram" else "") + ":\n" + event["text"])
    if kind == "webhook":
        return f"Evento esterno ricevuto da un altro programma:\n{event['text']}"
    if kind == "scheduled":
        return (f"Attività pianificata dall'utente{' «' + event['task'] + '»' if event.get('task') else ''}: "
                f"esegui ora questa richiesta e riferisci l'esito.\n{event['text']}")
    if kind == "file":
        return "Sono cambiati dei file nella cartella osservata " + dot.get("watch_dir", "") + ":\n" + event["text"]
    if kind == "approval":
        state = _state(dot["id"])
        item = next((a for a in state["approvals"] if a["id"] == event["approval"]), None)
        if not item:
            return "Una richiesta di approvazione è stata risolta, ma non è più in archivio."
        shown = f"#{item['id']} ({item['tool']} {json.dumps(item['args'], ensure_ascii=False)[:300]})"
        if not event["ok"]:
            return f"L'utente ha RIFIUTATO la richiesta {shown}. Non eseguire quell'azione; aggiorna il compito di conseguenza."
        rw, ro = _perimeter(dot)
        tools.set_sandbox(rw, ro)
        tools.set_elevated(bool(dot.get("full_access")))
        try:
            result = tools.execute(item["tool"], item["args"],
                                   {**tools.all_tools(), **connectors.tools_for(dot.get("connectors"))})
        finally:
            tools.set_elevated(False)
            tools.clear_sandbox()
        _update_state(dot["id"], lambda s: [a.update(result=result[:2000]) for a in s["approvals"] if a["id"] == item["id"]])
        return f"L'utente ha APPROVATO la richiesta {shown}. L'azione è stata eseguita con questo risultato:\n{result[:4000]}\n\nProsegui il lavoro."
    return str(event)


def _compact(dot):
    """Context pruning: riassume il diario più vecchio e lo toglie dal contesto dei prossimi risvegli."""
    dot_id = dot["id"]
    state = _state(dot_id)
    log = _read_jsonl(_path(dot_id, "log.jsonl"))
    if len(log) - state["summarized"] <= COMPACT_AFTER:
        return
    upto = len(log) - RECENT
    old = "\n".join(f"- [{e['time'][:16]}] {e['kind']}: {(e.get('output') or e.get('error') or '')[:500]}"
                    for e in log[state["summarized"]:upto])
    text = {"v": ""}

    def emit(event):
        if event["type"] == "assistant_start":
            text["v"] = ""
        elif event["type"] == "token":
            text["v"] += event["text"]

    agent.run_agent({"model": dot["model_light"], "think": None, "num_ctx": dot.get("num_ctx", 8192),
                     "system": "Sei un archivista. Riassumi il diario di un agente AI in italiano, in massimo 250 parole, "
                               "conservando fatti, decisioni, risultati e questioni ancora aperte. Scrivi solo il riassunto.",
                     "messages": [{"role": "user", "content":
                                   f"Riassunto precedente:\n{state['summary'] or '(nessuno)'}\n\nNuove voci del diario:\n{old}"}]}, emit)
    if text["v"].strip():
        _update_state(dot_id, lambda s: s.update(summary=text["v"].strip()[:4000], summarized=upto))


def _cycle(dot, event):
    kind = event["kind"]
    heavy = dot.get("model_heavy") or ""
    # routing: modello leggero per la routine; modello grande per le richieste dirette dell'utente
    model = heavy if (kind in DIRECT and heavy) else dot["model_light"]
    started = time.time()
    _stop.discard(dot["id"])
    _live.clear()
    _live.update(kind=kind, started=_now().isoformat(), model=model, text="", thinking=False, steps=[])
    if kind == "message":
        # una sola risposta per tutti i messaggi arrivati dall'ultima volta, con la conversazione come contesto
        messages = _read_jsonl(_path(dot["id"], "messages.jsonl"))
        seen = min(_state(dot["id"])["chat_seen"], len(messages))
        new = [k for k in range(seen, len(messages)) if messages[k].get("role") == "user"]
        _update_state(dot["id"], lambda s: s.update(chat_seen=len(messages)))
        if not new:
            return
        event = dict(event, chat_upto=new[0], text=_chat_lines(messages[new[0]:], limit=8000),
                     via=messages[new[-1]].get("via", "web"))
    entry = {"time": _now().isoformat(), "kind": kind, "model": model, "ok": True, "error": None,
             "event": (event.get("text") or "")[:300], "output": "", "tools": []}
    try:
        event_text = _event_text(dot, event)
        result = _run(dot, model, event, event_text, allow_escalate=bool(heavy) and model != heavy)
        entry["tools"], entry["output"] = result["tools"], result["output"]
        if result["escalate"]:
            second = _run(dot, heavy, event, event_text + "\n\nIl modello leggero ha chiesto il tuo intervento per questo motivo: "
                          + result["escalate"], allow_escalate=False)
            entry.update(model=f"{model} → {heavy}", escalated=result["escalate"],
                         tools=result["tools"] + second["tools"], output=second["output"])
    except Stopped:
        entry.update(ok=False, error="Interrotto dall'utente.", stopped=True, output=_live.get("partial", ""))
    except Exception as exc:
        entry["ok"], entry["error"] = False, str(exc) or type(exc).__name__
    _stop.discard(dot["id"])
    entry["finished"] = _now().isoformat()
    entry["output"] = entry["output"][:6000]
    if get(dot["id"]) is None:
        return  # eliminato durante il risveglio
    _append_jsonl(_path(dot["id"], "log.jsonl"), entry)
    _daily(dot["id"], entry)
    if kind in ("message", "approval", "manual", "scheduled") or entry.get("stopped"):
        meta = {"model": entry["model"], "tools": entry["tools"], "secs": round(time.time() - started)}
        if entry.get("stopped"):
            _send_user(dot, (entry["output"] if kind == "message" else "") or "Lavoro interrotto su tua richiesta.", kind="stopped", **meta)
        elif entry["error"]:
            _send_user(dot, f"Non sono riuscito a {'rispondere' if kind == 'message' else 'completare il lavoro'}: {entry['error']}", kind="error", **meta)
        elif kind != "manual" or entry["output"]:
            _send_user(dot, entry["output"] or "Ho finito, ma il modello non ha scritto una risposta. Riprova o riformula la richiesta.", **meta)
    if kind == "heartbeat":
        _schedule(dot)
    if dot.get("watch_dir"):
        _update_state(dot["id"], lambda s: s.update(snapshot=_snapshot(dot["watch_dir"])))
    try:
        _compact(dot)
    except Exception:
        pass


# ------------------------------------------------------------ sensori e motore

def _snapshot(folder):
    snap, root = {}, Path(folder)
    try:
        for i, path in enumerate(root.rglob("*")):
            if i > 5000:
                break
            if path.is_file():
                snap[str(path.relative_to(root))] = int(path.stat().st_mtime)
    except OSError:
        pass
    return snap


def _check_files(dot):
    state = _state(dot["id"])
    new = _snapshot(dot["watch_dir"])
    old = state["snapshot"]
    _update_state(dot["id"], lambda s: s.update(snapshot=new))
    if old is None:
        return  # prima osservazione: nessun evento
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    changed = sorted(k for k in new if k in old and new[k] != old[k])
    if added or removed or changed:
        lines = [f"{label}: {', '.join(items[:20])}" for label, items in
                 (("nuovi", added), ("modificati", changed), ("rimossi", removed)) if items]
        _enqueue(dot["id"], {"kind": "file", "text": "\n".join(lines)})


def _sensors():
    """Thread dei sensori: heartbeat, cartelle osservate e messaggi Telegram."""
    last_files = 0.0
    while True:
        try:
            now = _now()
            scan_files = time.time() - last_files >= 10
            for dot in _all():
                if not dot.get("enabled"):
                    continue
                nxt = _state(dot["id"])["next_run"]
                if nxt and datetime.datetime.fromisoformat(nxt) <= now:
                    _enqueue(dot["id"], {"kind": "heartbeat"}, dedupe=True)
                if scan_files and dot.get("watch_dir") and _running["id"] != dot["id"]:
                    _check_files(dot)
                if dot.get("telegram_token"):
                    _poll_telegram(dot)
            if scan_files:
                last_files = time.time()
        except Exception:
            pass
        time.sleep(3)


def _worker():
    """Esegue un risveglio alla volta, nell'ordine in cui arrivano gli eventi."""
    while True:
        dot_id, event = _events.get()
        with _lock:
            _queued.discard((dot_id, event["kind"]))
        dot = get(dot_id)
        if not dot or (not dot.get("enabled") and event["kind"] in ("heartbeat", "file", "webhook", "scheduled")):
            continue
        _running.update(id=dot_id, event=event["kind"])
        try:
            _cycle(dot, event)
        except Exception:
            pass
        finally:
            _running.update(id=None, event="")
            _live.clear()


def start():
    # messaggi rimasti senza risposta (es. server spento a metà): il dot li riprende all'avvio
    for dot in _all():
        try:
            messages = _read_jsonl(_path(dot["id"], "messages.jsonl"))
            if any(m.get("role") == "user" for m in messages[_state(dot["id"])["chat_seen"]:]):
                _enqueue(dot["id"], {"kind": "message"}, dedupe=True)
        except Exception:
            pass
    threading.Thread(target=_sensors, daemon=True, name="dot-sensori").start()
    threading.Thread(target=_worker, daemon=True, name="dot-motore").start()
