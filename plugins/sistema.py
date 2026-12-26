"""Informazioni sul computer: sistema operativo, processore, spazio su disco."""

import os
import platform
import shutil


def info_sistema() -> str:
    righe = [
        f"Sistema operativo: {platform.system()} {platform.release()} ({platform.version()})",
        f"Processore: {platform.processor() or platform.machine()} - {os.cpu_count()} core logici",
        f"Python: {platform.python_version()}",
    ]
    unita_possibili = [f"{lettera}:\\" for lettera in "CDEFGH"] if os.name == "nt" else ["/"]
    for unita in unita_possibili:
        if os.path.exists(unita):
            uso = shutil.disk_usage(unita)
            righe.append(f"Disco {unita} {uso.free / 1e9:.1f} GB liberi su {uso.total / 1e9:.1f} GB")
    return "\n".join(righe)


TOOLS = [{
    "name": "info_sistema",
    "label": "Info di sistema",
    "description": "Restituisce sistema operativo, processore e spazio libero sui dischi del computer.",
    "parameters": {},
    "required": [],
    "function": info_sistema,
}]
