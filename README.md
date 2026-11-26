# garmin-mcp

Servidor MCP para consultar tus datos de Garmin Connect desde Claude (claude.ai web/móvil, Claude Desktop y Claude Code).
Habla directamente con la **Personal API oficial de Garmin** (octubre 2026) por HTTPS, sin SDK de Garmin
ni librerías no oficiales. Es solo lectura y solo accede a tus propios datos.

> Fase 1: solo conexión y lectura. Guardar entrenamientos será una fase posterior.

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

## 3. Despliegue remoto (claude.ai web y móvil)

claude.ai necesita una URL pública. El endpoint `/mcp` está protegido con **OAuth de GitHub**
y un **allowlist** de usuarios: aunque cualquiera puede hacer login con GitHub, solo los logins de
`ALLOWED_GITHUB_USERS` pueden leer tus datos.

1. **GitHub OAuth App** (GitHub → Settings → Developer settings → OAuth Apps → New):
   - Homepage URL: `https://<tu-proyecto>.vercel.app`
   - Authorization callback URL: `https://<tu-proyecto>.vercel.app/auth/callback`
2. **Proyecto en Vercel** a partir de este repo. Vercel lo detecta como Python por `pyproject.toml`, y el entrypoint
   está declarado en `[tool.vercel] entrypoint = "garmin_mcp.asgi:app"`.
3. **Redis**: añade la integración *Upstash for Redis* desde el Marketplace de Vercel. Define `REDIS_URL` (o `KV_URL`).
   Ahí se guarda el estado OAuth (cifrado) y el token de Garmin compartido entre instancias.
4. **Variables de entorno** (ver `.env.example`). Créalas como **Sensitive** y **solo en Production**, para que
   los despliegues *Preview* de otras ramas no reciban la key. Por ejemplo:
   `vercel env add GARMIN_PERSONAL_API_KEY --environment production --sensitive`

   | Variable | Valor |
   |---|---|
   | `GARMIN_PERSONAL_API_KEY` | tu key de Garmin |
   | `BASE_URL` | `https://<tu-proyecto>.vercel.app` |
   | `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` | los de la OAuth App |
   | `ALLOWED_GITHUB_USERS` | tu login de GitHub (separa varios con comas) |
   | `JWT_SIGNING_KEY` | `openssl rand -hex 32` |
   | `REDIS_URL` | lo define Upstash |

5. **Desplegar** y, en claude.ai, ir a **Settings → Connectors → Add custom connector** con la URL
   `https://<tu-proyecto>.vercel.app/mcp`. Claude te mandará al login de GitHub.
   El conector queda disponible también en la app móvil.

Para probar el modo HTTP en local sin OAuth: `uv run garmin-mcp --http --no-auth` (solo en 127.0.0.1).
Con OAuth, en cualquier host con un proceso persistente (Fly.io, Railway, un VPS…): `uv run garmin-mcp --http --host 0.0.0.0`.
Allí Redis es opcional.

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
| `garmin_api_get` | GET genérico a cualquier otro endpoint de solo lectura de la Personal API |

Las fechas aceptan `YYYY-MM-DD`, `today`/`hoy`, `yesterday`/`ayer` o `-N` (hace N días).
Por defecto se consultan los últimos 7 días.
Los rangos largos se dividen automáticamente en varias peticiones. Las series largas se reducen salvo que pidas `raw=true`.

Ejemplos: *«¿Cómo dormí esta semana y cómo va mi HRV?»*, *«Resume mis últimas 5 carreras»*,
*«Compara mi Body Battery de este mes con el anterior»*.

## Seguridad del token de lectura

Hay dos secretos de Garmin:

| Secreto | Vida | Dónde vive |
|---|---|---|
| **Personal API key** | 30 días–1 año | Solo en la variable `GARMIN_PERSONAL_API_KEY` (Vercel: *Sensitive*, solo Production). Nunca en el repo, en Redis ni en logs. |
| **Access token** (JWT) | 24 h, sin refresh | En memoria de cada instancia. En remoto, además en Redis **cifrado** (Fernet con una clave derivada de `JWT_SIGNING_KEY` por HKDF) y con TTL igual a su caducidad. |

- La key solo se envía a `https://personal.connectapi.garmin.com`, que está fijado en el código y no se puede cambiar por variable de entorno.
  Las redirecciones están desactivadas para que el token no salga hacia otro host.
- El nombre de la entrada en Redis es un HMAC de la key: no la revela y, si rotas la key, no se reutiliza el token antiguo.
- Si Redis falla o no puede descifrar (por ejemplo, al rotar `JWT_SIGNING_KEY`), se trata como caché vacía y se pide un token nuevo.
- Ninguna tool devuelve la key ni el token. `garmin_api_get` no puede llamar al endpoint del token.
  Los logs de `httpx` están silenciados y los errores de Garmin al pedir el token no se reenvían.
- El servidor solo expone tools de consulta.
- En remoto, el estado OAuth se guarda cifrado y a GitHub solo se le pide el scope `read:user`.
- Según los términos de Garmin, la Personal API es para uso personal: no compartas el servidor con otras personas.

**Rotar la key:**
1. Crea una nueva en Garmin.
2. Actualiza `GARMIN_PERSONAL_API_KEY` y redespliega.
3. **Borra la antigua en Garmin**: borrarla invalida al momento los tokens que se emitieron con ella.

**Si sospechas una fuga:** borra la key en Garmin, que es lo único que corta el acceso inmediatamente. Después rota `JWT_SIGNING_KEY` y `GITHUB_CLIENT_SECRET`.
