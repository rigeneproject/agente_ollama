"""Attività pianificate: richieste che l'agente esegue da solo a orari stabiliti.
Vengono eseguite una alla volta e solo mentre il server è acceso."""

import datetime
import json
import re
import threading
import uuid
from pathlib import Path

import agent
import dots
import swarm

DATA = Path(__file__).resolve().parent / "data"
DATA.mkdir(exist_ok=True)
FILE = DATA / "tasks.json"
MAX_RUNS = 10

_lock = threading.RLock()
_wake = threading.Event()
_forced = set()       # attività da eseguire subito ("Esegui ora")
_running = None       # id dell'attività in corso
_tasks = []


def _now():
    return datetime.datetime.now().replace(microsecond=0)


def _load():
    global _tasks
    try:
        _tasks = json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        _tasks = []


def _save():
    FILE.write_text(json.dumps(_tasks, ensure_ascii=False, indent=2), encoding="utf-8")


def _next_run(task, after):
    kind = task["kind"]
    if kind == "interval":
        return after + datetime.timedelta(minutes=task["minutes"])
    if kind == "daily":
        hour, minute = map(int, task["time"].split(":"))
        candidate = after.replace(hour=hour, minute=minute, second=0)
        return candidate if candidate > after else candidate + datetime.timedelta(days=1)
    return None  # "once": nessuna esecuzione successiva


def _find(task_id):
    return next((t for t in _tasks if t["id"] == task_id), None)


def _target_name(task):
    if task.get("target") == "dot":
        return (dots.get(task.get("target_id")) or {}).get("name")
    if task.get("target") == "swarm":
        return next((s["name"] for s in swarm.list_swarms() if s["id"] == task.get("target_id")), None)
    return None


def list_tasks():
    with _lock:
        out = []
        for t in _tasks:
            item = dict(t)
            item["target"] = t.get("target") or "agent"
            item["target_name"] = _target_name(t)
            item["running"] = t["id"] == _running or t["id"] in _forced
            out.append(item)
        return out


def save_task(data):
    name = " ".join(str(data.get("name") or "").split())
    prompt = str(data.get("prompt") or "").strip()
    model = str(data.get("model") or "").strip()
    kind = data.get("kind")
    # chi esegue: l'agente con un modello, un dot (viene risvegliato con la richiesta) o uno sciame
    target = data.get("target") if data.get("target") in ("dot", "swarm") else "agent"
    target_id = str(data.get("target_id") or "") if target != "agent" else ""
    if not name or not prompt or (target == "agent" and not model):
        raise ValueError("Servono nome, richiesta e modello.")
    if target != "agent" and not _target_name({"target": target, "target_id": target_id}):
        raise ValueError("Il dot scelto non esiste più." if target == "dot" else "Lo sciame scelto non esiste più.")
    fields = {"name": name[:80], "prompt": prompt, "model": model if target == "agent" else "", "kind": kind,
              "target": target, "target_id": target_id,
              "tools": [str(t) for t in (data.get("tools") or [])][:50],
              "enabled": data.get("enabled") is not False}
    now = _now()
    if kind == "interval":
        try:
            fields["minutes"] = max(1, min(60 * 24 * 30, int(data.get("minutes"))))
        except (TypeError, ValueError):
            raise ValueError("Indica ogni quanti minuti eseguire l'attività.") from None
    elif kind == "daily":
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(data.get("time") or "")):
            raise ValueError("Orario non valido (formato HH:MM).")
        fields["time"] = data["time"]
    elif kind == "once":
        try:
            at = datetime.datetime.fromisoformat(str(data.get("at"))).replace(tzinfo=None, microsecond=0)
        except ValueError:
            raise ValueError("Data e ora non valide.") from None
        fields["at"] = at.isoformat()
    else:
        raise ValueError("Tipo di pianificazione non valido.")

    with _lock:
        task = _find(data.get("id")) if data.get("id") else None
        if task is None:
            task = {"id": uuid.uuid4().hex[:10], "runs": [], "created": now.isoformat()}
            _tasks.append(task)
        for key in ("minutes", "time", "at"):
            task.pop(key, None)
        task.update(fields)
        nxt = datetime.datetime.fromisoformat(fields["at"]) if kind == "once" else _next_run(task, now)
        task["next_run"] = nxt.isoformat() if nxt and task["enabled"] else None
        _save()
    _wake.set()
    return task


def set_enabled(task_id, on):
    with _lock:
        task = _find(task_id)
        if not task:
            raise ValueError("Attività inesistente.")
        task["enabled"] = bool(on)
        if on:
            nxt = datetime.datetime.fromisoformat(task["at"]) if task["kind"] == "once" else _next_run(task, _now())
            task["next_run"] = nxt.isoformat()
        else:
            task["next_run"] = None
        _save()
    _wake.set()


def delete_task(task_id):
    with _lock:
        _tasks[:] = [t for t in _tasks if t["id"] != task_id]
        _forced.discard(task_id)
        _save()


def run_now(task_id):
    with _lock:
        if not _find(task_id):
            raise ValueError("Attività inesistente.")
        _forced.add(task_id)
    _wake.set()


def _execute(task):
    """Esegue la richiesta con l'agente e restituisce il resoconto dell'esecuzione."""
    started = _now()
    state = {"text": "", "tools": [], "notes": []}

    def emit(event):
        kind = event["type"]
        if kind == "assistant_start":
            state["text"] = ""
        elif kind == "token":
            state["text"] += event["text"]
        elif kind == "tool_call":
            state["tools"].append(event["name"])
        elif kind == "notice":
            state["notes"].append(event["text"])

    run = {"started": started.isoformat(), "ok": True, "error": None}
    target = task.get("target") or "agent"
    try:
        if target == "dot":
            state["text"] = dots.scheduled(task.get("target_id"), task["prompt"], task["name"])
        elif target == "swarm":
            state["text"] = _run_swarm(task, state)
        else:
            agent.run_agent({"model": task["model"], "tools": task.get("tools") or [],
                             "messages": [{"role": "user", "content": task["prompt"]}]}, emit)
    except Exception as exc:
        run["ok"], run["error"] = False, str(exc) or type(exc).__name__
    output = state["text"].strip()
    if state["notes"]:
        output += "\n\n" + "\n".join(f"_{n}_" for n in state["notes"])
    run.update(finished=_now().isoformat(), output=output[:20000], tools=state["tools"])
    return run


def _run_swarm(task, state):
    """Esegue lo sciame sulla richiesta e restituisce gli interventi dei membri."""
    turns = []

    def emit(event):
        kind = event["type"]
        if kind == "turn_start":
            turns.append({"member": event["member"], "text": ""})
        elif kind == "assistant_start" and turns:
            turns[-1]["text"] = ""
        elif kind == "token" and turns:
            turns[-1]["text"] += event["text"]
        elif kind == "tool_call":
            state["tools"].append(event["name"])
        elif kind == "notice":
            state["notes"].append(event["text"])
        elif kind == "swarm_done":
            state["notes"].append(event["reason"])

    swarm.run({"id": task.get("target_id"), "task": task["prompt"], "tools": task.get("tools") or []}, emit)
    return "\n\n".join(f"**{t['member']}**\n\n{t['text'].strip() or '(nessun contributo)'}" for t in turns)


def _due():
    now = _now()
    with _lock:
        for task in _tasks:
            if task["id"] in _forced:
                return task, True
        for task in _tasks:
            if task["enabled"] and task.get("next_run") and datetime.datetime.fromisoformat(task["next_run"]) <= now:
                return task, False
    return None, False


def _loop():
    global _running
    while True:
        task, forced = _due()
        if not task:
            _wake.wait(15)
            _wake.clear()
            continue
        task_id = task["id"]
        with _lock:
            _running = task_id
            _forced.discard(task_id)
            snapshot = dict(task)
        run = _execute(snapshot)
        with _lock:
            _running = None
            task = _find(task_id)
            if task:  # potrebbe essere stata eliminata durante l'esecuzione
                task["runs"] = ([run] + task.get("runs", []))[:MAX_RUNS]
                if task["kind"] == "once":
                    if not forced:  # eseguita all'orario previsto: non si ripete
                        task["enabled"], task["next_run"] = False, None
                elif task["enabled"]:
                    task["next_run"] = _next_run(task, _now()).isoformat()
                _save()


def start():
    _load()
    threading.Thread(target=_loop, daemon=True, name="scheduler").start()
