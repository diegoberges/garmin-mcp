import type { ConsentDescription } from "@cloudflare/workers-oauth-provider";
import { LOGIN_URL } from "./connect-api";

const KEY_URL = "https://connect.garmin.com/app/settings/personalApiToken";

const HEADERS = {
  "Content-Type": "text/html; charset=utf-8",
  "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'",
  "X-Frame-Options": "DENY",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "same-origin",
  "Cache-Control": "no-store",
};

const STYLE = `
:root { color-scheme: light dark; font: 16px/1.5 system-ui, sans-serif }
body { max-width: 34rem; margin: 0 auto; padding: 2rem 1rem }
h1 { font-size: 1.5rem; line-height: 1.25 }
fieldset { border: 1px solid #8886; border-radius: .75rem; margin: 0 0 1rem; padding: .75rem 1rem 1rem }
legend { font-weight: 600; padding: 0 .4rem }
p { margin: .25rem 0 .75rem }
label { display: block }
input[type=password], textarea { box-sizing: border-box; width: 100%; margin-top: .25rem; padding: .65rem; font: inherit; border: 1px solid #888; border-radius: .5rem }
button { padding: .7rem 1.2rem; font: inherit; border: 1px solid #888; border-radius: .5rem; cursor: pointer }
button.main { background: #0b63ce; border-color: #0b63ce; color: #fff; font-weight: 600 }
.notice { border-left: 4px solid #0b63ce; padding: .5rem .8rem; background: #0b63ce1a }
.error { border-color: #c5221f; background: #c5221f1a }
code { overflow-wrap: anywhere }`;

export const escapeHtml = (text: string) => text.replace(/[&<>"']/g, (char) => `&#${char.charCodeAt(0)};`);

export function page(title: string, body: string, status = 200, headers?: Headers): Response {
  const merged = new Headers(headers);
  for (const [name, value] of Object.entries(HEADERS)) merged.set(name, value);
  const html = `<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>${escapeHtml(title)}</title><style>${STYLE}</style><h1>${escapeHtml(title)}</h1>${body}</html>`;
  return new Response(html, { status, headers: merged });
}

const notices = (texts: string[], kind: "error" | "") =>
  texts.map((text) => `<p class="notice ${kind}"${kind && ' role="alert"'}>${escapeHtml(text)}</p>`).join("");

/** The only form of the server: it connects an app when there is a `client`, and otherwise updates the credentials. */
export function setupPage(options: {
  client?: ConsentDescription;
  handle?: string;
  errors?: string[];
  headers?: Headers;
}): Response {
  const { client, handle, errors = [], headers } = options;
  const who = client
    ? `<p><strong>${escapeHtml(client.clientName)}</strong> podrá leer tus datos de Garmin y, si activas el gimnasio, grabar
sesiones. El acceso se enviará a <strong>${escapeHtml(client.redirectHost)}</strong>.</p>
${client.redirectIsLoopback ? notices(["Es una app de tu ordenador. Sigue solo si acabas de iniciar tú la conexión desde ella."], "") : ""}`
    : "<p>Cambia aquí la key de Garmin o la sesión del gimnasio. Lo que dejes vacío no se toca.</p>";
  const buttons = client
    ? `<button class="main" name="decision" value="approve">Conectar</button> <button name="decision" value="deny" formnovalidate>Cancelar</button>`
    : `<button class="main">Guardar</button>`;
  return page(
    client ? "Conectar con Garmin" : "Garmin MCP",
    `${who}${notices(errors, "error")}
<form method="post">
${handle ? `<input type="hidden" name="handle" value="${escapeHtml(handle)}">` : ""}
<fieldset><legend>1. Tu contraseña</legend>
<label>La que elegiste al desplegar (<code>OWNER_PASSWORD</code>)
<input type="password" name="password" autocomplete="current-password" required autofocus></label></fieldset>
<fieldset><legend>2. Key de Garmin</legend>
<p><a href="${KEY_URL}" target="_blank" rel="noreferrer">Crear la key en Garmin</a>. Solo la primera vez o cuando caduque.</p>
<label>Personal API key
<input type="password" name="garmin_key" autocomplete="off" placeholder="Vacío = conservar la actual"></label></fieldset>
<fieldset><legend>3. Grabar gimnasio (opcional)</legend>
<p>Usa la API no oficial de Garmin: puede dejar de funcionar y da acceso a toda tu cuenta.</p>
<p><a href="${escapeHtml(LOGIN_URL)}" target="_blank" rel="noreferrer">Entrar en Garmin</a>. Al terminar verás una página en blanco
o de error: copia su dirección, que contiene <code>ticket=ST-</code>, y pégala aquí enseguida.</p>
<label>Dirección copiada
<textarea name="gym_login" rows="3" autocomplete="off" spellcheck="false" placeholder="Vacío = no cambiar nada"></textarea></label></fieldset>
${client ? "" : `<p><label><input type="checkbox" name="disconnect"> Desconectar todas las apps (Claude, ChatGPT...)</label></p>`}
<p>${buttons}</p>
</form>`,
    errors.length ? 400 : 200,
    headers,
  );
}

export function savedPage(gymReady: boolean, disconnected: boolean): Response {
  const texts = ["La key de Garmin está guardada.", gymReady ? "El gimnasio está activado." : "El gimnasio no está activado."];
  if (disconnected) texts.push("Se han desconectado todas las apps.");
  return page("Todo listo", notices(texts, ""));
}
