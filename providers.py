"""Modelli online tramite chiave API, accanto a quelli locali di Ollama.

Un modello online si indica con "@provider/modello", ad esempio
"@anthropic/claude-sonnet-5-6" o "@openai/gpt-5". Anthropic passa dall'SDK
ufficiale; OpenAI e i servizi con API compatibile (OpenRouter, Gemini, Mistral,
Groq, DeepSeek, xAI o un indirizzo a scelta) passano da /chat/completions.

Le chiavi restano in data/config.json, su questo computer: l'interfaccia non le
riceve mai indietro e gli strumenti dell'agente non possono leggere quella cartella.
"""

import json
import time
import urllib.error
import urllib.request

import plugins


class ProviderError(Exception):
    pass


PROVIDERS = {
    "anthropic": {"label": "Anthropic (Claude)", "kind": "anthropic", "base_url": "",
                  "keys": "https://platform.claude.com/settings/keys"},
    "openai": {"label": "OpenAI", "kind": "openai", "base_url": "https://api.openai.com/v1",
               "keys": "https://platform.openai.com/api-keys"},
    "google": {"label": "Google Gemini", "kind": "openai",
               "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "keys": "https://aistudio.google.com/apikey"},
    "openrouter": {"label": "OpenRouter", "kind": "openai", "base_url": "https://openrouter.ai/api/v1",
                   "keys": "https://openrouter.ai/keys"},
    "mistral": {"label": "Mistral", "kind": "openai", "base_url": "https://api.mistral.ai/v1",
                "keys": "https://console.mistral.ai/api-keys"},
    "groq": {"label": "Groq", "kind": "openai", "base_url": "https://api.groq.com/openai/v1",
             "keys": "https://console.groq.com/keys"},
    "deepseek": {"label": "DeepSeek", "kind": "openai", "base_url": "https://api.deepseek.com/v1",
                 "keys": "https://platform.deepseek.com/api_keys"},
    "xai": {"label": "xAI (Grok)", "kind": "openai", "base_url": "https://api.x.ai/v1",
            "keys": "https://console.x.ai"},
    "custom": {"label": "Altro servizio compatibile con OpenAI", "kind": "openai", "base_url": "", "keys": ""},
}

ONLINE_CTX = 100_000      # oltre questa soglia di token la conversazione viene compattata
AUTO_ENABLE = 25          # elenchi più lunghi partono con i modelli da scegliere a mano
MAX_OUTPUT = 32_000

# Modelli Claude per cui si attiva il ripiego lato server in caso di rifiuto dei filtri di sicurezza
_FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-6", "claude-opus-5-5",
                    "claude-opus-5", "claude-sonnet-5-6", "claude-sonnet-5-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_skip = {}                # (provider, modello) -> parametri facoltativi che quel modello ha rifiutato


# --------------------------------------------------------------- configurazione

def split(model):
    """'@anthropic/claude-opus-5-6' -> ('anthropic', 'claude-opus-5-6'); un modello Ollama -> (None, nome)."""
    model = str(model or "")
    if model.startswith("@") and "/" in model:
        pid, mid = model[1:].split("/", 1)
        if pid in PROVIDERS and mid:
            return pid, mid
    return None, model


def _all():
    return plugins._read_config().get("providers") or {}


def _conf(pid):
    return dict(_all().get(pid) or {})


def _update(pid, changes):
    with plugins._lock:
        cfg = plugins._read_config()
        store = cfg.setdefault("providers", {})
        if changes is None:
            store.pop(pid, None)
        else:
            store[pid] = {**(store.get(pid) or {}), **changes}
        plugins._write_config(cfg)


def _base_url(pid, conf):
    return (conf.get("base_url") or PROVIDERS[pid]["base_url"]).rstrip("/")


def describe():
    """Stato dei provider per l'interfaccia: la chiave non viene mai restituita."""
    out = []
    for pid, info in PROVIDERS.items():
        conf = _conf(pid)
        key = conf.get("key") or ""
        out.append({
            "id": pid, "label": info["label"], "kind": info["kind"], "keys_url": info["keys"],
            "connected": bool(conf.get("connected")), "has_key": bool(key),
            "key_hint": ("…" + key[-4:]) if len(key) >= 12 else ("salvata" if key else ""),
            "base_url": conf.get("base_url") or info["base_url"], "default_base_url": info["base_url"],
            "models": conf.get("models") or [], "enabled": conf.get("enabled") or [],
            "error": conf.get("error") or "",
        })
    return {"providers": out}


def models():
    """Modelli online attivi, nel formato dell'elenco dei modelli Ollama."""
    out = []
    for pid, info in PROVIDERS.items():
        conf = _conf(pid)
        if not conf.get("connected"):
            continue
        known = {m["id"]: m for m in conf.get("models") or []}
        for mid in conf.get("enabled") or []:
            meta = known.get(mid) or {}
            out.append({"name": f"@{pid}/{mid}", "size": 0, "params": info["label"].split(" (")[0],
                        "capabilities": ["tools", "thinking"] if info["kind"] == "anthropic" else ["tools"],
                        "online": True, "label": meta.get("name") or mid})
    return out


def context_window(model):
    """Token di contesto da usare come soglia di compattazione per un modello online."""
    pid, mid = split(model)
    meta = next((m for m in _conf(pid).get("models") or [] if m["id"] == mid), {}) if pid else {}
    return min(int(meta.get("ctx") or ONLINE_CTX), ONLINE_CTX)


def save(payload):
    """Collega un provider: salva chiave e indirizzo, poi scarica l'elenco dei modelli."""
    pid = str(payload.get("id") or "")
    if pid not in PROVIDERS:
        raise ValueError("Provider sconosciuto.")
    conf = _conf(pid)
    changes = {"connected": True}
    key = str(payload.get("key") or "").strip()
    if key:
        changes["key"] = key
    if "base_url" in payload and PROVIDERS[pid]["kind"] == "openai":
        url = str(payload.get("base_url") or "").strip().rstrip("/")
        if url and not url.startswith(("http://", "https://")):
            raise ValueError("L'indirizzo deve iniziare con http:// o https://")
        changes["base_url"] = "" if url == PROVIDERS[pid]["base_url"] else url
    merged = {**conf, **changes}
    if PROVIDERS[pid]["kind"] == "openai":
        if not _base_url(pid, merged):
            raise ValueError("Indica l'indirizzo del servizio, ad esempio https://esempio.com/v1")
        if not merged.get("key") and pid != "custom":
            raise ValueError("Inserisci la chiave API.")
    _update(pid, changes)
    return refresh({"id": pid})


def disconnect(payload):
    pid = str(payload.get("id") or "")
    if pid not in PROVIDERS:
        raise ValueError("Provider sconosciuto.")
    _update(pid, None)
    return describe()


def refresh(payload):
    """Scarica l'elenco dei modelli del provider e lo salva."""
    pid = str(payload.get("id") or "")
    if pid not in PROVIDERS:
        raise ValueError("Provider sconosciuto.")
    conf = _conf(pid)
    try:
        found = _list_anthropic(conf) if PROVIDERS[pid]["kind"] == "anthropic" else _list_openai(pid, conf)
    except ProviderError as exc:
        _update(pid, {"error": str(exc)})
        return describe()
    ids = [m["id"] for m in found]
    enabled = [m for m in conf.get("enabled") or [] if m in ids or m in (conf.get("manual") or [])]
    if not conf.get("enabled") and not conf.get("models") and len(ids) <= AUTO_ENABLE:
        enabled = ids          # primo collegamento con un elenco corto: tutti attivi
    manual = [{"id": m, "name": m} for m in conf.get("manual") or [] if m not in ids]
    _update(pid, {"models": found + manual, "enabled": enabled, "error": ""})
    return describe()


def set_models(payload):
    """Sceglie i modelli da mostrare nei menu; 'add' aggiunge a mano un identificativo."""
    pid = str(payload.get("id") or "")
    if pid not in PROVIDERS:
        raise ValueError("Provider sconosciuto.")
    conf = _conf(pid)
    known = conf.get("models") or []
    manual = list(conf.get("manual") or [])
    enabled = conf.get("enabled") or []
    if isinstance(payload.get("enabled"), list):
        ids = {m["id"] for m in known}
        enabled = [str(m) for m in payload["enabled"] if str(m) in ids]
    add = str(payload.get("add") or "").strip()
    if add:
        if len(add) > 200 or any(c.isspace() for c in add):
            raise ValueError("Identificativo del modello non valido.")
        if add not in {m["id"] for m in known}:
            known = known + [{"id": add, "name": add}]
            manual.append(add)
        if add not in enabled:
            enabled = enabled + [add]
    _update(pid, {"models": known, "manual": manual, "enabled": enabled})
    return describe()


# -------------------------------------------------------------------- Anthropic

def _anthropic_client(conf):
    try:
        import anthropic
    except ImportError:
        raise ProviderError("Per i modelli Claude serve il pacchetto ufficiale: esegui "
                            "«python -m pip install anthropic» e riavvia l'agente.") from None
    key = conf.get("key")
    try:
        # senza chiave salvata valgono le credenziali del computer (ANTHROPIC_API_KEY, accesso con ant)
        return anthropic, (anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic())
    except anthropic.AnthropicError as exc:
        raise ProviderError(f"Credenziali Anthropic mancanti: inserisci una chiave API. ({exc})") from None


def _anthropic_error(anthropic, exc):
    if isinstance(exc, anthropic.AuthenticationError):
        return ProviderError("Anthropic ha rifiutato la chiave API: controllala nella sezione Modelli online.")
    if isinstance(exc, anthropic.PermissionDeniedError):
        return ProviderError("La chiave Anthropic non ha il permesso di usare questo modello.")
    if isinstance(exc, anthropic.NotFoundError):
        return ProviderError("Modello Anthropic inesistente o non disponibile per questo account.")
    if isinstance(exc, anthropic.RateLimitError):
        return ProviderError("Limite di richieste Anthropic raggiunto: riprova tra poco.")
    if isinstance(exc, anthropic.APIStatusError):
        return ProviderError(f"Errore di Anthropic ({exc.status_code}): {getattr(exc, 'message', exc)}")
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderError("Anthropic non raggiungibile: controlla la connessione a internet.")
    return ProviderError(f"Errore di Anthropic: {exc}")


def _list_anthropic(conf):
    anthropic, client = _anthropic_client(conf)
    try:
        found = []
        for m in client.models.list(limit=100):
            found.append({"id": m.id, "name": getattr(m, "display_name", None) or m.id,
                          "ctx": getattr(m, "max_input_tokens", None),
                          "max_out": getattr(m, "max_tokens", None)})
        return found
    except anthropic.AnthropicError as exc:
        raise _anthropic_error(anthropic, exc) from None


def _to_anthropic(messages):
    """Messaggi interni (formato Ollama) -> system + messages dell'API Anthropic."""
    system, out, i = "", [], 0
    while i < len(messages):
        m = messages[i]
        role = m["role"]
        if role == "system":
            system += ("\n\n" if system else "") + (m.get("content") or "")
        elif role == "user":
            if (m.get("content") or "").strip():
                out.append({"role": "user", "content": m["content"]})
        elif role == "assistant":
            blocks = m.get("_blocks")
            if blocks is None:
                blocks = [{"type": "text", "text": m["content"]}] if (m.get("content") or "").strip() else []
                for k, call in enumerate(m.get("tool_calls") or []):
                    fn = call.get("function") or {}
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        try:
                            args = json.loads(args or "{}")
                        except json.JSONDecodeError:
                            args = {}
                    blocks.append({"type": "tool_use", "id": f"call_{i}_{k}", "name": fn.get("name", ""),
                                   "input": args if isinstance(args, dict) else {}})
            if blocks:
                out.append({"role": "assistant", "content": blocks})
            ids = [b["id"] for b in blocks if b.get("type") == "tool_use"]
            results = []
            while ids and i + 1 < len(messages) and messages[i + 1]["role"] == "tool":
                i += 1
                results.append({"type": "tool_result", "tool_use_id": ids.pop(0),
                                "content": messages[i].get("content") or "(nessun output)"})
            if results:
                out.append({"role": "user", "content": results})
        i += 1
    return system, out


def _valid_input(args, schema):
    """Con lo streaming degli argomenti l'API non li convalida più: lo si fa qui prima di eseguire."""
    if not isinstance(args, dict):
        return False
    props = schema.get("properties") or {}
    kinds = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}
    if any(k not in args for k in schema.get("required") or []):
        return False
    return all(k not in props or props[k].get("type") not in kinds or isinstance(v, kinds[props[k]["type"]])
               for k, v in args.items())


def _strip_thinking(messages):
    for m in messages:
        if m.get("_blocks"):
            m["_blocks"] = [b for b in m["_blocks"] if b.get("type") not in ("thinking", "redacted_thinking")]


def _chat_anthropic(pid, mid, conf, messages, schemas, think, on_token, on_thinking):
    anthropic, client = _anthropic_client(conf)
    meta = next((m for m in conf.get("models") or [] if m["id"] == mid), {})
    tool_schemas = {s["function"]["name"]: s["function"].get("parameters") or {} for s in schemas or []}
    skip = _skip.setdefault((pid, mid), set())
    stripped = False

    while True:
        system, msgs = _to_anthropic(messages)
        if not msgs:
            raise ProviderError("Nessun messaggio da inviare.")
        kwargs = {"model": mid, "messages": msgs,
                  "max_tokens": min(int(meta.get("max_out") or 16_000), MAX_OUTPUT)}
        if system:
            kwargs["system"] = system
        if schemas:
            # eager_input_streaming: gli argomenti lunghi (contenuto di un file) arrivano man mano
            kwargs["tools"] = [{"name": n, "description": s["function"].get("description", ""),
                                "input_schema": tool_schemas[n], "eager_input_streaming": True}
                               for s in schemas for n in [s["function"]["name"]]]
        if "cache" not in skip:
            kwargs["cache_control"] = {"type": "ephemeral"}   # la parte già inviata costa meno ai passaggi successivi
        if think and "thinking" not in skip:
            kwargs["thinking"] = {"type": "adaptive", "display": "summarized"}
        stream_fn = client.messages.stream
        if mid.startswith(_FALLBACK_MODELS) and "fallbacks" not in skip:
            # se i filtri di sicurezza rifiutano la richiesta, l'API la ripete su un altro modello Claude
            stream_fn = client.beta.messages.stream
            kwargs["betas"] = [_FALLBACK_BETA]
            kwargs["extra_body"] = {"fallbacks": "default"}

        started = time.monotonic()
        try:
            with stream_fn(**kwargs) as stream:
                for event in stream:
                    if event.type == "content_block_delta":
                        if event.delta.type == "text_delta":
                            on_token(event.delta.text)
                        elif event.delta.type == "thinking_delta":
                            on_thinking(event.delta.thinking)
                final = stream.get_final_message()
            break
        except anthropic.BadRequestError as exc:
            text = str(getattr(exc, "message", exc)).lower()
            retry = None
            if "fallbacks" in text and "fallbacks" not in skip:
                retry = "fallbacks"
            elif "thinking" in text and "signature" in text and not stripped:
                # blocchi di ragionamento non più validi per questa cronologia: si ripete senza
                _strip_thinking(messages)
                stripped = True
                continue
            elif "thinking" in text and "thinking" in kwargs:
                retry = "thinking"       # modello senza ragionamento adattivo
            elif "cache_control" in text and "cache" not in skip:
                retry = "cache"
            if not retry:
                raise _anthropic_error(anthropic, exc) from None
            skip.add(retry)
        except ValueError:
            raise ProviderError("Il modello ha prodotto una chiamata a uno strumento non leggibile: riprova.") from None
        except anthropic.AnthropicError as exc:
            raise _anthropic_error(anthropic, exc) from None

    content = "".join(b.text for b in final.content if b.type == "text")
    tool_calls, notice = [], ""
    if final.stop_reason == "tool_use":
        for b in final.content:
            if b.type == "tool_use":
                args = b.input if _valid_input(b.input, tool_schemas.get(b.name, {})) \
                    else {"ARGOMENTI_NON_VALIDI": json.dumps(b.input, ensure_ascii=False)[:500]}
                tool_calls.append({"function": {"name": b.name, "arguments": args}})
    elif final.stop_reason == "refusal":
        details = getattr(final, "stop_details", None)
        notice = "Il modello ha rifiutato la richiesta per motivi di sicurezza" + (
            f" (categoria: {details.category})." if getattr(details, "category", None) else ".")
    elif final.stop_reason == "max_tokens":
        notice = "Risposta interrotta: raggiunto il limite di lunghezza della singola risposta."
    if final.model and final.model != mid and not final.model.startswith(mid):
        notice = (notice + " " if notice else "") + f"Risposta fornita dal modello di ripiego {final.model}."

    usage = final.usage
    sent = (usage.input_tokens or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0) \
        + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
    # i blocchi originali (ragionamento compreso) si rimandano identici nei passaggi successivi;
    # se la risposta non si è fermata per usare strumenti, basta il testo
    blocks = [b.to_dict() for b in final.content
              if b.type in ("text", "thinking", "redacted_thinking", "tool_use")] if tool_calls else None
    return {"content": content, "tool_calls": tool_calls, "blocks": blocks, "notice": notice,
            "stats": {"eval_count": usage.output_tokens, "prompt_eval_count": sent,
                      "eval_duration": int((time.monotonic() - started) * 1e9)}}


# ----------------------------------------------------- OpenAI e API compatibili

def _http(pid, conf, path, body=None, timeout=600):
    base = _base_url(pid, conf)
    if not base:
        raise ProviderError("Indirizzo del servizio non impostato.")
    headers = {"Content-Type": "application/json", "User-Agent": "agente-ollama"}
    if conf.get("key"):
        headers["Authorization"] = "Bearer " + conf["key"]
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=headers)
    label = PROVIDERS[pid]["label"]
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            err = json.loads(detail)
            err = err[0] if isinstance(err, list) and err else err
            err = err.get("error", err) if isinstance(err, dict) else err
            detail = err.get("message", detail) if isinstance(err, dict) else str(err)
        except (json.JSONDecodeError, AttributeError):
            pass
        if exc.code in (401, 403):
            raise ProviderError(f"{label} ha rifiutato la chiave API ({exc.code}): {str(detail)[:300]}") from None
        if exc.code == 429:
            raise ProviderError(f"{label}: limite di richieste o credito esaurito. {str(detail)[:300]}") from None
        raise ProviderError(f"{label} ha risposto con l'errore {exc.code}: {str(detail)[:400]}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise ProviderError(f"{label} non raggiungibile ({getattr(exc, 'reason', exc)}).") from None


def _list_openai(pid, conf):
    with _http(pid, conf, "/models", timeout=30) as resp:
        try:
            data = json.load(resp)
        except ValueError:
            raise ProviderError("Elenco dei modelli non leggibile.") from None
    rows = data.get("data") if isinstance(data, dict) else data
    found = []
    for m in rows or []:
        mid = str(m.get("id") or "").removeprefix("models/") if isinstance(m, dict) else ""
        if mid:
            found.append({"id": mid, "name": m.get("name") or m.get("display_name") or mid,
                          "ctx": m.get("context_length") or m.get("context_window")})
    return sorted(found, key=lambda m: m["id"])


def _to_openai(messages):
    out, pending = [], []
    for i, m in enumerate(messages):
        role = m["role"]
        if role == "assistant":
            msg = {"role": "assistant", "content": m.get("content") or ""}
            pending = []
            for k, call in enumerate(m.get("tool_calls") or []):
                fn = call.get("function") or {}
                args = fn.get("arguments")
                pending.append(f"call_{i}_{k}")
                msg.setdefault("tool_calls", []).append({
                    "id": pending[-1], "type": "function",
                    "function": {"name": fn.get("name", ""),
                                 "arguments": args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)}})
            if msg["content"] or msg.get("tool_calls"):
                out.append(msg)
        elif role == "tool":
            if pending:
                out.append({"role": "tool", "tool_call_id": pending.pop(0), "content": m.get("content") or ""})
        else:
            out.append({"role": role, "content": m.get("content") or ""})
    return out


def _chat_openai(pid, mid, conf, messages, schemas, options, on_token, on_thinking):
    skip = _skip.setdefault((pid, mid), set())
    while True:
        body = {"model": mid, "messages": _to_openai(messages), "stream": True}
        if schemas:
            body["tools"] = schemas
        if "usage" not in skip:
            body["stream_options"] = {"include_usage": True}
        if options.get("temperature") is not None and "temperature" not in skip:
            body["temperature"] = options["temperature"]
        try:
            resp = _http(pid, conf, "/chat/completions", body)
            break
        except ProviderError as exc:
            text = str(exc).lower()
            # parametri facoltativi che alcuni servizi o modelli non accettano
            retry = next((name for name, word in (("usage", "stream_options"), ("temperature", "temperature"))
                          if word in text and name not in skip and " 400" in text), None)
            if not retry:
                raise
            skip.add(retry)

    content, calls, usage, started = "", {}, {}, time.monotonic()
    with resp:
        for raw in resp:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            if chunk.get("error"):
                err = chunk["error"]
                raise ProviderError(f"{PROVIDERS[pid]['label']}: {err.get('message', err) if isinstance(err, dict) else err}")
            usage = chunk.get("usage") or usage
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(reasoning, str) and reasoning:
                    on_thinking(reasoning)
                if delta.get("content"):
                    content += delta["content"]
                    on_token(delta["content"])
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(tc.get("index", len(calls)), {"name": "", "arguments": ""})
                    fn = tc.get("function") or {}
                    slot["name"] += fn.get("name") or ""
                    slot["arguments"] += fn.get("arguments") or ""

    tool_calls = []
    for _, slot in sorted(calls.items()):
        try:
            args = json.loads(slot["arguments"] or "{}")
        except json.JSONDecodeError:
            args = {"ARGOMENTI_NON_VALIDI": slot["arguments"][:500]}
        tool_calls.append({"function": {"name": slot["name"], "arguments": args if isinstance(args, dict) else {}}})
    return {"content": content, "tool_calls": tool_calls, "blocks": None, "notice": "",
            "stats": {"eval_count": usage.get("completion_tokens"), "prompt_eval_count": usage.get("prompt_tokens"),
                      "eval_duration": int((time.monotonic() - started) * 1e9)}}


# ------------------------------------------------------------------ ingresso

def chat(model, messages, schemas=None, options=None, think=None, on_token=None, on_thinking=None):
    """Un turno del modello online. Restituisce content, tool_calls, stats, blocks, notice."""
    pid, mid = split(model)
    if not pid:
        raise ProviderError("Modello online non valido.")
    conf = _conf(pid)
    if not conf.get("connected"):
        raise ProviderError(f"{PROVIDERS[pid]['label']} non è collegato: aggiungi la chiave API nella sezione Modelli online.")
    noop = lambda text: None
    if PROVIDERS[pid]["kind"] == "anthropic":
        return _chat_anthropic(pid, mid, conf, messages, schemas, think, on_token or noop, on_thinking or noop)
    return _chat_openai(pid, mid, conf, messages, schemas, options or {}, on_token or noop, on_thinking or noop)
