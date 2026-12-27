"""Connettori: collegamenti a servizi esterni che si aggiungono a mano a ogni dot.

Tipi disponibili:
- github: repository, file, issue e pull request tramite un token personale;
- http:   una qualunque API REST, indicando indirizzo e intestazione di autenticazione.

Ogni connettore ha una modalità: "read" (sola lettura), "confirm" (le modifiche
chiedono l'approvazione dell'utente) oppure "auto" (modifiche libere). I segreti
restano nel file del dot e non vengono mai restituiti all'interfaccia.
"""

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

MAX_CHARS = 12000
MODES = ("read", "confirm", "auto")
TYPES = {
    "github": {"label": "GitHub", "secret": "Token di accesso personale"},
    "http": {"label": "API HTTP", "secret": "Valore dell'intestazione di autenticazione"},
}


def _clip(text, limit=MAX_CHARS):
    text = str(text)
    return text if len(text) <= limit else text[:limit] + f"\n\n[... troncato: {len(text) - limit} caratteri omessi]"


# ------------------------------------------------------------- configurazione

def clean(items, current=()):
    """Convalida i connettori inviati dal modulo; un segreto lasciato vuoto resta quello salvato."""
    old = {c["id"]: c for c in current or []}
    out, names = [], set()
    for raw in items or []:
        if not isinstance(raw, dict) or raw.get("type") not in TYPES:
            continue
        kind = raw["type"]
        prev = old.get(str(raw.get("id") or ""), {})
        name = re.sub(r"[^a-z0-9_]+", "_", str(raw.get("name") or kind).strip().lower()).strip("_")[:30] or kind
        if name in names:
            raise ValueError(f"Due connettori hanno lo stesso nome «{name}»: usa nomi diversi.")
        names.add(name)
        secret = str(raw.get("secret") or "").strip()
        conn = {"id": prev.get("id") or uuid.uuid4().hex[:8], "type": kind, "name": name,
                "mode": raw.get("mode") if raw.get("mode") in MODES else "read",
                "secret": "" if secret == "-" else (secret or prev.get("secret", "")),
                "note": " ".join(str(raw.get("note") or "").split())[:300]}
        if kind == "github":
            repo = str(raw.get("repo") or "").strip().strip("/")
            if repo and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
                raise ValueError("Il repository GitHub va scritto come proprietario/nome.")
            conn["repo"] = repo
            if not conn["secret"]:
                raise ValueError("Per il connettore GitHub serve un token di accesso personale.")
        else:
            url = str(raw.get("base_url") or "").strip().rstrip("/")
            if not re.fullmatch(r"https?://[^\s/]+(/\S*)?", url):
                raise ValueError(f"Connettore «{name}»: indica l'indirizzo dell'API, ad esempio https://esempio.com/api")
            header = str(raw.get("header") or "").strip()
            if header and not re.fullmatch(r"[A-Za-z0-9-]{1,60}", header):
                raise ValueError(f"Connettore «{name}»: nome dell'intestazione non valido.")
            conn.update(base_url=url, header=header or ("Authorization" if conn["secret"] else ""))
        out.append(conn)
    if len(out) > 12:
        raise ValueError("Troppi connettori: al massimo 12 per dot.")
    if sum(1 for c in out if c["type"] == "github") > 1:
        raise ValueError("Un dot può avere un solo connettore GitHub.")
    return out


def public(items):
    return [dict({k: v for k, v in c.items() if k != "secret"}, secret_set=bool(c.get("secret"))) for c in items or []]


# --------------------------------------------------------------------- GitHub

def github(token, method, path, params=None, body=None):
    """Chiama l'API di GitHub e restituisce il JSON decodificato; solleva ValueError con un testo leggibile."""
    url = "https://api.github.com" + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "agente-ollama",
                                          "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
                                          **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read(4_000_000)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(detail).get("message", detail)
        except (json.JSONDecodeError, AttributeError):
            pass
        hint = {401: " Il token non è valido o è scaduto.", 403: " Il token non ha il permesso necessario.",
                404: " Risorsa inesistente o non visibile con questo token."}.get(exc.code, "")
        raise ValueError(f"GitHub ha risposto {exc.code}: {str(detail)[:300]}.{hint}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError(f"GitHub non raggiungibile ({getattr(exc, 'reason', exc)}).") from None
    return json.loads(raw) if raw.strip() else {}


def _repo(conn, repo):
    repo = str(repo or conn.get("repo") or "").strip().strip("/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ValueError("indica il repository come proprietario/nome.")
    return repo


def gh_repos(conn):
    rows = github(conn["secret"], "GET", "/user/repos", {"per_page": 50, "sort": "updated"})
    return "\n".join(f"- {r['full_name']}{' (privato)' if r.get('private') else ''}: {r.get('description') or 'senza descrizione'}"
                     for r in rows) or "Nessun repository visibile con questo token."


def gh_read(conn, path="", repo="", ref=""):
    repo = _repo(conn, repo)
    data = github(conn["secret"], "GET", f"/repos/{repo}/contents/{urllib.parse.quote(str(path).strip('/'))}",
                  {"ref": ref} if ref else None)
    if isinstance(data, list):
        return f"Contenuto di {repo}/{path}:\n" + "\n".join(
            f"[cartella] {i['name']}/" if i["type"] == "dir" else f"{i['name']} ({i.get('size', 0)} byte)" for i in data)
    if data.get("encoding") == "base64":
        return _clip(base64.b64decode(data.get("content") or "").decode("utf-8", errors="replace"))
    return f"File non leggibile come testo ({data.get('size', '?')} byte)."


def gh_issues(conn, repo="", state="open"):
    repo = _repo(conn, repo)
    rows = github(conn["secret"], "GET", f"/repos/{repo}/issues",
                  {"state": state if state in ("open", "closed", "all") else "open", "per_page": 30})
    return "\n".join(f"- #{i['number']} [{'pull request' if 'pull_request' in i else 'issue'}, {i['state']}] {i['title']} "
                     f"(di {i['user']['login']}, {i.get('comments', 0)} commenti)" for i in rows) or "Nessun elemento."


def gh_issue(conn, number, repo=""):
    repo = _repo(conn, repo)
    item = github(conn["secret"], "GET", f"/repos/{repo}/issues/{int(number)}")
    comments = github(conn["secret"], "GET", f"/repos/{repo}/issues/{int(number)}/comments", {"per_page": 30})
    text = f"#{item['number']} {item['title']} [{item['state']}] di {item['user']['login']}\n\n{item.get('body') or '(senza testo)'}"
    for c in comments:
        text += f"\n\n--- commento di {c['user']['login']} ({c['created_at'][:10]})\n{c.get('body') or ''}"
    return _clip(text)


def gh_commits(conn, repo="", count=10):
    repo = _repo(conn, repo)
    rows = github(conn["secret"], "GET", f"/repos/{repo}/commits", {"per_page": max(1, min(int(count or 10), 30))})
    return "\n".join(f"- {c['sha'][:7]} {c['commit']['author']['date'][:10]} {c['commit']['author']['name']}: "
                     f"{c['commit']['message'].splitlines()[0][:120]}" for c in rows) or "Nessun commit."


def gh_search(conn, query, kind="issues"):
    kind = kind if kind in ("issues", "code", "repositories") else "issues"
    data = github(conn["secret"], "GET", f"/search/{kind}", {"q": query, "per_page": 15})
    rows = data.get("items") or []
    if kind == "repositories":
        lines = [f"- {r['full_name']}: {r.get('description') or ''}" for r in rows]
    elif kind == "code":
        lines = [f"- {r['repository']['full_name']}: {r['path']}" for r in rows]
    else:
        lines = [f"- {r['repository_url'].split('/repos/')[-1]} #{r['number']} [{r['state']}] {r['title']}" for r in rows]
    return "\n".join(lines) or "Nessun risultato."


def gh_create_issue(conn, title, body="", repo=""):
    repo = _repo(conn, repo)
    item = github(conn["secret"], "POST", f"/repos/{repo}/issues", body={"title": str(title)[:250], "body": str(body)})
    return f"Issue #{item['number']} creata: {item['html_url']}"


def gh_comment(conn, number, body, repo=""):
    repo = _repo(conn, repo)
    item = github(conn["secret"], "POST", f"/repos/{repo}/issues/{int(number)}/comments", body={"body": str(body)})
    return f"Commento pubblicato: {item['html_url']}"


def gh_write_file(conn, path, content, message, repo="", branch=""):
    repo = _repo(conn, repo)
    api_path = f"/repos/{repo}/contents/{urllib.parse.quote(str(path).strip('/'))}"
    body = {"message": str(message)[:200] or "Aggiornamento", "content": base64.b64encode(str(content).encode()).decode()}
    if branch:
        body["branch"] = branch
    try:
        current = github(conn["secret"], "GET", api_path, {"ref": branch} if branch else None)
        if isinstance(current, dict) and current.get("sha"):
            body["sha"] = current["sha"]       # il file esiste: va aggiornato indicando la versione attuale
    except ValueError:
        pass
    item = github(conn["secret"], "PUT", api_path, body=body)
    return f"File salvato nel repository con il commit {item['commit']['sha'][:7]}: {item['content']['html_url']}"


def gh_branches(conn, repo=""):
    repo = _repo(conn, repo)
    default = github(conn["secret"], "GET", f"/repos/{repo}").get("default_branch", "")
    rows = github(conn["secret"], "GET", f"/repos/{repo}/branches", {"per_page": 100})
    return "\n".join(f"- {b['name']}{' (principale)' if b['name'] == default else ''} → {b['commit']['sha'][:7]}"
                     for b in rows) or "Nessun ramo."


def gh_create_branch(conn, branch, repo="", source=""):
    repo = _repo(conn, repo)
    branch = str(branch).strip()
    if not re.fullmatch(r"[\w./-]{1,200}", branch) or ".." in branch or branch.startswith("/") or branch.endswith("/"):
        raise ValueError("nome del ramo non valido.")
    source = str(source or "").strip() or github(conn["secret"], "GET", f"/repos/{repo}")["default_branch"]
    sha = github(conn["secret"], "GET", f"/repos/{repo}/git/ref/heads/{urllib.parse.quote(source)}")["object"]["sha"]
    github(conn["secret"], "POST", f"/repos/{repo}/git/refs", body={"ref": "refs/heads/" + branch, "sha": sha})
    return f"Ramo «{branch}» creato in {repo} a partire da «{source}» ({sha[:7]})."


def gh_pulls(conn, repo="", state="open"):
    repo = _repo(conn, repo)
    rows = github(conn["secret"], "GET", f"/repos/{repo}/pulls",
                  {"state": state if state in ("open", "closed", "all") else "open", "per_page": 30})
    return "\n".join(f"- #{p['number']} [{p['state']}{', bozza' if p.get('draft') else ''}] {p['title']} "
                     f"({p['head']['ref']} → {p['base']['ref']}, di {p['user']['login']})" for p in rows) or "Nessuna pull request."


def gh_pull(conn, number, repo=""):
    repo = _repo(conn, repo)
    p = github(conn["secret"], "GET", f"/repos/{repo}/pulls/{int(number)}")
    files = github(conn["secret"], "GET", f"/repos/{repo}/pulls/{int(number)}/files", {"per_page": 100})
    text = (f"#{p['number']} {p['title']} [{'unita' if p.get('merged') else p['state']}{', bozza' if p.get('draft') else ''}] "
            f"{p['head']['ref']} → {p['base']['ref']}, di {p['user']['login']}\n{p['html_url']}\n\n{p.get('body') or '(senza descrizione)'}"
            f"\n\nFile modificati ({len(files)}):")
    for f in files:
        text += f"\n\n--- {f['filename']} ({f['status']}, +{f['additions']} -{f['deletions']})\n{(f.get('patch') or '')[:3000]}"
    return _clip(text)


def gh_create_pr(conn, title, head, body="", base="", repo="", draft=False):
    repo = _repo(conn, repo)
    base = str(base or "").strip() or github(conn["secret"], "GET", f"/repos/{repo}")["default_branch"]
    p = github(conn["secret"], "POST", f"/repos/{repo}/pulls",
               body={"title": str(title)[:250], "head": str(head).strip(), "base": base, "body": str(body), "draft": bool(draft)})
    return f"Pull request #{p['number']} aperta ({head} → {base}): {p['html_url']}"


def _schema(name, description, properties=None, required=None):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties or {}, "required": required or []}}}


_REPO = {"type": "string", "description": "Repository come proprietario/nome (facoltativo se ne è impostato uno predefinito)"}
GITHUB_TOOLS = [
    # (nome, funzione, etichetta, scrive, descrizione, parametri, obbligatori)
    ("github_repos", gh_repos, "GitHub: elenco repository", False,
     "Elenca i repository GitHub a cui l'utente ha accesso.", {}, []),
    ("github_read", gh_read, "GitHub: leggi file o cartella", False,
     "Legge un file di un repository GitHub oppure elenca una cartella (path vuoto = radice).",
     {"path": {"type": "string", "description": "Percorso nel repository"}, "repo": _REPO,
      "ref": {"type": "string", "description": "Ramo o commit (facoltativo)"}}, []),
    ("github_issues", gh_issues, "GitHub: elenco issue", False,
     "Elenca issue e pull request di un repository.",
     {"repo": _REPO, "state": {"type": "string", "enum": ["open", "closed", "all"], "description": "Stato, predefinito open"}}, []),
    ("github_issue", gh_issue, "GitHub: leggi issue", False,
     "Legge una issue o pull request con i suoi commenti.",
     {"number": {"type": "integer", "description": "Numero della issue"}, "repo": _REPO}, ["number"]),
    ("github_commits", gh_commits, "GitHub: ultimi commit", False,
     "Elenca gli ultimi commit di un repository.",
     {"repo": _REPO, "count": {"type": "integer", "description": "Quanti commit (1-30)"}}, []),
    ("github_search", gh_search, "GitHub: cerca", False,
     "Cerca su GitHub issue, codice o repository.",
     {"query": {"type": "string", "description": "Testo da cercare, con la sintassi di ricerca di GitHub"},
      "kind": {"type": "string", "enum": ["issues", "code", "repositories"], "description": "Dove cercare, predefinito issues"}}, ["query"]),
    ("github_branches", gh_branches, "GitHub: elenco rami", False,
     "Elenca i rami (branch) di un repository.", {"repo": _REPO}, []),
    ("github_pulls", gh_pulls, "GitHub: elenco pull request", False,
     "Elenca le pull request di un repository.",
     {"repo": _REPO, "state": {"type": "string", "enum": ["open", "closed", "all"], "description": "Stato, predefinito open"}}, []),
    ("github_pull", gh_pull, "GitHub: leggi pull request", False,
     "Legge una pull request: descrizione, rami e modifiche ai file.",
     {"number": {"type": "integer", "description": "Numero della pull request"}, "repo": _REPO}, ["number"]),
    ("github_create_branch", gh_create_branch, "GitHub: crea ramo", True,
     "Crea un nuovo ramo (branch) in un repository. Poi usa github_write_file indicando quel ramo per caricarvi i file.",
     {"branch": {"type": "string", "description": "Nome del nuovo ramo, es. agents/nome/2026-01-31"}, "repo": _REPO,
      "source": {"type": "string", "description": "Ramo di partenza (facoltativo: predefinito quello principale)"}}, ["branch"]),
    ("github_create_pr", gh_create_pr, "GitHub: apri pull request", True,
     "Apre una pull request da un ramo verso un altro.",
     {"title": {"type": "string", "description": "Titolo"}, "head": {"type": "string", "description": "Ramo con le modifiche"},
      "body": {"type": "string", "description": "Descrizione (Markdown)"},
      "base": {"type": "string", "description": "Ramo di destinazione (facoltativo: predefinito quello principale)"}, "repo": _REPO,
      "draft": {"type": "boolean", "description": "true per aprirla come bozza"}}, ["title", "head"]),
    ("github_create_issue", gh_create_issue, "GitHub: crea issue", True,
     "Crea una nuova issue in un repository.",
     {"title": {"type": "string", "description": "Titolo"}, "body": {"type": "string", "description": "Testo (Markdown)"}, "repo": _REPO}, ["title"]),
    ("github_comment", gh_comment, "GitHub: commenta", True,
     "Pubblica un commento su una issue o pull request.",
     {"number": {"type": "integer", "description": "Numero della issue"}, "body": {"type": "string", "description": "Testo del commento"}, "repo": _REPO},
     ["number", "body"]),
    ("github_write_file", gh_write_file, "GitHub: scrivi file", True,
     "Crea o aggiorna un file in un repository con un commit.",
     {"path": {"type": "string", "description": "Percorso del file nel repository"},
      "content": {"type": "string", "description": "Contenuto completo del file"},
      "message": {"type": "string", "description": "Messaggio del commit"}, "repo": _REPO,
      "branch": {"type": "string", "description": "Ramo (facoltativo: predefinito quello principale)"}}, ["path", "content", "message"]),
]


# ------------------------------------------------------------------- API HTTP

def http_request(conns, connector, path="/", method="GET", query=None, body=None):
    conn = next((c for c in conns if c["name"] == str(connector).strip().lower()), None)
    if not conn:
        raise ValueError("connettore inesistente. Disponibili: " + ", ".join(c["name"] for c in conns))
    method = str(method or "GET").upper()
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        raise ValueError("metodo non valido.")
    if method != "GET" and conn["mode"] == "read":
        raise ValueError("questo connettore è in sola lettura: sono ammesse solo richieste GET.")
    path = "/" + str(path or "").lstrip("/")
    if "://" in path or ".." in path.split("?")[0].split("/"):
        raise ValueError("percorso non valido: indica solo la parte dopo l'indirizzo del servizio.")
    url = conn["base_url"] + path
    if isinstance(query, dict) and query:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
    headers = {"User-Agent": "agente-ollama", "Accept": "application/json, text/plain, */*"}
    if conn.get("secret") and conn.get("header"):
        headers[conn["header"]] = conn["secret"]
    data = None
    if body is not None and method != "GET":
        data = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read(2_000_000).decode("utf-8", errors="replace")
            return _clip(f"Stato {resp.status}\n{text}", 8000)
    except urllib.error.HTTPError as exc:
        return _clip(f"Errore: il servizio ha risposto {exc.code}\n{exc.read(20000).decode('utf-8', errors='replace')}", 4000)
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError(f"servizio non raggiungibile ({getattr(exc, 'reason', exc)}).") from None


# ------------------------------------------------------- strumenti per il dot

def tools_for(conns):
    """Strumenti che i connettori di un dot mettono a disposizione: nome -> {fn, schema, label, write}."""
    out = {}
    gh = next((c for c in conns or [] if c["type"] == "github"), None)
    if gh:
        for name, fn, label, write, description, props, required in GITHUB_TOOLS:
            if write and gh["mode"] == "read":
                continue
            if gh.get("repo"):
                description += f" Repository predefinito: {gh['repo']}."
            out[name] = {"fn": (lambda *a, _fn=fn, **k: _fn(gh, *a, **k)), "label": label,
                         "confirm": (lambda args, _w=write: _w and gh["mode"] == "confirm"),
                         "schema": _schema(name, description, props, required)}
    apis = [c for c in conns or [] if c["type"] == "http"]
    if apis:
        listing = "; ".join(f"«{c['name']}» ({c['base_url']}{', sola lettura' if c['mode'] == 'read' else ''})"
                            + (f": {c['note']}" if c.get("note") else "") for c in apis)
        by_name = {c["name"]: c for c in apis}

        def confirm(args):
            conn = by_name.get(str((args or {}).get("connector", "")).strip().lower())
            return bool(conn) and conn["mode"] == "confirm" and str((args or {}).get("method") or "GET").upper() != "GET"

        out["api_request"] = {
            "fn": lambda connector, path="/", method="GET", query=None, body=None:
                http_request(apis, connector, path, method, query, body),
            "label": "Richiesta a un'API collegata", "confirm": confirm,
            "schema": _schema("api_request", "Invia una richiesta HTTP a uno dei servizi collegati dall'utente: " + listing
                              + ". L'autenticazione viene aggiunta in automatico.",
                              {"connector": {"type": "string", "enum": list(by_name), "description": "Nome del servizio collegato"},
                               "path": {"type": "string", "description": "Percorso dopo l'indirizzo del servizio, es. /v1/items"},
                               "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"], "description": "Predefinito GET"},
                               "query": {"type": "object", "description": "Parametri della query (facoltativi)"},
                               "body": {"type": "object", "description": "Corpo JSON per le richieste di scrittura (facoltativo)"}},
                              ["connector", "path"])}
    return out
