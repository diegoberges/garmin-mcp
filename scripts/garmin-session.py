# /// script
# requires-python = ">=3.12"
# dependencies = ["garminconnect>=0.3.22"]
# ///
"""Plan B del gimnasio: inicia sesión en Garmin desde tu ordenador e imprime la sesión para pegarla en el servidor.

Uso: uv run scripts/garmin-session.py | pbcopy
"""

import json
import sys
from getpass import getpass

from garminconnect import Garmin


def ask(question: str) -> str:
    # Prompts go to stderr so that the pipe receives only the session.
    print(question, end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip()


print("La contraseña solo se envía a Garmin y no se guarda.", file=sys.stderr)
garmin = Garmin(
    ask("Email de Garmin: "),
    getpass("Contraseña: ", stream=sys.stderr),
    prompt_mfa=lambda: ask("Código de verificación: "),
)
try:
    garmin.login()
except Exception as exc:
    sys.exit(f"Garmin no ha aceptado el login ({type(exc).__name__}): {exc}")

client = garmin.client
if not (client.di_token and client.di_refresh_token and client.di_client_id):
    sys.exit("Garmin no ha devuelto una sesión renovable. Prueba de nuevo más tarde.")
session = {"access_token": client.di_token, "refresh_token": client.di_refresh_token, "client_id": client.di_client_id}
print(json.dumps(session))
print("Pega esa sesión en el paso 3 de la página del servidor. Trátala como una contraseña.", file=sys.stderr)
