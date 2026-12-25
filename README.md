# garmin-mcp

Servidor MCP propio para **leer tus datos de Garmin Connect y grabar sesiones de gimnasio** desde Claude, ChatGPT o Codex.
Se despliega en tu cuenta de Cloudflare y cabe en el plan gratuito.

- **Leer** usa la Personal API oficial de Garmin.
- **Grabar gimnasio** (opcional) usa la API no oficial de la app, porque la oficial es de solo lectura.

## 1. Desplegar

Necesitas [Node.js](https://nodejs.org) 22 o posterior y una cuenta de Cloudflare.

```bash
npm install
cp .dev.vars.example .dev.vars   # escribe dentro una OWNER_PASSWORD de 12 caracteres o más
npx wrangler login
npm run deploy
```

El primer despliegue crea el almacenamiento y muestra la dirección, `https://garmin-mcp.<tu-subdominio>.workers.dev`.
`.dev.vars` no se sube al repositorio. Para cambiar la contraseña, edítalo y vuelve a desplegar.

## 2. Conectar

Usa la dirección terminada en `/mcp`:

| App | Cómo |
|---|---|
| Claude (web, escritorio y móvil) | En [Conectores](https://claude.ai/customize/connectors), **+ Add → Add custom connector**. Pega la dirección y deja el login detectado, OAuth |
| Claude Code | `claude mcp add --transport http garmin https://…workers.dev/mcp` y luego `/mcp` |
| ChatGPT | Crea un conector MCP (modo desarrollador) con la dirección y OAuth |
| Codex | `codex mcp add garmin --url https://…workers.dev/mcp` |

Se abre una página con tres pasos:

1. **Tu contraseña** (`OWNER_PASSWORD`).
2. **Key de Garmin.** Créala en <https://connect.garmin.com/app/settings/personalApiToken>. Garmin solo la muestra una vez.
3. **Grabar gimnasio**, opcional. Entras en Garmin desde tu navegador y pegas la dirección donde termina.
   Tu contraseña de Garmin nunca pasa por este servidor.

Las siguientes apps solo piden la contraseña. Para cambiar la key, renovar el gimnasio o desconectar todas las apps, abre la
dirección sin `/mcp`.

Si el paso 3 no funciona, inicia sesión desde tu ordenador y pega el resultado en el mismo campo:

```bash
uv run scripts/garmin-session.py | pbcopy
```

## 3. Primera prueba

Haz las pruebas en este orden, en un chat nuevo de Claude. Activa antes el conector en **+ → Connectors**.

1. **El servidor responde.** Abre en el navegador la dirección sin `/mcp`: debe salir la página «Garmin MCP».
2. **Key de Garmin.** Pon ahí la contraseña y la key. Debe salir «La key de Garmin está guardada».
3. **Lectura.** Conecta Claude y pide: *«Con Garmin, dame mi resumen de ayer y mis últimas 3 actividades»*.
   Compara un par de datos con la app de Garmin.
4. **Sesión del gimnasio.** Abre otra vez la página, haz el paso 3 y guarda. Debe salir «El gimnasio está activado».
5. **Escritura.** Pide: *«Apunta en Garmin una sesión llamada PRUEBA, hoy a las 08:00, 10 minutos: press banca con barra,
   1 serie de 5 con 20 kg»*. Acepta el permiso que pide Claude.
6. **Comprobar y limpiar.** Mira en Garmin Connect que PRUEBA tiene la serie y el peso, y bórrala allí: este servidor no borra
   actividades.

| Si pasa esto | Haz esto |
|---|---|
| La página dice que `OWNER_PASSWORD` debe tener 12 caracteres | Cámbiala en `.dev.vars` y repite `npm run deploy` |
| «Garmin rechazó la Personal API key» | Crea otra key y pégala entera |
| «Garmin no aceptó el ticket» | Caduca enseguida: repite el login y pega la dirección sin esperar |
| No ves ninguna dirección con `ticket=ST-`, o el ticket falla siempre | Usa `scripts/garmin-session.py`, explicado arriba |
| Error HTTP 403 al grabar | Garmin puede estar bloqueando a Cloudflare; la lectura no depende de ello |
| «Did not confirm whether the activity was created» | Mira en Garmin antes de repetir, para no duplicarla |
| Cualquier otro error | Ejecuta `npx wrangler tail` y repite la acción para ver el registro |

## Qué se puede pedir

- *«¿Cómo dormí esta semana y cómo va mi HRV?»*
- *«Resume mis últimas 5 carreras.»*
- *«Apunta el gimnasio de hoy a las 18:30, 1 hora: press banca 3x8 con 60 kg y sentadilla 4x6 con 80.»*

| Tools | Para qué |
|---|---|
| `get_daily_summary`, `get_steps`, `get_stress`, `get_body_battery`, `get_hydration` | Métricas de cada día |
| `get_sleep`, `get_hrv`, `get_heart_rate`, `get_spo2`, `get_food_logs` | Detalle de un día; sueño y HRV, también por rango |
| `get_vo2max`, `get_fitness_age`, `get_weight`, `get_profile` | Forma física, peso y perfil |
| `list_activities`, `get_activity`, `get_activity_types` | Actividades |
| `search_exercises`, `get_gym_sets` | Ejercicios de Garmin y series de una sesión |
| `log_gym_session` | **Escribe:** crea una sesión con sus series |
| `set_gym_sets` | **Escribe:** pone las series en una actividad existente, por ejemplo la que grabó el reloj |
| `garmin_api_get` | Cualquier otra lectura de la Personal API |

Las fechas aceptan `YYYY-MM-DD`, `hoy`, `ayer` o `-N`. Las series largas se reducen salvo con `raw=true`.

## Configuración

En `wrangler.jsonc`:

- `TIMEZONE`: zona horaria que define «hoy». Por defecto, `Europe/Madrid`.
- `ALLOWED_REDIRECT_HOSTS`: apps que se pueden conectar. Por defecto, Claude, ChatGPT y las de tu ordenador.

## Cómo funciona

```
Claude / ChatGPT ──► Worker (OAuth, página) ──► Durable Object (MCP, credenciales) ──► Garmin
```

El Durable Object guarda la key y la sesión de Garmin, y es el único que las renueva. Garmin invalida cada token de
renovación al usarlo, así que dos renovaciones a la vez romperían la sesión.

## Seguridad

- Las credenciales se guardan en el almacenamiento de tu cuenta de Cloudflare, que lo cifra en reposo. El código no las cifra
  además: quien entre en tu cuenta de Cloudflare puede llegar a ellas. Activa ahí el doble factor.
- Ninguna tool las devuelve y solo se envían a Garmin.
- La sesión del gimnasio da acceso a **toda** tu cuenta de Garmin. Caduca a los 30 días sin usarla. La API que utiliza no está
  documentada: puede dejar de funcionar sin aviso y su uso puede ir contra los términos de Garmin.
- Tras 5 contraseñas incorrectas desde una IP, o 20 en total, la página se bloquea 15 minutos.
- La Personal API es para uso personal: cada persona debe desplegar su propia copia.

**Si sospechas una fuga:** borra la key en Garmin, cambia tu contraseña de Garmin si activaste el gimnasio, cambia
`OWNER_PASSWORD` y desconecta todas las apps desde la página del servidor.

## Desarrollo

```bash
npm run dev      # http://localhost:8787, usa .dev.vars
npm run check    # tipos
npm test         # tests en el entorno de Cloudflare, con Garmin simulado
```
