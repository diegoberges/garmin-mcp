"""`garmin-mcp login`: get a Garmin Connect session, run on the user's own computer."""

from __future__ import annotations

import asyncio
import sys
from getpass import getpass
from pathlib import Path

from .connect import FileSessionStore, Session


def run_login(session_file: Path, *, remote: bool) -> None:
    try:
        from garminconnect import Garmin
    except ImportError:
        sys.exit("Falta la dependencia de login. Ejecuta: uv run --extra login garmin-mcp login")

    print("La contraseña solo se envía a Garmin y no se guarda.", file=sys.stderr)
    # Prompts go to stderr so that `login --remote | pbcopy` copies only the session.
    print("Email de Garmin: ", end="", file=sys.stderr, flush=True)
    email = sys.stdin.readline().strip()
    password = getpass("Contraseña: ", stream=sys.stderr)

    def ask_mfa() -> str:
        print("Código de verificación: ", end="", file=sys.stderr, flush=True)
        return sys.stdin.readline().strip()

    garmin = Garmin(email, password, prompt_mfa=ask_mfa)
    try:
        garmin.login()
    except Exception as exc:
        sys.exit(f"Garmin no ha aceptado el login ({type(exc).__name__}): {exc}")
    client = garmin.client
    if not (client.di_token and client.di_refresh_token and client.di_client_id):
        sys.exit("Garmin no ha devuelto una sesión renovable. Prueba de nuevo más tarde.")

    session = Session(client.di_token, client.di_refresh_token, client.di_client_id)
    if remote:
        print(session.to_json())
        print("Pega esa sesión en la página de login del servidor. Trátala como una contraseña.", file=sys.stderr)
    else:
        asyncio.run(FileSessionStore(session_file).save(session))
        print(f"Sesión guardada en {session_file}", file=sys.stderr)
