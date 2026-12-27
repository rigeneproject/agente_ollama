"""GitHub nella chat: repository, file, issue e pull request tramite un token di accesso personale."""

import connectors
import plugins

# impostazioni che l'utente compila nella sezione Plugin; i valori segreti non vengono mai mostrati
SETTINGS = [
    {"key": "token", "label": "Token di accesso personale di GitHub", "secret": True},
    {"key": "repo", "label": "Repository predefinito (proprietario/nome, facoltativo)", "secret": False},
]


def _conn():
    token = plugins.setting("github", "token")
    if not token:
        raise ValueError("manca il token di GitHub: inseriscilo nella sezione Plugin.")
    return {"secret": token, "repo": plugins.setting("github", "repo"), "mode": "auto"}


TOOLS = [{
    "name": name, "label": label, "description": description, "parameters": props, "required": required,
    "function": (lambda *a, _fn=fn, **k: _fn(_conn(), *a, **k)),
} for name, fn, label, write, description, props, required in connectors.GITHUB_TOOLS
    if name != "github_write_file"]
