"""Plugin: file Python nella cartella plugins/ che aggiungono strumenti all'agente.

Un plugin è un file .py con una docstring iniziale (la descrizione) e una lista TOOLS:

    TOOLS = [{
        "name": "nome_strumento",            # lettere, cifre e _
        "description": "Cosa fa, per il modello",
        "parameters": {"citta": {"type": "string", "description": "..."}},
        "required": ["citta"],
        "function": mia_funzione,             # restituisce una stringa
    }]

Il codice di un plugin viene importato (quindi eseguito) solo dopo che l'utente
lo ha attivato dall'interfaccia."""

import ast
import importlib.util
import json
import re
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIR = ROOT / "plugins"
DATA = ROOT / "data"
CONFIG = DATA / "config.json"
DIR.mkdir(exist_ok=True)
DATA.mkdir(exist_ok=True)

RESERVED = set()      # nomi degli strumenti integrati, impostato da tools.py
_lock = threading.RLock()
_loaded = {}          # id -> {"tools": {nome: voce}, "error": str | None}


def _read_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _write_config(cfg):
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _files():
    return {p.stem: p for p in sorted(DIR.glob("*.py")) if not p.name.startswith("_")}


def enabled_ids():
    files = _files()
    return [i for i in _read_config().get("plugins_enabled", []) if i in files]


def _docstring(path):
    try:
        doc = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))
        return (doc or "").strip().splitlines()[0] if doc else ""
    except (OSError, SyntaxError, IndexError):
        return ""


def _settings_spec(path):
    """Impostazioni dichiarate dal plugin (lista SETTINGS), lette senza eseguirne il codice."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "SETTINGS" for t in node.targets):
                spec = ast.literal_eval(node.value)
                return [{"key": str(s["key"]), "label": str(s.get("label") or s["key"]), "secret": bool(s.get("secret"))}
                        for s in spec if isinstance(s, dict) and re.fullmatch(r"[a-z0-9_]{1,40}", str(s.get("key", "")))]
    except (OSError, SyntaxError, ValueError, KeyError, TypeError):
        pass
    return []


def setting(pid, key):
    """Valore di un'impostazione del plugin (stringa vuota se non compilata)."""
    return str((_read_config().get("plugin_settings") or {}).get(pid, {}).get(key) or "")


def save_settings(pid, values):
    with _lock:
        files = _files()
        if pid not in files:
            raise ValueError("Plugin inesistente.")
        cfg = _read_config()
        store = cfg.setdefault("plugin_settings", {}).setdefault(pid, {})
        for spec in _settings_spec(files[pid]):
            value = str((values or {}).get(spec["key"]) or "").strip()
            if value == "-":
                store.pop(spec["key"], None)
            elif value or not spec["secret"]:      # un segreto lasciato vuoto resta quello salvato
                store[spec["key"]] = value[:500]
        _write_config(cfg)


def _load(pid, path, taken):
    spec = importlib.util.spec_from_file_location(f"agent_plugin_{pid}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    entries = {}
    for item in getattr(module, "TOOLS", None) or []:
        name, fn = str(item.get("name", "")), item.get("function")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,60}", name) or not callable(fn):
            raise ValueError(f"strumento non valido: {name or '(senza nome)'}")
        if name in RESERVED or name in taken:
            raise ValueError(f"il nome '{name}' è già usato da un altro strumento")
        description = str(item.get("description", ""))
        entries[name] = {
            "fn": fn, "label": item.get("label") or name, "default": True, "risky": False,
            "info": description[:120], "plugin": pid,
            "schema": {"type": "function", "function": {
                "name": name, "description": description,
                "parameters": {"type": "object", "properties": item.get("parameters") or {},
                               "required": item.get("required") or []}}},
        }
    if not entries:
        raise ValueError("il plugin non definisce nessuno strumento (lista TOOLS vuota)")
    return entries


def reload():
    """(Ri)carica dal disco tutti i plugin attivi."""
    with _lock:
        _loaded.clear()
        files, taken = _files(), set()
        for pid in enabled_ids():
            try:
                entries = _load(pid, files[pid], taken)
                taken.update(entries)
                _loaded[pid] = {"tools": entries, "error": None}
            except Exception as exc:
                _loaded[pid] = {"tools": {}, "error": f"{type(exc).__name__}: {exc}"}


def set_enabled(pid, on):
    with _lock:
        if pid not in _files():
            raise ValueError("Plugin inesistente.")
        cfg = _read_config()
        ids = [i for i in cfg.get("plugins_enabled", []) if i != pid]
        if on:
            ids.append(pid)
        cfg["plugins_enabled"] = ids
        _write_config(cfg)
        reload()


def tools():
    with _lock:
        merged = {}
        for info in _loaded.values():
            merged.update(info["tools"])
        return merged


def describe():
    with _lock:
        active = set(enabled_ids())
        out = []
        for pid, path in _files().items():
            info = _loaded.get(pid, {})
            out.append({
                "id": pid, "file": path.name, "description": _docstring(path),
                "enabled": pid in active, "error": info.get("error"),
                "settings": [dict(s, set=bool(setting(pid, s["key"])),
                                  value="" if s["secret"] else setting(pid, s["key"]))
                             for s in _settings_spec(path)],
                "tools": [{"name": n, "description": t["schema"]["function"]["description"]}
                          for n, t in info.get("tools", {}).items()],
            })
        return out
