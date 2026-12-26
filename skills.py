"""Skills: istruzioni riutilizzabili salvate come file Markdown in skills/.
L'agente ne vede l'elenco e carica il testo completo solo quando serve."""

import re
import threading
from pathlib import Path

DIR = Path(__file__).resolve().parent / "skills"
DIR.mkdir(exist_ok=True)
_lock = threading.Lock()


def slugify(name):
    slug = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")
    return slug[:50]


def _parse(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, body = {}, text
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if match:
        body = match.group(2)
        for line in match.group(1).splitlines():
            key, sep, value = line.partition(":")
            if sep:
                meta[key.strip().lower()] = value.strip()
    return {
        "slug": path.stem,
        "name": meta.get("name") or path.stem,
        "description": meta.get("description", ""),
        "enabled": meta.get("enabled", "true").lower() != "false",
        "body": body.strip(),
    }


def list_skills():
    return [_parse(p) for p in sorted(DIR.glob("*.md"))]


def get(slug):
    path = DIR / f"{slugify(slug)}.md"
    return _parse(path) if path.is_file() else None


def save(data):
    name = " ".join(str(data.get("name") or "").split())
    body = str(data.get("body") or "").strip()
    if not name or not body:
        raise ValueError("Servono un nome e le istruzioni della skill.")
    slug = slugify(data.get("slug") or name)
    if not slug:
        raise ValueError("Nome non valido.")
    description = " ".join(str(data.get("description") or "").split())
    enabled = "false" if data.get("enabled") is False else "true"
    with _lock:
        (DIR / f"{slug}.md").write_text(
            f"---\nname: {name}\ndescription: {description}\nenabled: {enabled}\n---\n\n{body}\n",
            encoding="utf-8")
    return get(slug)


def delete(slug):
    path = DIR / f"{slugify(slug)}.md"
    with _lock:
        if path.is_file():
            path.unlink()


def enabled():
    return [s for s in list_skills() if s["enabled"]]


USE_SKILL_SCHEMA = {"type": "function", "function": {
    "name": "use_skill",
    "description": "Carica le istruzioni complete di una skill tra quelle elencate nelle istruzioni di sistema. Chiamalo prima di svolgere un compito coperto da una skill.",
    "parameters": {"type": "object",
                   "properties": {"name": {"type": "string", "description": "Identificativo della skill, es. 'revisione-testo'"}},
                   "required": ["name"]}}}


def load_for_agent(name):
    skill = get(name)
    if not skill or not skill["enabled"]:
        available = ", ".join(s["slug"] for s in enabled()) or "nessuna"
        return f"Errore: skill '{name}' inesistente. Skill disponibili: {available}."
    return f"Istruzioni della skill «{skill['name']}»:\n\n{skill['body']}"
