"""Server web dell'agente: http://localhost:5000
Solo libreria standard di Python, nessuna dipendenza da installare."""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import agent
import dots
import plugins
import providers
import scheduler
import skills
import swarm
import tools

HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "5000"))
STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/pages.js": ("pages.js", "application/javascript; charset=utf-8"),
    "/swarm.js": ("swarm.js", "application/javascript; charset=utf-8"),
    "/dots.js": ("dots.js", "application/javascript; charset=utf-8"),
    "/models.js": ("models.js", "application/javascript; charset=utf-8"),
}
ALLOWED_HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}


class ClientGone(Exception):
    pass


class Handler(BaseHTTPRequestHandler):
    server_version = "OllamaAgent/1.0"

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/chat") or "error" in fmt.lower():
            sys.stderr.write("%s - %s\n" % (self.log_date_time_string(), fmt % args))

    # -- helper ------------------------------------------------------------
    def _send(self, status, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        # blocca richieste arrivate tramite altri nomi host (DNS rebinding)
        if self.headers.get("Host", "") in ALLOWED_HOSTS:
            return True
        self._send(403, {"error": "host non consentito"})
        return False

    # -- GET ---------------------------------------------------------------
    def do_GET(self):
        if not self._host_ok():
            return
        path = self.path.split("?", 1)[0]
        if path in STATIC_FILES:
            name, ctype = STATIC_FILES[path]
            return self._send(200, (STATIC / name).read_bytes(), ctype)
        if path == "/api/models":
            try:
                return self._send(200, {"models": agent.list_models(), "host": agent.OLLAMA_HOST})
            except agent.OllamaError as exc:
                return self._send(502, {"error": str(exc)})
        if path == "/api/tools":
            return self._send(200, {
                "workspace": str(tools.WORKSPACE),
                "default_system": agent.DEFAULT_SYSTEM,
                "tools": [{"name": n, "label": t["label"], "info": t["info"],
                           "default": t["default"], "risky": t["risky"], "plugin": t.get("plugin")}
                          for n, t in tools.all_tools().items()],
            })
        if path == "/api/providers":
            return self._send(200, providers.describe())
        if path == "/api/skills":
            return self._send(200, {"skills": skills.list_skills(), "dir": str(skills.DIR)})
        if path == "/api/plugins":
            return self._send(200, {"plugins": plugins.describe(), "dir": str(plugins.DIR)})
        if path == "/api/folders":
            return self._send(200, {"workspace": str(tools.WORKSPACE),
                                    "folders": [str(d) for d in tools.allowed_dirs()]})
        if path == "/api/dots":
            return self._send(200, {"dots": dots.list_dots()})
        if path == "/api/swarms":
            return self._send(200, {"swarms": swarm.list_swarms()})
        if path == "/api/tasks":
            return self._send(200, {"tasks": scheduler.list_tasks()})
        self._send(404, {"error": "non trovato"})

    # -- POST --------------------------------------------------------------
    def do_POST(self):
        if not self._host_ok():
            return
        # JSON obbligatorio: impedisce a siti esterni di inviare richieste dal browser
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            return self._send(415, {"error": "serve Content-Type application/json"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(payload, dict):
                raise ValueError
        except (ValueError, json.JSONDecodeError):
            return self._send(400, {"error": "JSON non valido"})

        actions = {
            "/api/skills": lambda p: {"skill": skills.save(p)},
            "/api/skills/install": lambda p: skills.install_from_github(p.get("url")),
            "/api/skills/delete": lambda p: skills.delete(p.get("slug", "")),
            "/api/plugins/toggle": lambda p: plugins.set_enabled(str(p.get("id", "")), bool(p.get("enabled"))),
            "/api/plugins/reload": lambda p: plugins.reload(),
            "/api/plugins/settings": lambda p: plugins.save_settings(str(p.get("id", "")), p.get("values")),
            "/api/providers/save": providers.save,
            "/api/providers/refresh": providers.refresh,
            "/api/providers/models": providers.set_models,
            "/api/providers/delete": providers.disconnect,
            "/api/folders": lambda p: tools.add_allowed_dir(p.get("path")),
            "/api/folders/delete": lambda p: tools.remove_allowed_dir(p.get("path")),
            "/api/dots": lambda p: {"dot": dots.save_dot(p)},
            "/api/dots/detail": lambda p: dots.detail(p.get("id")),
            "/api/dots/delete": lambda p: dots.delete_dot(p.get("id")),
            "/api/dots/toggle": lambda p: dots.set_enabled(p.get("id"), bool(p.get("enabled"))),
            "/api/dots/wake": lambda p: dots.wake(p.get("id")),
            "/api/dots/access": lambda p: dots.set_access(p.get("id"), bool(p.get("on"))),
            "/api/dots/message": lambda p: dots.post_message(p.get("id"), p.get("text")),
            "/api/dots/stop": lambda p: dots.stop(p.get("id")),
            "/api/dots/clear": lambda p: dots.clear_chat(p.get("id")),
            "/api/dots/approve": lambda p: dots.resolve_approval(p.get("id"), p.get("approval"), bool(p.get("ok"))),
            "/api/dots/event": lambda p: dots.webhook(p),
            "/api/swarms": lambda p: {"swarm": swarm.save_swarm(p)},
            "/api/swarms/delete": lambda p: swarm.delete_swarm(p.get("id")),
            "/api/tasks": lambda p: {"task": scheduler.save_task(p)},
            "/api/tasks/toggle": lambda p: scheduler.set_enabled(p.get("id"), bool(p.get("enabled"))),
            "/api/tasks/delete": lambda p: scheduler.delete_task(p.get("id")),
            "/api/tasks/run": lambda p: scheduler.run_now(p.get("id")),
        }
        if self.path in actions:
            try:
                return self._send(200, actions[self.path](payload) or {"ok": True})
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
        runners = {"/api/chat": agent.run_agent, "/api/swarms/run": swarm.run}
        if self.path not in runners:
            return self._send(404, {"error": "non trovato"})

        # risposta in streaming: una riga JSON per evento
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True

        def emit(event):
            try:
                self.wfile.write(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n")
                self.wfile.flush()
            except OSError:
                raise ClientGone() from None

        try:
            runners[self.path](payload, emit)
        except ClientGone:
            pass  # l'utente ha premuto Stop o chiuso la pagina
        except Exception as exc:
            try:
                emit({"type": "error", "text": str(exc) or type(exc).__name__})
            except ClientGone:
                pass


def main():
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError as exc:
        sys.exit(f"Impossibile usare la porta {PORT}: {exc}")
    server.daemon_threads = True
    scheduler.start()
    dots.start()
    print(f"Agente Ollama pronto su http://localhost:{PORT}  (Ollama: {agent.OLLAMA_HOST})")
    print("Premi Ctrl+C per fermare.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArresto.")


if __name__ == "__main__":
    main()
