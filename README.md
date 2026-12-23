# garmin-mcp

Servidor MCP para consultar tus datos de Garmin Connect desde Claude (web, móvil, Desktop y Claude Code), ChatGPT y Codex.
Habla directamente con la **Personal API oficial de Garmin** (octubre 2026) por HTTPS, sin SDK de Garmin
ni librerías no oficiales. Solo accede a tus propios datos.

También puede **grabar sesiones de gimnasio** (opcional). La API oficial es de solo lectura, así que esa parte usa la
API no oficial de Garmin Connect: ver [Grabar sesiones de gimnasio](#4-grabar-sesiones-de-gimnasio-opcional).

## 1. Crear la Personal API Key

1. Entra en <https://connect.garmin.com/app/settings/personalApiToken>.
2. Pulsa **Create Key**, acepta los términos y elige la caducidad (30 días, 90 días, 180 días o 1 año).
3. Copia la key: **solo se muestra una vez**. Guárdala como una contraseña.

El servidor canjea la key por un access token de 24 h y lo renueva solo; no hay refresh tokens.
Cuando la key caduque (Garmin avisa por email una semana antes), crea otra y actualiza `GARMIN_PERSONAL_API_KEY`.

## 2. Uso local (Claude Code / Claude Desktop)

Requiere [uv](https://docs.astral.sh/uv/), que instala Python 3.12 automáticamente.

```bash
uv sync
uv run pytest            # tests con respuestas mockeadas
```

**Claude Code:**

```bash
claude mcp add garmin -e GARMIN_PERSONAL_API_KEY=<tu-key> -- uv run --directory /ruta/a/garmin-mcp garmin-mcp
```

**Codex:**

```bash
codex mcp add garmin --env GARMIN_PERSONAL_API_KEY=<tu-key> -- uv run --directory /ruta/a/garmin-mcp garmin-mcp
```

**Claude Desktop** (`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "garmin": {
      "command": "uv",
      "args": ["run", "--directory", "/ruta/a/garmin-mcp", "garmin-mcp"],
      "env": { "GARMIN_PERSONAL_API_KEY": "<tu-key>" }
    }
  }
}
```

En local, el access token solo vive en memoria: no se escribe a disco y se pide uno nuevo cada vez que arranca el servidor.

Para inspeccionar el servidor: `npx @modelcontextprotocol/inspector uv run garmin-mcp`.

## 3. Despliegue remoto (Claude y ChatGPT)

Claude y ChatGPT necesitan una URL pública. El endpoint `/mcp` está protegido por un **login propio del servidor**:
al conectar el conector, se abre una página donde pones tu **contraseña de dueño** y, la primera vez,
tu **key de Garmin**. No hace falta cuenta de GitHub ni de ningún otro proveedor.

1. **Proyecto en Vercel** a partir de este repo. Vercel lo detecta como Python por `pyproject.toml`, y el entrypoint
   está declarado en `[tool.vercel] entrypoint = "garmin_mcp.asgi:app"`.
2. **Redis**: añade la integración *Upstash for Redis* desde el Marketplace de Vercel. Define `REDIS_URL` (o `KV_URL`).
3. **Variables de entorno** (ver `.env.example`). Créalas como **Sensitive** y **solo en Production**, para que
   los despliegues *Preview* de otras ramas no las reciban:

   ```bash
   vercel env add OWNER_PASSWORD --environment production --sensitive
   vercel env add JWT_SIGNING_KEY --environment production --sensitive   # valor: openssl rand -hex 32
   vercel env add BASE_URL --environment production                      # https://<tu-proyecto>.vercel.app
   ```

   | Variable | Valor |
   |---|---|
   | `BASE_URL` | `https://<tu-proyecto>.vercel.app` |
   | `OWNER_PASSWORD` | contraseña larga (mínimo 12 caracteres); es la que pondrás al conectar |
   | `JWT_SIGNING_KEY` | `openssl rand -hex 32`; cifra todo lo que se guarda en Redis |
   | `REDIS_URL` | lo define Upstash |
   | `GARMIN_PERSONAL_API_KEY` | *opcional*: si no la pones, la introduces en la página de login |
   | `ALLOWED_REDIRECT_HOSTS` | *opcional*: por defecto `claude.ai,claude.com,chatgpt.com,localhost,127.0.0.1` |

4. **Desplegar** y, en claude.ai, ir a **Settings → Connectors → Add custom connector** con la URL
   `https://<tu-proyecto>.vercel.app/mcp`.
   Se abrirá la página de login: pon la contraseña y pega la key de Garmin.
   El conector queda disponible en claude.ai, en Claude Desktop y en la app móvil.
   En **ChatGPT**, crea un conector MCP personalizado (modo desarrollador) con la misma URL y autenticación OAuth.

Para probar el modo HTTP en local sin login: `uv run garmin-mcp --http --no-auth` (solo en 127.0.0.1).
En un host con proceso persistente (Fly.io, Railway, un VPS…): `uv run garmin-mcp --http --host 0.0.0.0`,
con las mismas variables. Allí Redis es opcional, pero sin él las sesiones se pierden al reiniciar.

## 4. Grabar sesiones de gimnasio (opcional)

Usa la API privada de la app Garmin Connect, porque la oficial no permite escribir. Garmin no la documenta ni la
soporta: puede dejar de funcionar sin aviso y su uso puede ir contra sus términos.

Inicia sesión **una vez, en tu ordenador**. La contraseña solo se envía a Garmin y no se guarda:

```bash
uv run --extra login garmin-mcp login                    # uso local
uv run --extra login garmin-mcp login --remote | pbcopy  # servidor remoto: copia la sesión
```

Para el servidor remoto, reconecta el conector y pega la sesión en el campo *Garmin Connect session* de la página de login.
Haz un login distinto para cada servidor: si comparten sesión, se invalidan entre sí.

La sesión se renueva sola al usarla. Caduca tras unos 30 días sin grabar ni consultar series; entonces repite el login.

Ejemplo: *«Apunta el gimnasio de hoy a las 18:30, 1 hora: press banca 3x8 con 60 kg y sentadilla 4x6 con 80»*.
Si el reloj ya grabó la actividad, las series se añaden a esa en vez de crear otra.

## Tools

| Tool | Qué devuelve |
|---|---|
| `get_profile` | Ajustes del perfil y zonas de FC |
| `get_daily_summary` | Resumen diario: pasos, calorías, FC en reposo, estrés, Body Battery… |
| `get_sleep` | Sueño de una noche (detallado) o resúmenes por rango |
| `get_heart_rate` | FC de un día con serie intradía |
| `get_hrv` | HRV de una noche o por rango |
| `get_body_battery` / `get_stress` / `get_steps` | Métricas diarias por rango |
| `get_spo2` / `get_hydration` / `get_food_logs` | SpO2, hidratación, nutrición |
| `get_vo2max` / `get_fitness_age` / `get_weight` | Métricas de forma física y peso |
| `list_activities` / `get_activity` / `get_activity_types` | Actividades y su detalle |
| `search_exercises` / `get_gym_sets` | Nombres de ejercicios de Garmin y series de una actividad de fuerza |
| `log_gym_session` | **Escribe:** crea una actividad de fuerza con sus series |
| `set_gym_sets` | **Escribe:** pone las series en una actividad existente; no pisa las que haya sin permiso |
| `garmin_api_get` | GET genérico a cualquier otro endpoint de solo lectura de la Personal API |

Las fechas aceptan `YYYY-MM-DD`, `today`/`hoy`, `yesterday`/`ayer` o `-N` (hace N días).
Por defecto se consultan los últimos 7 días.
«Hoy» se calcula en `Europe/Madrid`; para otra zona, define `TIMEZONE` (p. ej. `America/New_York`).
Los rangos largos se dividen automáticamente en varias peticiones. Las series largas se reducen salvo que pidas `raw=true`.

Ejemplos: *«¿Cómo dormí esta semana y cómo va mi HRV?»*, *«Resume mis últimas 5 carreras»*,
*«Compara mi Body Battery de este mes con el anterior»*.

## Seguridad

### Acceso al servidor
- **Login propio.** Claude se conecta con OAuth estándar (registro dinámico + código de autorización con PKCE),
  y la autorización la da la página `/login` tras comprobar `OWNER_PASSWORD`.
- **Solo vuelve a Claude o ChatGPT.** Un cliente OAuth solo puede registrarse si redirige a claude.ai, claude.com, chatgpt.com o localhost.
  Así, un cliente creado por un atacante no puede recibir el código aunque consiga que entres en su enlace.
- **Límite de intentos.** Tras 5 contraseñas incorrectas desde una IP, o 20 en total, el login se bloquea 15 minutos.
- **Tokens propios.** Son aleatorios y se guardan por su hash. El de acceso dura 1 h y el de refresco 30 días.
  El de refresco rota en cada uso y no se puede reutilizar.
- **Página endurecida:** CSP estricta, no se puede incrustar en otra web (anti-clickjacking) y sin caché.

### La key y el token de Garmin

| Secreto | Vida | Dónde vive |
|---|---|---|
| **Personal API key** | 30 días–1 año | En Redis **cifrada** si la pegaste en el login, o en la variable `GARMIN_PERSONAL_API_KEY` (*Sensitive*, solo Production). Nunca en el repo ni en logs. |
| **Sesión de Garmin Connect** (opcional) | ~30 días, se renueva al usarla | En local, en `~/.config/garmin-mcp/session.json` (solo legible por ti). En remoto, en Redis **cifrada**. Da acceso a **toda tu cuenta**, no solo a leer. |
| **Access token** (JWT) | 24 h, sin refresh | En memoria de cada instancia y en Redis **cifrado**, con TTL igual a su caducidad. |

- **Cifrado.** Todo lo que se guarda en Redis (key, token, sesiones de Claude) se cifra con Fernet, con una clave derivada de `JWT_SIGNING_KEY`.
- **Validación previa.** Antes de guardar una key nueva se comprueba con Garmin. Si Garmin la rechaza, no se guarda.
- **Cambio de key.** Al cambiar la key, el token anterior deja de usarse automáticamente.
- **Destino único.** La key solo se envía a `https://personal.connectapi.garmin.com`, fijado en el código.
  Las redirecciones están desactivadas para que el token no salga hacia otro host.
- **Fallos de Redis.** Si Redis falla o no puede descifrar, se trata como dato ausente: se pide un token nuevo, o Claude vuelve a conectarse.
- **Nada sale por las tools.** Ninguna tool devuelve la key, el token ni la sesión, y `garmin_api_get` no puede llamar al endpoint del token.
- **Logs.** Los logs de `httpx` están silenciados y los errores de Garmin al canjear la key no se reenvían.
- **Uso personal.** Según los términos de Garmin, la Personal API es para uso personal: cada persona debe desplegar su propia copia.

**Rotar la key:**
1. Crea una nueva en Garmin.
2. Reconecta el conector en Claude y pégala en la página de login.
3. **Borra la antigua en Garmin**: borrarla invalida al momento los tokens que se emitieron con ella.

**Si sospechas una fuga:**
1. Borra la key en Garmin: corta al momento el acceso por la API oficial. Si configuraste el gimnasio, cambia también
   tu contraseña de Garmin.
2. Cambia `OWNER_PASSWORD` y `JWT_SIGNING_KEY` y redespliega. Al cambiar `JWT_SIGNING_KEY`, todas las sesiones quedan anuladas.
