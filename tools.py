"""Strumenti che l'agente può usare. Ogni strumento è una funzione Python
descritta con uno schema JSON che viene passato al modello Ollama."""

import ast
import datetime
import html
import json
import math
import operator
import re
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

import plugins

WORKSPACE = Path(__file__).resolve().parent / "workspace"
WORKSPACE.mkdir(exist_ok=True)

MAX_RESULT_CHARS = 12000
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"


def _truncate(text, limit=MAX_RESULT_CHARS):
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n[... troncato: {len(text) - limit} caratteri omessi]"


# ---------------------------------------------------------------- calcolatrice

_BIN_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_NAMES = {k: getattr(math, k) for k in (
    "pi", "e", "tau", "sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2",
    "log", "log2", "log10", "exp", "floor", "ceil", "factorial", "gcd", "degrees",
    "radians", "hypot", "comb", "perm")}
_NAMES.update({"abs": abs, "round": round, "min": min, "max": max, "sum": sum, "pow": pow})


def _eval_node(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 1000 or abs(left) > 1e100):
            raise ValueError("esponente troppo grande")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.Name) and node.id in _NAMES:
        return _NAMES[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _NAMES and not node.keywords:
        return _NAMES[node.func.id](*[_eval_node(a) for a in node.args])
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval_node(e) for e in node.elts]
    raise ValueError("espressione non consentita")


def calculator(expression: str) -> str:
    expression = str(expression).replace("^", "**")
    tree = ast.parse(expression, mode="eval")
    return str(_eval_node(tree.body))


# ------------------------------------------------------------------- data/ora

def current_datetime() -> str:
    now = datetime.datetime.now().astimezone()
    giorni = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]
    return f"{giorni[now.weekday()]} {now.strftime('%Y-%m-%d %H:%M:%S %Z (UTC%z)')}"


# ------------------------------------------------------------------------ web

def _http_get(url, max_bytes=2_000_000, timeout=20):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("sono ammessi solo URL http/https")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "it,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(max_bytes)
        charset = resp.headers.get_content_charset() or "utf-8"
        ctype = resp.headers.get_content_type()
    try:
        return raw.decode(charset, errors="replace"), ctype
    except LookupError:
        return raw.decode("utf-8", errors="replace"), ctype


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "template", "iframe"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
             "section", "article", "header", "footer", "table", "ul", "ol", "pre", "blockquote"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip_depth, self.title, self._in_title = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip_depth += 1
        if tag == "title":
            self._in_title = True
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip_depth:
            self.skip_depth -= 1
        if tag == "title":
            self._in_title = False
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip_depth:
            self.parts.append(data)


def _html_to_text(markup):
    parser = _TextExtractor()
    parser.feed(markup)
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return parser.title.strip(), text.strip()


def fetch_url(url: str) -> str:
    body, ctype = _http_get(url)
    if "html" in ctype:
        title, text = _html_to_text(body)
        return _truncate(f"Titolo: {title}\nURL: {url}\n\n{text}", 8000)
    return _truncate(body, 8000)


def web_search(query: str, max_results: int = 6) -> str:
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
    body, _ = _http_get(url)
    links = re.findall(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', body, re.S)
    snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', body, re.S)
    strip = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
    results = []
    for i, (href, title) in enumerate(links[: max(1, min(int(max_results), 10))]):
        href = html.unescape(href)
        target = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("uddg")
        if target:
            href = target[0]
        elif href.startswith("//"):
            href = "https:" + href
        snippet = strip(snippets[i]) if i < len(snippets) else ""
        results.append(f"{i + 1}. {strip(title)}\n   {href}\n   {snippet}")
    if not results:
        return "Nessun risultato (o il motore di ricerca ha rifiutato la richiesta)."
    return "\n\n".join(results)


# ------------------------------------------------------- file nel workspace

ROOT = WORKSPACE.parent
_RESERVED_DIRS = [ROOT / n for n in ("plugins", "skills", "data", "static", ".claude")]


def allowed_dirs():
    """Cartelle extra, scelte dall'utente nelle impostazioni, in cui l'agente può lavorare."""
    dirs = []
    for raw in plugins._read_config().get("allowed_dirs", []):
        path = Path(raw)
        if path.is_dir():
            dirs.append(path)
    return dirs


def validate_dir(raw):
    """Controlla che una cartella indicata dall'utente si possa aprire all'agente e ne restituisce il percorso."""
    raw = str(raw or "").strip().strip('"')
    if not raw or not Path(raw).is_absolute():
        raise ValueError("Indica il percorso completo della cartella, ad esempio C:\\Users\\nome\\Documenti\\agente.")
    path = Path(raw).resolve()
    if not path.is_dir():
        raise ValueError("La cartella non esiste: creala prima e riprova.")
    if path == Path(path.anchor):
        raise ValueError("Non si può consentire un intero disco: scegli una cartella specifica.")
    if path == ROOT or path in ROOT.parents:
        raise ValueError("Questa cartella contiene il programma dell'agente: scegli una sua sottocartella o un'altra cartella.")
    if any(path == r or r in path.parents or path in r.parents for r in _RESERVED_DIRS):
        raise ValueError("Questa cartella è riservata al funzionamento dell'agente.")
    return path


def add_allowed_dir(raw):
    path = validate_dir(raw)
    with plugins._lock:
        cfg = plugins._read_config()
        current = cfg.get("allowed_dirs", [])
        if str(path) not in current and path != WORKSPACE:
            cfg["allowed_dirs"] = current + [str(path)]
            plugins._write_config(cfg)


def remove_allowed_dir(raw):
    with plugins._lock:
        cfg = plugins._read_config()
        cfg["allowed_dirs"] = [d for d in cfg.get("allowed_dirs", []) if d != str(raw)]
        plugins._write_config(cfg)


# Perimetro ristretto (sandbox) per il thread corrente: lo usano i dot, che lavorano
# senza supervisione. Se non impostato valgono workspace + cartelle consentite.
_sandbox = threading.local()


def set_sandbox(rw, ro=()):
    """rw: cartelle in lettura e scrittura (la prima è la cartella di lavoro); ro: sola lettura."""
    _sandbox.rw, _sandbox.ro = [Path(p) for p in rw], [Path(p) for p in ro]


def clear_sandbox():
    _sandbox.rw = _sandbox.ro = None


def set_elevated(on):
    """Permessi elevati per il thread corrente: file leggibili e scrivibili in tutto il computer.
    Li concede l'utente: dalla chat per la singola richiesta, oppure a un dot con il tasto «Permessi totali»."""
    _sandbox.elevated = bool(on)


def _elevated_path(raw, write, base):
    target = (raw if raw.is_absolute() else base / raw).resolve()
    if any(target == r or r in target.parents for r in _RESERVED_DIRS):
        raise ValueError("percorso non consentito: è una cartella interna del programma dell'agente.")
    inside_program = target == ROOT or ROOT in target.parents
    if write and inside_program and not (target == WORKSPACE or WORKSPACE in target.parents):
        raise ValueError("percorso non consentito: i file del programma dell'agente non si possono modificare.")
    return target


def _bases(write):
    rw = getattr(_sandbox, "rw", None)
    if rw is None:
        return [WORKSPACE, *allowed_dirs()], True
    return (list(rw) if write else list(rw) + list(_sandbox.ro or [])), False


def _safe_path(path, write=False):
    bases, check_reserved = _bases(write)
    raw = Path(str(path or ".").strip().strip('"'))
    target = (raw if raw.is_absolute() else bases[0] / raw).resolve()
    if any(target == base or base in target.parents for base in bases):
        if not check_reserved or not any(target == r or r in target.parents for r in _RESERVED_DIRS):
            return target
    if getattr(_sandbox, "elevated", False):
        return _elevated_path(raw, write, bases[0])   # fuori dal perimetro: tutto il computer, tranne il programma
    if write and not check_reserved and any(target == b or b in target.parents for b in _bases(False)[0]):
        raise ValueError("questa cartella è in sola lettura: puoi leggerla ma non scriverci.")
    raise ValueError(
        "percorso non consentito: puoi leggere e scrivere solo dentro "
        + ", ".join(str(b) for b in bases)
        + ". Di' all'utente che il file non può stare altrove (può aggiungere cartelle dalle impostazioni).")


def list_files(path: str = ".") -> str:
    target = _safe_path(path)
    if not target.exists():
        return "Il percorso non esiste."
    if target.is_file():
        return f"{target.name} ({target.stat().st_size} byte)"
    rows = []
    for item in sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower())):
        rows.append(f"[cartella] {item.name}/" if item.is_dir() else f"{item.name} ({item.stat().st_size} byte)")
    return "\n".join(rows) or "(cartella vuota)"


def read_file(path: str) -> str:
    target = _safe_path(path)
    if not target.is_file():
        return "File non trovato."
    return _truncate(target.read_text(encoding="utf-8", errors="replace"))


def write_file(path: str, content: str) -> str:
    target = _safe_path(path, write=True)
    if target.is_dir():
        raise ValueError("serve un nome di file, non una cartella")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(content), encoding="utf-8")
    return f"Scritti {len(str(content))} caratteri. Percorso reale del file: {target}"


# --------------------------------------------------------- esecuzione Python

def run_python(code: str) -> str:
    try:
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", str(code)],
            cwd=_bases(True)[0][0], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return "Errore: tempo massimo di 30 secondi superato."
    out = proc.stdout
    if proc.stderr:
        out += ("\n" if out else "") + "[stderr]\n" + proc.stderr
    if proc.returncode:
        out += f"\n[codice di uscita {proc.returncode}]"
    return _truncate(out.strip() or "(nessun output)")


# ------------------------------------------------------------------ registro

def _schema(name, description, properties=None, required=None):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": required or []}}}


TOOLS = {
    "calculator": {
        "fn": calculator, "label": "Calcolatrice", "default": True, "risky": False,
        "info": "Calcoli matematici esatti",
        "schema": _schema("calculator",
            "Valuta un'espressione matematica (operatori + - * / // % **, funzioni come sqrt, sin, log, factorial). Usalo per qualsiasi calcolo numerico.",
            {"expression": {"type": "string", "description": "Espressione, es. 'sqrt(2) * 15 / 100'"}}, ["expression"]),
    },
    "current_datetime": {
        "fn": current_datetime, "label": "Data e ora", "default": True, "risky": False,
        "info": "Data e ora correnti del computer",
        "schema": _schema("current_datetime", "Restituisce data e ora locali correnti."),
    },
    "web_search": {
        "fn": web_search, "label": "Ricerca web", "default": True, "risky": False,
        "info": "Cerca su internet (DuckDuckGo)",
        "schema": _schema("web_search",
            "Cerca sul web e restituisce titoli, URL ed estratti. Usalo per informazioni recenti o che non conosci.",
            {"query": {"type": "string", "description": "Testo da cercare"},
             "max_results": {"type": "integer", "description": "Numero di risultati (1-10), predefinito 6"}}, ["query"]),
    },
    "fetch_url": {
        "fn": fetch_url, "label": "Leggi pagina web", "default": True, "risky": False,
        "info": "Scarica e legge il testo di un URL",
        "schema": _schema("fetch_url", "Scarica una pagina web e ne restituisce il testo leggibile.",
            {"url": {"type": "string", "description": "URL completo http/https"}}, ["url"]),
    },
    "list_files": {
        "fn": list_files, "label": "Elenca file", "default": True, "risky": False,
        "info": "Elenca i file nella cartella workspace",
        "schema": _schema("list_files", "Elenca file e cartelle nella cartella di lavoro (workspace).",
            {"path": {"type": "string", "description": "Sottocartella relativa al workspace (predefinita '.') oppure percorso completo di una cartella consentita"}}),
    },
    "read_file": {
        "fn": read_file, "label": "Leggi file", "default": True, "risky": False,
        "info": "Legge un file di testo dal workspace",
        "schema": _schema("read_file", "Legge un file di testo dalla cartella di lavoro (workspace).",
            {"path": {"type": "string", "description": "Percorso relativo al workspace, oppure percorso completo (es. C:\\cartella\\file.md) dentro una cartella consentita dall'utente"}}, ["path"]),
    },
    "write_file": {
        "fn": write_file, "label": "Scrivi file", "default": True, "risky": False,
        "info": "Crea o sovrascrive un file nel workspace",
        "schema": _schema("write_file", "Crea o sovrascrive un file di testo nella cartella di lavoro (workspace).",
            {"path": {"type": "string", "description": "Percorso relativo al workspace, oppure percorso completo (es. C:\\cartella\\file.md) dentro una cartella consentita dall'utente"},
             "content": {"type": "string", "description": "Contenuto completo del file"}}, ["path", "content"]),
    },
    "run_python": {
        "fn": run_python, "label": "Esegui Python", "default": False, "risky": True,
        "info": "Esegue codice Python sul tuo PC senza isolamento (max 30 s)",
        "schema": _schema("run_python",
            "Esegue codice Python e restituisce stdout/stderr. La cartella corrente è il workspace. Usa print() per mostrare i risultati.",
            {"code": {"type": "string", "description": "Codice Python da eseguire"}}, ["code"]),
    },
}


plugins.RESERVED = set(TOOLS) | {"use_skill"}
plugins.reload()


def all_tools():
    """Strumenti integrati più quelli dei plugin attivi."""
    merged = dict(TOOLS)
    merged.update(plugins.tools())
    return merged


def execute(name, args, registry=None):
    tool = (registry or all_tools()).get(name)
    if not tool:
        return f"Errore: strumento '{name}' inesistente."
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except json.JSONDecodeError:
            return "Errore: argomenti non validi (JSON atteso)."
    if not isinstance(args, dict):
        args = {}
    try:
        return str(tool["fn"](**args))
    except TypeError as exc:
        return f"Errore negli argomenti: {exc}"
    except Exception as exc:  # l'errore torna al modello, che può correggersi
        return f"Errore: {type(exc).__name__}: {exc}"
