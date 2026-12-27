"""Ciclo dell'agente: il modello Ollama ragiona, chiama strumenti, legge i
risultati e ripete finché non ha una risposta finale."""

import datetime
import json
import os
import re
import urllib.error
import urllib.request

import providers
import skills
import tools

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not OLLAMA_HOST.startswith("http"):
    OLLAMA_HOST = "http://" + OLLAMA_HOST
OLLAMA_HOST = OLLAMA_HOST.replace("//0.0.0.0", "//127.0.0.1")

MAX_STEPS = 12
MAX_STEPS_CONTINUOUS = 300   # modalità continua: il limite serve solo a fermare un ciclo impazzito
MAX_NUDGES = 2               # solleciti consecutivi a proseguire rimasti senza azione
COMPACT_AT = 0.7             # quota della finestra di contesto oltre cui si compatta
KEEP_AFTER_COMPACT = 0.25    # quota della finestra lasciata ai messaggi recenti
ORIGINAL_MARK = "\n\nUltima richiesta dell'utente, testo originale:\n"
SUMMARY_PREFIX = "[Riassunto automatico della conversazione fino a questo punto]\n"

CONTINUOUS_NOTE = (
    "\n\nModalità di lavoro continuo: porta a termine l'intero compito in autonomia, un passaggio dopo "
    "l'altro, senza fermarti a chiedere conferme o permesso di proseguire. Se un passaggio fallisce, "
    "prova un'altra strada. Quando il compito è concluso, oppure quando ti manca un'informazione "
    "indispensabile che solo l'utente può darti, scrivi la risposta finale e poi chiama lo strumento task_done."
)
NUDGE = ("Prosegui in autonomia con il prossimo passaggio, senza chiedere conferme: per agire chiama "
         "davvero gli strumenti, non descrivere la chiamata nel testo. Se il compito è già "
         "concluso, o se ti serve davvero una risposta dell'utente, chiama lo strumento task_done.")
TASK_DONE_SCHEMA = {"type": "function", "function": {
    "name": "task_done",
    "description": "Segnala che il lavoro si ferma qui: il compito è concluso oppure serve una risposta dell'utente.",
    "parameters": {"type": "object", "properties": {
        "summary": {"type": "string", "description": "Breve riepilogo di ciò che è stato fatto o di ciò che serve"}},
        "required": []}}}
# frasi con cui un modello annuncia il passaggio successivo o chiede il permesso di farlo
_WANTS_MORE = re.compile(
    r"(vuoi che (continui|proceda|prosegua)|posso (continuare|procedere|proseguire)|devo (continuare|procedere)"
    r'|"(name|action|tool)"\s*:\s*"\w+"'      # chiamata a uno strumento scritta come testo
    r"|\bi('ll| will) (now |then |next )?(create|proceed|continue|write|read|start)"
    r"|procedo\s*\?|continuo\s*\?|shall i (continue|proceed)|should i (continue|proceed)"
    r"|\b(ora|adesso|quindi|poi) (procedo|proceder[òo]|creo|creer[òo]|scrivo|scriver[òo]|passo|passer[òo]|eseguo|eseguir[òo]))",
    re.I)

DEFAULT_SYSTEM = (
    "Sei un agente AI che gira in locale sul computer dell'utente tramite Ollama. "
    "Quando serve, usa gli strumenti disponibili (calcoli, data/ora, ricerca e lettura web, "
    "file nella cartella workspace) invece di tirare a indovinare; puoi concatenare più "
    "chiamate prima di rispondere. Se non servono strumenti, rispondi direttamente. "
    "Rispondi in modo chiaro e conciso, nella lingua dell'utente, usando Markdown."
)


# errore di un modello, locale o online: chi chiama l'agente intercetta questa sola classe
OllamaError = providers.ProviderError


def _request(path, body=None, timeout=600):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(OLLAMA_HOST + path, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(detail).get("error", detail)
        except (json.JSONDecodeError, AttributeError):
            pass
        raise OllamaError(str(detail) or f"HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise OllamaError(
            f"Ollama non raggiungibile su {OLLAMA_HOST} ({getattr(exc, 'reason', exc)}). "
            "Avvia Ollama e riprova.") from None


def list_models():
    """Modelli locali di Ollama più quelli online collegati con una chiave API."""
    online = providers.models()
    try:
        with _request("/api/tags", timeout=10) as resp:
            data = json.load(resp)
    except OllamaError:
        if not online:
            raise
        return online        # Ollama spento: restano utilizzabili i modelli online
    models = []
    for m in data.get("models", []):
        details = m.get("details") or {}
        models.append({
            "name": m.get("name"),
            "size": m.get("size", 0),
            "params": details.get("parameter_size", ""),
            # le versioni vecchie di Ollama non riportano le capacità: None = sconosciute
            "capabilities": m.get("capabilities"),
        })
    models.sort(key=lambda m: m["name"])
    return models + online


def _clean_messages(messages):
    """Tiene solo i campi che Ollama si aspetta e scarta coppie strumento incomplete."""
    out = []
    for m in messages:
        role = m.get("role")
        if role not in ("user", "assistant", "tool"):
            continue
        clean = {"role": role, "content": str(m.get("content") or "")}
        if role == "assistant" and m.get("tool_calls"):
            clean["tool_calls"] = m["tool_calls"]
        if role == "tool" and m.get("tool_name"):
            clean["tool_name"] = m["tool_name"]
        out.append(clean)
    result, i = [], 0
    while i < len(out):
        m = out[i]
        if m["role"] == "tool":  # risultato orfano
            i += 1
            continue
        if m.get("tool_calls"):
            n = len(m["tool_calls"])
            following = out[i + 1:i + 1 + n]
            if len(following) == n and all(f["role"] == "tool" for f in following):
                result.append(m)
                result.extend(following)
                i += 1 + n
                continue
            m = {"role": "assistant", "content": m["content"]}
            if not m["content"]:
                i += 1
                continue
        result.append(m)
        i += 1
    return result


def _chars(messages, schemas=None):
    total = len(json.dumps(schemas, ensure_ascii=False)) if schemas else 0
    for m in messages:
        total += len(m.get("content") or "") + 8
        if m.get("tool_calls"):
            total += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    return total


def _transcript(old, limit):
    labels = {"user": "UTENTE", "assistant": "AGENTE", "tool": "RISULTATO DELLO STRUMENTO"}
    parts = []
    for m in old:
        text = (m.get("content") or "")[:1500]
        for call in m.get("tool_calls") or []:
            fn = call.get("function") or {}
            text += f"\n[chiama {fn.get('name', '')} {json.dumps(fn.get('arguments') or {}, ensure_ascii=False)[:300]}]"
        parts.append(f"{labels.get(m['role'], m['role'])}: {text}")
    text = "\n\n".join(parts)
    if len(text) > limit:
        text = text[:limit // 3] + "\n\n[... parte centrale omessa ...]\n\n" + text[-(2 * limit // 3):]
    return text


def _summarize(model, old, num_ctx, think):
    body = {"model": model, "stream": False, "options": {"num_ctx": num_ctx, "temperature": 0.2},
            "messages": [
                {"role": "system", "content": "Riassumi conversazioni di lavoro tra un utente e un agente AI. "
                                              "Scrivi solo il riassunto, nella lingua della conversazione."},
                {"role": "user", "content":
                    "Riassumi la conversazione qui sotto in modo che l'agente possa proseguire il lavoro senza "
                    "rileggerla. Riporta: l'obiettivo e le richieste dell'utente, le decisioni prese, i fatti e i "
                    "risultati importanti, i file creati o modificati con il percorso completo, gli errori "
                    "incontrati, e che cosa resta da fare. Sii preciso e sintetico.\n\n-----\n"
                    + _transcript(old, int(num_ctx * 1.8))}]}
    try:
        if providers.split(model)[0]:
            text = providers.chat(model, body["messages"], options={"temperature": 0.2})["content"]
        else:
            with _request("/api/chat", body) as resp:
                text = (json.load(resp).get("message") or {}).get("content") or ""
    except (OllamaError, ValueError, OSError):
        text = ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).split(ORIGINAL_MARK.strip())[0].strip()[:6000]
    if not text:
        asks = [m["content"][:300] for m in old if m["role"] == "user" and not m["content"].startswith(SUMMARY_PREFIX)]
        text = "Riassunto non disponibile. Richieste dell'utente finora:\n" + "\n".join("- " + a for a in asks[-12:])
    return text


def _compact(model, messages, num_ctx, per_token, think, emit):
    """Sostituisce i messaggi più vecchi con un riassunto; restituisce la nuova lista o None."""
    budget = num_ctx * KEEP_AFTER_COMPACT * per_token
    start, tail = len(messages), 0
    while start > 1:
        size = _chars([messages[start - 1]])
        if tail and tail + size > budget:
            break
        tail += size
        start -= 1
    while start > 1 and messages[start]["role"] == "tool":   # non separare una chiamata dai suoi risultati
        start -= 1
    if start <= 1 and len(messages) > 3:
        # i messaggi recenti da soli riempiono il contesto: tieni solo l'ultimo blocco
        start = len(messages) - 1
        while start > 1 and messages[start]["role"] == "tool":
            start -= 1
    old = messages[1:start]
    if not old or (len(old) == 1 and old[0]["content"].startswith(SUMMARY_PREFIX)):
        return None
    emit({"type": "compacting"})
    summary = _summarize(model, old, num_ctx, think)
    # la richiesta dell'utente resta parola per parola: un riassunto può perdere nomi e percorsi
    asks = [m["content"] for m in old if m["role"] == "user" and m["content"] != NUDGE
            and not m["content"].startswith(SUMMARY_PREFIX)]
    if asks:
        summary += ORIGINAL_MARK + asks[-1][:2000]
    elif ORIGINAL_MARK in old[0]["content"]:
        summary += old[0]["content"][old[0]["content"].index(ORIGINAL_MARK):]
    emit({"type": "compact", "summary": summary, "keep": len(messages) - start})
    # i blocchi di ragionamento di Claude valgono solo per la cronologia in cui sono nati
    providers._strip_thinking(messages[start:])
    return [messages[0], {"role": "user", "content": SUMMARY_PREFIX + summary}] + messages[start:]


def _files_note(elevated=False):
    if elevated:
        return (f"\nGli strumenti per i file partono dalla cartella {tools.WORKSPACE} per i percorsi relativi. "
                "L'utente ha concesso permessi elevati: con un percorso completo puoi leggere e scrivere in "
                "qualunque cartella del computer, tranne le cartelle interne del programma dell'agente. "
                "Riporta sempre il percorso reale restituito dallo strumento, mai quello richiesto.")
    note = (f"\nGli strumenti per i file lavorano dentro la cartella {tools.WORKSPACE}: i percorsi "
            "relativi partono da lì.")
    extra = tools.allowed_dirs()
    if extra:
        note += (" L'utente ha consentito anche queste cartelle: " + ", ".join(str(d) for d in extra)
                   + ". Per lavorare lì passa allo strumento il percorso completo (ad esempio "
                   + str(extra[0] / "nome.md") + "): un percorso relativo finisce sempre nel workspace.")
    note += (" Non puoi leggere o scrivere altrove: se l'utente chiede un'altra cartella, diglielo chiaramente. "
               "Riporta sempre il percorso reale restituito dallo strumento, mai quello richiesto.")
    return note


def run_agent(payload, emit, extra_tools=None, gate=None):
    """Esegue un turno dell'agente inviando eventi con emit(dict)."""
    model = payload.get("model")
    if not model:
        raise OllamaError("Nessun modello selezionato.")
    system = (payload.get("system") or "").strip() or DEFAULT_SYSTEM
    system += f"\n\nData odierna: {datetime.date.today().isoformat()}."
    elevated = bool(payload.get("elevated"))
    if payload.get("tools") and not payload.get("no_files_note"):
        system += _files_note(elevated)
    messages = [{"role": "system", "content": system}]
    if str(payload.get("summary") or "").strip():   # conversazione già compattata in un turno precedente
        messages.append({"role": "user", "content": SUMMARY_PREFIX + str(payload["summary"]).strip()[:8000]})
    messages += _clean_messages(payload.get("messages") or [])

    registry = tools.all_tools()
    registry.update(extra_tools or {})   # strumenti aggiunti dal chiamante (es. memoria dei dot)
    enabled = [n for n in (payload.get("tools") or []) if n in registry]
    schemas = [registry[n]["schema"] for n in enabled]

    # skills: elenco nelle istruzioni + strumento per caricarle; "/nome" le attiva subito
    active_skills = skills.enabled()
    if active_skills:
        last_user = next((m for m in reversed(messages) if m["role"] == "user"), None)
        first_word = (last_user["content"].split() or [""])[0] if last_user else ""
        forced = skills.get(first_word[1:]) if first_word.startswith("/") and len(first_word) > 1 else None
        if forced and forced["enabled"]:
            messages[0]["content"] += (f"\n\nL'utente ha richiamato la skill «{forced['name']}». "
                                       f"Segui queste istruzioni:\n{forced['body'][:skills.MAX_BODY]}")
        elif payload.get("tools_ok", True):
            listing = "\n".join(f"- {s['slug']}: {(s['description'] or s['name'])[:300]}" for s in active_skills)
            messages[0]["content"] += ("\n\nSkill disponibili (istruzioni specializzate). Quando un compito "
                                       "rientra in una di queste, chiama prima use_skill con il suo identificativo "
                                       "e poi segui le istruzioni ricevute:\n" + listing)
            schemas.append(skills.USE_SKILL_SCHEMA)
            enabled.append("use_skill")

    options = {}
    try:
        if payload.get("temperature") is not None:
            options["temperature"] = max(0.0, min(2.0, float(payload["temperature"])))
        if payload.get("num_ctx"):
            options["num_ctx"] = max(1024, min(262144, int(payload["num_ctx"])))
    except (TypeError, ValueError):
        pass
    # senza un valore esplicito Ollama può allocare l'intero contesto del modello (decine di GB)
    options.setdefault("num_ctx", 8192)
    if providers.split(model)[0]:
        # modello online: la soglia di compattazione dipende dal modello, non dalla memoria del PC
        options["num_ctx"] = providers.context_window(model)

    continuous = bool(payload.get("continuous")) and payload.get("tools_ok", True)
    if continuous:
        messages[0]["content"] += CONTINUOUS_NOTE
        schemas.append(TASK_DONE_SCHEMA)
        enabled.append("task_done")
    max_steps = MAX_STEPS_CONTINUOUS if continuous else MAX_STEPS
    per_token = 3.0          # caratteri per token: stima iniziale, poi misurata sulle risposte di Ollama

    tools.set_elevated(elevated)
    try:
        _loop(payload, emit, gate, model, messages, registry, enabled, schemas, options,
              continuous, max_steps, per_token)
    finally:
        tools.set_elevated(False)
    emit({"type": "done"})


def _loop(payload, emit, gate, model, messages, registry, enabled, schemas, options,
          continuous, max_steps, per_token):
    nudges, used_tools, finished = 0, False, False
    for step in range(max_steps):
        if _chars(messages, schemas) / per_token > options["num_ctx"] * COMPACT_AT:
            compacted = _compact(model, messages, options["num_ctx"], per_token, payload.get("think"), emit)
            if compacted:
                messages[:] = compacted
        sent_chars = _chars(messages, schemas)
        blocks = None
        if providers.split(model)[0]:
            emit({"type": "assistant_start"})
            turn = providers.chat(model, messages, schemas, options, payload.get("think"),
                                  lambda t: emit({"type": "token", "text": t}),
                                  lambda t: emit({"type": "thinking", "text": t}))
            content, tool_calls, stats, blocks = turn["content"], turn["tool_calls"], turn["stats"], turn["blocks"]
            if turn["notice"]:
                emit({"type": "notice", "text": turn["notice"]})
        else:
            content, tool_calls, stats, schemas, continuous = _ollama_turn(
                payload, emit, model, messages, schemas, options, continuous)

        assistant = {"role": "assistant", "content": content}
        if tool_calls:
            assistant["tool_calls"] = tool_calls
        if blocks:
            assistant["_blocks"] = blocks
        messages.append(assistant)
        emit({"type": "assistant_end", "stats": stats, "model": model, "num_ctx": options["num_ctx"]})
        if stats.get("prompt_eval_count"):
            per_token = max(1.5, min(6.0, sent_chars / stats["prompt_eval_count"]))

        if not tool_calls:
            # modalità continua: se il modello si ferma a metà lavoro, lo si sollecita a proseguire
            if continuous and nudges < MAX_NUDGES and content.strip() and (used_tools or _WANTS_MORE.search(content)):
                nudges += 1
                messages.append({"role": "user", "content": NUDGE})
                emit({"type": "auto_continue", "text": NUDGE})
                continue
            break
        nudges, used_tools = 0, True

        for call in tool_calls:
            fn = call.get("function") or {}
            name, args = fn.get("name", ""), fn.get("arguments") or {}
            emit({"type": "tool_call", "name": name, "args": args})
            if name == "task_done" and name in enabled:
                finished = True
                result = "Registrato: il lavoro si ferma qui."
            elif name == "use_skill" and name in enabled:
                result = (skills.load_for_agent(args.get("name", ""), args.get("file", "")) if isinstance(args, dict)
                          else skills.load_for_agent(""))
            elif name in enabled:
                # gate: può sospendere l'azione (es. in attesa di approvazione) restituendo un testo
                blocked = gate(name, args) if gate else None
                result = blocked if blocked is not None else tools.execute(name, args, registry)
            else:
                result = f"Errore: lo strumento '{name}' non è disponibile o è disattivato."
            emit({"type": "tool_result", "name": name, "content": result})
            messages.append({"role": "tool", "tool_name": name, "content": result})
        if finished:
            break
    else:
        emit({"type": "notice", "text": f"Interrotto dopo {max_steps} passaggi: limite di sicurezza raggiunto."})


def _ollama_turn(payload, emit, model, messages, schemas, options, continuous):
    """Un turno con un modello locale: invia la richiesta a Ollama e ne trasmette la risposta."""
    body = {"model": model, "messages": messages, "stream": True, "options": options}
    if schemas:
        body["tools"] = schemas
    if payload.get("think") is not None:
        body["think"] = bool(payload["think"])

    try:
        resp = _request("/api/chat", body)
    except OllamaError as exc:
        text = str(exc).lower()
        if schemas and "does not support tools" in text:
            emit({"type": "notice", "text": f"{model} non supporta gli strumenti: risponde come semplice chat."})
            schemas, continuous = [], False
            body.pop("tools", None)
        elif "think" in body and "does not support thinking" in text:
            payload["think"] = None
            body.pop("think", None)
        else:
            raise
        resp = _request("/api/chat", body)

    emit({"type": "assistant_start"})
    content, tool_calls, stats = "", [], {}
    with resp:
        for line in resp:
            line = line.strip()
            if not line:
                continue
            chunk = json.loads(line)
            if chunk.get("error"):
                raise OllamaError(chunk["error"])
            msg = chunk.get("message") or {}
            if msg.get("thinking"):
                emit({"type": "thinking", "text": msg["thinking"]})
            if msg.get("content"):
                content += msg["content"]
                emit({"type": "token", "text": msg["content"]})
            if msg.get("tool_calls"):
                tool_calls.extend(msg["tool_calls"])
            if chunk.get("done"):
                stats = {k: chunk.get(k) for k in ("eval_count", "eval_duration", "prompt_eval_count")}
    return content, tool_calls, stats, schemas, continuous
