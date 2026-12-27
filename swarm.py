"""Swarm: uno sciame di modelli, ciascuno con un ruolo, che collaborano a turno
su un compito leggendo i contributi degli altri; la conversazione con l'utente
può proseguire con altri messaggi. Ogni membro può essere
«agentico» (usa gli strumenti) oppure limitarsi al testo."""

import json
import re
import threading
import uuid
from pathlib import Path

import agent
import connectors

DATA = Path(__file__).resolve().parent / "data"
DATA.mkdir(exist_ok=True)
FILE = DATA / "swarms.json"
DONE_MARK = "[COMPLETATO]"
HISTORY_ITEM = 6000      # caratteri conservati per ogni intervento degli scambi precedenti
HISTORY_TOTAL = 48000    # caratteri complessivi degli scambi precedenti
_lock = threading.RLock()


def _example():
    """Primo sciame di esempio: due modelli diversi, uno agentico e uno no."""
    try:
        names = [m["name"] for m in agent.list_models()]
    except agent.OllamaError:
        names = []
    first = "qwen3:4b" if "qwen3:4b" in names else (names[0] if names else "qwen3:4b")
    others = [n for n in names if n != first]
    second = "hermes3:latest" if "hermes3:latest" in names else (others[0] if others else "hermes3:latest")
    return {
        "id": "esempio-ricerca-sintesi",
        "name": "Ricerca e sintesi",
        "description": "Un ricercatore con accesso al web raccoglie fatti e fonti; un redattore li trasforma in una risposta chiara e segnala cosa manca.",
        "rounds": 2,
        "members": [
            {"name": "Ricercatore", "model": first, "agentic": True,
             "role": "Raccogli informazioni affidabili sul compito usando la ricerca web e la lettura delle pagine. "
                     "Riporta fatti, numeri e fonti (URL) in un elenco sintetico. Non scrivere il testo finale: spetta al Redattore. "
                     "Se il Redattore segnala lacune o punti da verificare, fai nuove ricerche mirate su quelli."},
            {"name": "Redattore", "model": second, "agentic": False,
             "role": "Sulla base del materiale del Ricercatore scrivi la risposta per l'utente: chiara, ben strutturata, in italiano, "
                     "con le fonti citate. Usa solo le informazioni fornite dal Ricercatore, senza inventare. "
                     "Al primo intervento scrivi una bozza e indica al Ricercatore le lacune da colmare; all'ultimo consegna la versione definitiva."},
        ],
    }


def _load():
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        swarms = [_example()]
        FILE.write_text(json.dumps(swarms, ensure_ascii=False, indent=2), encoding="utf-8")
        return swarms


def _public(swarm):
    return dict(swarm, connectors=connectors.public(swarm.get("connectors")))


def list_swarms():
    """Gli sciami per l'interfaccia: i segreti dei connettori non escono mai da qui."""
    with _lock:
        return [_public(s) for s in _load()]


def save_swarm(data):
    name = " ".join(str(data.get("name") or "").split())
    if not name:
        raise ValueError("Dai un nome allo sciame.")
    members = []
    for raw in data.get("members") or []:
        member = {
            "name": " ".join(str(raw.get("name") or "").split())[:40],
            "model": str(raw.get("model") or "").strip(),
            "role": str(raw.get("role") or "").strip(),
            "agentic": bool(raw.get("agentic")),
        }
        if not member["name"] or not member["model"] or not member["role"]:
            raise ValueError("Ogni membro deve avere nome, modello e ruolo.")
        members.append(member)
    if not 2 <= len(members) <= 6:
        raise ValueError("Uno sciame deve avere da 2 a 6 membri.")
    if len({m["name"].lower() for m in members}) != len(members):
        raise ValueError("I membri devono avere nomi diversi.")
    try:
        rounds = max(1, min(6, int(data.get("rounds") or 2)))
    except (TypeError, ValueError):
        rounds = 2
    with _lock:
        swarms = _load()
        current = next((s for s in swarms if s["id"] == data.get("id")), None)
        if current is None:
            current = {"id": uuid.uuid4().hex[:10]}
            swarms.append(current)
        if "connectors" in data:
            conns = connectors.clean(data.get("connectors"), current.get("connectors"))
            for conn in conns:      # negli sciami non c'è una coda di approvazioni
                if conn["mode"] == "confirm":
                    conn["mode"] = "read"
            current["connectors"] = conns
        current.update(name=name[:80], description=" ".join(str(data.get("description") or "").split())[:300],
                       rounds=rounds, members=members)
        FILE.write_text(json.dumps(swarms, ensure_ascii=False, indent=2), encoding="utf-8")
    return _public(current)


def delete_swarm(swarm_id):
    with _lock:
        swarms = [s for s in _load() if s["id"] != swarm_id]
        FILE.write_text(json.dumps(swarms, ensure_ascii=False, indent=2), encoding="utf-8")


def _system(swarm, index, round_no, is_last, follow_up=False):
    me = swarm["members"][index]
    others = "\n".join(f"- {m['name']}: {m['role']}" for i, m in enumerate(swarm["members"]) if i != index)
    text = (
        f"Sei «{me['name']}», membro dello sciame di agenti AI «{swarm['name']}»: più modelli che collaborano "
        "a turno per svolgere il compito dell'utente. Nella conversazione i messaggi degli altri membri "
        "iniziano con il loro nome tra parentesi quadre.\n\n"
        f"IL TUO RUOLO:\n{me['role']}\n\n"
        f"GLI ALTRI MEMBRI:\n{others}\n\n"
        "REGOLE:\n"
        "- Parla solo a nome tuo e attieniti al tuo ruolo: non fare il lavoro degli altri e non simulare le loro risposte.\n"
        "- Costruisci su quanto già detto, senza ripeterlo. Sii concreto e sintetico.\n"
        "- Non iniziare il messaggio con il tuo nome.\n"
        f"- Questo è il giro {round_no} di {swarm['rounds']}.\n"
    )
    if me["agentic"]:
        text += "- Hai a disposizione degli strumenti: usali quando servono al tuo ruolo, poi riferisci i risultati.\n"
        conns = swarm.get("connectors") or []
        if conns:
            text += ("- Servizi collegati: " + ", ".join(
                f"{connectors.TYPES[c['type']]['label']} «{c['name']}»" + (" (sola lettura)" if c["mode"] == "read" else "")
                for c in conns) + ". Usa i relativi strumenti quando servono al compito.\n")
    else:
        text += "- Non hai strumenti: lavora solo sul testo della conversazione, senza fingere di aver cercato o salvato qualcosa.\n"
    if follow_up:
        text += ("- La conversazione con l'utente è già in corso: tieni conto di quanto fatto finora e rispondi "
                 "al suo ultimo messaggio, senza ricominciare da capo.\n")
    if is_last:
        text += "- Questo è l'ultimo intervento dello sciame: consegna il risultato finale completo, pronto per l'utente.\n"
    else:
        text += f"- Solo se il compito è davvero concluso e non serve altro lavoro, termina il messaggio con {DONE_MARK}.\n"
    return text


def _messages(entries, index, members):
    """La conversazione vista dal membro: i propri interventi come assistant, il resto come user.
    Ogni voce è (autore, testo); l'autore è None per l'utente, l'indice del membro oppure un nome."""
    out, first = [], True
    for author, text in entries:
        if author == index:
            out.append({"role": "assistant", "content": text})
            continue
        if author is None:
            line = ("COMPITO ASSEGNATO DALL'UTENTE:\n" if first else "NUOVO MESSAGGIO DELL'UTENTE:\n") + text
            first = False
        else:
            line = f"[{members[author]['name'] if isinstance(author, int) else author}]: {text}"
        if out and out[-1]["role"] == "user":
            out[-1]["content"] += "\n\n" + line
        else:
            out.append({"role": "user", "content": line})
    if out[-1]["role"] == "assistant":
        out.append({"role": "user", "content": "Tocca di nuovo a te: prosegui il lavoro secondo il tuo ruolo."})
    return out


def _history(raw, members):
    """Gli scambi precedenti inviati dall'interfaccia, ridotti alla parte più recente."""
    by_name = {m["name"].lower(): i for i, m in enumerate(members)}
    entries = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        if len(text) > HISTORY_ITEM:
            text = text[:HISTORY_ITEM] + " [...]"
        if item.get("role") == "user":
            entries.append((None, text))
        else:
            name = " ".join(str(item.get("name") or "").split())[:40] or "Membro"
            entries.append((by_name.get(name.lower(), name), text))
    total = 0
    for start in range(len(entries) - 1, -1, -1):
        total += len(entries[start][1])
        if total > HISTORY_TOTAL:
            entries = entries[start + 1:]
            break
    while entries and entries[0][0] is not None:    # si riparte sempre da un messaggio dell'utente
        entries.pop(0)
    return entries


def run(payload, emit):
    with _lock:
        swarm = next((s for s in _load() if s["id"] == payload.get("id")), None)
    if not swarm:
        raise ValueError("Sciame inesistente.")
    task = str(payload.get("task") or "").strip()
    if not task:
        raise ValueError("Scrivi il compito da affidare allo sciame.")
    members, rounds = swarm["members"], swarm["rounds"]
    linked = connectors.tools_for(swarm.get("connectors"))
    tool_names = list(payload.get("tools") or []) + list(linked)
    history = _history(payload.get("history"), members)
    transcript = history + [(None, task)]
    spoken, reason = set(), "Giri completati."

    for round_no in range(1, rounds + 1):
        stop = False
        for index, member in enumerate(members):
            is_last = round_no == rounds and index == len(members) - 1
            emit({"type": "turn_start", "member": member["name"], "model": member["model"],
                  "round": round_no, "agentic": member["agentic"]})
            state = {"last": "", "all": ""}

            def relay(event, state=state):
                kind = event["type"]
                if kind == "done":
                    return
                if kind == "assistant_start":
                    state["last"] = ""
                elif kind == "token":
                    state["last"] += event["text"]
                    state["all"] += event["text"]
                emit(event)

            agent.run_agent({
                "model": member["model"],
                "system": _system(swarm, index, round_no, is_last, bool(history)),
                "messages": _messages(transcript, index, members),
                "tools": tool_names if member["agentic"] else [],
                "tools_ok": member["agentic"],
                "temperature": payload.get("temperature"),
                "num_ctx": payload.get("num_ctx"),
            }, relay, extra_tools=linked if member["agentic"] else None)

            text = (state["last"] or state["all"]).strip()
            wants_stop = DONE_MARK in text
            text = re.sub(r"\s*" + re.escape(DONE_MARK), "", text).strip()
            transcript.append((index, text or "(nessun contributo)"))
            spoken.add(index)
            emit({"type": "turn_end"})
            # si può chiudere in anticipo solo dopo che tutti hanno parlato almeno una volta
            if wants_stop and len(spoken) == len(members) and not is_last:
                reason = f"{member['name']} ha dichiarato il compito concluso."
                stop = True
                break
        if stop:
            break

    emit({"type": "swarm_done", "reason": reason})
    emit({"type": "done"})
