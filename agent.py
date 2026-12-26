"""Ciclo dell'agente: il modello Ollama ragiona, chiama strumenti, legge i
risultati e ripete finché non ha una risposta finale."""

import datetime
import json
import os
import urllib.error
import urllib.request

import skills
import tools

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not OLLAMA_HOST.startswith("http"):
    OLLAMA_HOST = "http://" + OLLAMA_HOST
OLLAMA_HOST = OLLAMA_HOST.replace("//0.0.0.0", "//127.0.0.1")

MAX_STEPS = 12

DEFAULT_SYSTEM = (
    "Sei un agente AI che gira in locale sul computer dell'utente tramite Ollama. "
    "Quando serve, usa gli strumenti disponibili (calcoli, data/ora, ricerca e lettura web, "
    "file nella cartella workspace) invece di tirare a indovinare; puoi concatenare più "
    "chiamate prima di rispondere. Se non servono strumenti, rispondi direttamente. "
    "Rispondi in modo chiaro e conciso, nella lingua dell'utente, usando Markdown."
)


class OllamaError(Exception):
    pass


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
    with _request("/api/tags", timeout=10) as resp:
        data = json.load(resp)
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
    return models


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


def _files_note():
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
    if payload.get("tools") and not payload.get("no_files_note"):
        system += _files_note()
    messages = [{"role": "system", "content": system}] + _clean_messages(payload.get("messages") or [])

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

    for step in range(MAX_STEPS):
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
                schemas = []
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

        assistant = {"role": "assistant", "content": content}
        if tool_calls:
            assistant["tool_calls"] = tool_calls
        messages.append(assistant)
        emit({"type": "assistant_end", "stats": stats, "model": model})

        if not tool_calls:
            break

        for call in tool_calls:
            fn = call.get("function") or {}
            name, args = fn.get("name", ""), fn.get("arguments") or {}
            emit({"type": "tool_call", "name": name, "args": args})
            if name == "use_skill" and name in enabled:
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
    else:
        emit({"type": "notice", "text": f"Interrotto dopo {MAX_STEPS} passaggi: limite di sicurezza raggiunto."})

    emit({"type": "done"})
