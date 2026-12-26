"""Skills: istruzioni riutilizzabili in skills/. L'agente ne vede l'elenco e carica il testo solo quando serve.

Due formati:
  - semplice: skills/<identificativo>.md, creato e modificato dall'interfaccia;
  - Agent Skills (https://agentskills.io): skills/<identificativo>/SKILL.md, con eventuali file di
    riferimento nella stessa cartella. Si installano da un repository GitHub o copiando la cartella.
Degli Agent Skills si scaricano solo i file di testo: gli script non vengono scaricati né eseguiti."""

import json
import re
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DIR = Path(__file__).resolve().parent / "skills"
DIR.mkdir(exist_ok=True)
_lock = threading.Lock()

TEXT_EXT = {".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".canvas", ".base"}
MAX_FILE = 200_000       # byte per file scaricato
MAX_FILES = 40           # file per skill
MAX_SKILLS = 60          # skill per repository
MAX_BODY = 24_000        # caratteri passati al modello per volta


def slugify(name):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")
    return slug[:50]


def _frontmatter(text):
    """Legge l'intestazione YAML quanto basta: chiavi di primo livello, valori su più righe, virgolette."""
    match = re.match(r"^\ufeff?---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)$", text, re.S)
    if not match:
        return {}, text
    meta, key = {}, None
    for line in match.group(1).splitlines():
        if line[:1] not in (" ", "\t", "") and ":" in line and not line.startswith("#"):
            key, _, value = line.partition(":")
            key = key.strip().lower()
            value = value.strip()
            meta[key] = "" if value in (">", "|", ">-", "|-", ">+", "|+") else value
        elif key and line.strip():
            meta[key] = (meta[key] + " " + line.strip()).strip()
    for k, v in meta.items():
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            meta[k] = v[1:-1]
    return meta, match.group(2)


def _extra_files(folder):
    out = []
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.name != "SKILL.md" and not path.name.startswith(".") and path.suffix.lower() in TEXT_EXT:
            out.append(path.relative_to(folder).as_posix())
    return out[:MAX_FILES]


def _parse(path):
    """path: file .md (formato semplice) oppure cartella con SKILL.md (Agent Skills)."""
    folder = path if path.is_dir() else None
    text = (folder / "SKILL.md" if folder else path).read_text(encoding="utf-8", errors="replace")
    meta, body = _frontmatter(text)
    slug = path.name if folder else path.stem
    skill = {
        "slug": slug,
        "name": meta.get("name") or slug,
        "description": " ".join(meta.get("description", "").split()),
        "body": body.strip(),
        "format": "agent" if folder else "simple",
        "files": _extra_files(folder) if folder else [],
        "source": "",
    }
    if folder:
        skill["enabled"] = not (folder / ".disabled").exists()
        try:
            skill["source"] = (folder / ".source").read_text(encoding="utf-8").strip()[:300]
        except OSError:
            pass
    else:
        skill["enabled"] = meta.get("enabled", "true").lower() != "false"
    return skill


def _paths():
    found = {}
    for path in sorted(DIR.iterdir()):
        if path.is_dir() and (path / "SKILL.md").is_file() and slugify(path.name) == path.name:
            found[path.name] = path
        elif path.is_file() and path.suffix == ".md":
            found.setdefault(path.stem, path)
    return found


def list_skills():
    out = []
    for path in _paths().values():
        try:
            out.append(_parse(path))
        except OSError:
            pass
    return sorted(out, key=lambda s: s["slug"])


def get(slug):
    path = _paths().get(slugify(slug))
    return _parse(path) if path else None


def save(data):
    current = get(data.get("slug")) if data.get("slug") else None
    if current and current["format"] == "agent":
        # le skill installate non si modificano dall'interfaccia: si possono solo attivare o disattivare
        marker = DIR / current["slug"] / ".disabled"
        with _lock:
            if data.get("enabled") is False:
                marker.write_text("", encoding="utf-8")
            else:
                marker.unlink(missing_ok=True)
        return get(current["slug"])
    name = " ".join(str(data.get("name") or "").split())
    body = str(data.get("body") or "").strip()
    if not name or not body:
        raise ValueError("Servono un nome e le istruzioni della skill.")
    slug = slugify(data.get("slug") or name)
    if not slug:
        raise ValueError("Nome non valido.")
    if (DIR / slug).is_dir():
        raise ValueError(f"Esiste già una skill installata con l'identificativo «{slug}»: scegli un altro nome.")
    description = " ".join(str(data.get("description") or "").split())
    enabled = "false" if data.get("enabled") is False else "true"
    with _lock:
        (DIR / f"{slug}.md").write_text(
            f"---\nname: {name}\ndescription: {description}\nenabled: {enabled}\n---\n\n{body}\n",
            encoding="utf-8")
    return get(slug)


def delete(slug):
    path = _paths().get(slugify(slug))
    with _lock:
        if path and path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path and path.is_file():
            path.unlink()


def enabled():
    return [s for s in list_skills() if s["enabled"]]


USE_SKILL_SCHEMA = {"type": "function", "function": {
    "name": "use_skill",
    "description": "Carica le istruzioni complete di una skill tra quelle elencate nelle istruzioni di sistema. Chiamalo prima di svolgere un compito coperto da una skill. Con 'file' carica uno dei file di riferimento che la skill elenca.",
    "parameters": {"type": "object",
                   "properties": {"name": {"type": "string", "description": "Identificativo della skill, es. 'revisione-testo'"},
                                  "file": {"type": "string", "description": "Facoltativo: file di riferimento della skill, es. 'references/ESEMPI.md'"}},
                   "required": ["name"]}}}


def _clip(text):
    return text if len(text) <= MAX_BODY else text[:MAX_BODY] + "\n\n[…testo troncato: la skill è più lunga di quanto mostrato]"


def load_for_agent(name, file=""):
    skill = get(name)
    if not skill or not skill["enabled"]:
        available = ", ".join(s["slug"] for s in enabled()) or "nessuna"
        return f"Errore: skill '{name}' inesistente. Skill disponibili: {available}."
    if file:
        wanted = str(file).replace("\\", "/").lstrip("./")
        if wanted not in skill["files"]:
            return f"Errore: la skill «{skill['slug']}» non ha il file '{file}'. File disponibili: {', '.join(skill['files']) or 'nessuno'}."
        text = (DIR / skill["slug"] / wanted).read_text(encoding="utf-8", errors="replace")
        return f"File '{wanted}' della skill «{skill['name']}»:\n\n{_clip(text)}"
    text = f"Istruzioni della skill «{skill['name']}»:\n\n{_clip(skill['body'])}"
    if skill["files"]:
        text += ("\n\nFile di riferimento di questa skill (caricali solo se servono, con use_skill e il parametro file): "
                 + ", ".join(skill["files"]))
    return text


# ------------------------------------------------------------ installazione da GitHub

def _http(url, limit):
    req = urllib.request.Request(url, headers={"User-Agent": "agente-ollama", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file troppo grande")
    return data


def install_from_github(url):
    """Installa le skill in formato Agent Skills trovate in un repository GitHub pubblico.
    Accetta 'proprietario/repo' o l'indirizzo del repository, anche di una sua sottocartella."""
    text = str(url or "").strip()
    match = re.fullmatch(r"(?:https?://github\.com/)?([\w.-]+)/([\w.-]+?)(?:\.git)?(?:/tree/([^/]+)(?:/(.+?))?)?/?", text)
    if not match:
        raise ValueError("Indica un repository GitHub, ad esempio obsidianmd/obsidian-skills oppure https://github.com/proprietario/repo.")
    owner, repo, ref, sub = match.group(1), match.group(2), match.group(3) or "HEAD", (match.group(4) or "").strip("/")
    q = urllib.parse.quote
    try:
        tree = json.loads(_http(f"https://api.github.com/repos/{q(owner)}/{q(repo)}/git/trees/{q(ref, safe='')}?recursive=1", 8_000_000))
    except urllib.error.HTTPError as exc:
        hints = {404: "repository o ramo non trovato (deve essere pubblico)", 403: "GitHub ha rifiutato la richiesta: troppe richieste, riprova tra qualche minuto"}
        raise ValueError(f"GitHub ha risposto {exc.code}: {hints.get(exc.code, 'richiesta non riuscita')}.") from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ValueError(f"Non riesco a raggiungere GitHub ({type(exc).__name__}).") from None

    blobs = {item["path"]: item.get("size", 0) for item in tree.get("tree", []) if item.get("type") == "blob"}
    roots = sorted(p[:-len("/SKILL.md")] for p in blobs
                   if p.endswith("/SKILL.md") and (not sub or p.startswith(sub + "/")))
    if not roots:
        raise ValueError("In questo repository non ho trovato skill (cartelle con un file SKILL.md).")
    source = f"https://github.com/{owner}/{repo}"
    installed, skipped = [], []

    for root in roots[:MAX_SKILLS]:
        slug = slugify(root.rsplit("/", 1)[-1])
        target = DIR / slug
        if not slug:
            continue
        if (DIR / f"{slug}.md").exists():
            skipped.append(f"{slug}: esiste già una tua skill con questo identificativo")
            continue
        if target.exists():
            try:
                same = (target / ".source").read_text(encoding="utf-8").strip() == source
            except OSError:
                same = False
            if not same:
                skipped.append(f"{slug}: esiste già una skill con questo identificativo, installata da un'altra origine")
                continue
        files = [p for p in sorted(blobs) if p.startswith(root + "/") and Path(p).suffix.lower() in TEXT_EXT
                 and blobs[p] <= MAX_FILE and ".." not in p.split("/")][:MAX_FILES]
        try:
            contents = {p[len(root) + 1:]: _http(f"https://raw.githubusercontent.com/{q(owner)}/{q(repo)}/{q(ref, safe='')}/{q(p)}", MAX_FILE)
                        for p in files}
        except (urllib.error.URLError, OSError, ValueError) as exc:
            skipped.append(f"{slug}: scaricamento non riuscito ({type(exc).__name__})")
            continue
        with _lock:
            was_enabled = target.exists() and not (target / ".disabled").exists()
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
            for rel, data in contents.items():
                dest = (target / rel).resolve()
                if target.resolve() not in dest.parents:
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            (target / ".source").write_text(source, encoding="utf-8")
            if not was_enabled:
                # le skill nuove arrivano disattivate: decidi tu quali far vedere all'agente
                (target / ".disabled").write_text("", encoding="utf-8")
        installed.append(slug)
    if len(roots) > MAX_SKILLS:
        skipped.append(f"altre {len(roots) - MAX_SKILLS} skill oltre il limite di {MAX_SKILLS}")
    return {"installed": installed, "skipped": skipped, "source": source}
