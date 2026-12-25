import { GarminError, UnknownOutcomeError } from "./errors";
import { jwtClaims, jwtExpiry, send } from "./http";

const API_URL = "https://connectapi.garmin.com";
const TOKEN_URL = "https://diauth.garmin.com/di-oauth2-service/oauth/token";
const TICKET_GRANT = "https://connectapi.garmin.com/di-oauth2-service/oauth/grant/service_ticket";
const HOUR_MS = 3_600_000;

/** The app whose login page the browser opens; Garmin sends the ticket to `SERVICE_URL`. */
const SERVICE_URL = "https://mobile.integration.garmin.com/gcm/android";
export const LOGIN_URL = `https://sso.garmin.com/mobile/sso/en_US/sign-in?${new URLSearchParams({
  clientId: "GCM_ANDROID_DARK",
  service: SERVICE_URL,
})}`;

/** Garmin renames this id from time to time; the newest goes first. */
const CLIENT_IDS = [
  "GARMIN_CONNECT_MOBILE_ANDROID_DI_2025Q2",
  "GARMIN_CONNECT_MOBILE_ANDROID_DI_2024Q4",
  "GARMIN_CONNECT_MOBILE_ANDROID_DI",
];

const APP_HEADERS = {
  "User-Agent": "GCM-Android-5.23",
  "X-Garmin-User-Agent":
    "com.garmin.android.apps.connectmobile/5.23; ; Google/sdk_gphone64_arm64/google; Android/33; Dalvik/2.1.0",
  "X-Garmin-Client-Platform": "Android",
  Accept: "application/json",
};
const LOGIN_HINT = "The user must repeat the gym step on this server's home page.";

interface Session {
  accessToken: string;
  refreshToken: string;
  clientId: string;
}

/**
 * Client of Garmin Connect's unofficial API, used only for gym sessions because the official one is read-only.
 *
 * The refresh token lasts 30 days and is replaced on every use, so a renewal is stored before anything else.
 */
export class ConnectApi {
  #renewal?: Promise<Session>;

  constructor(private readonly storage: SyncKvStorage) {}

  get configured(): boolean {
    return this.#stored !== undefined;
  }

  get #stored(): Session | undefined {
    return this.storage.get<Session>("connect-session");
  }

  /** Accepts the address where Garmin's login ends, or the session printed by scripts/garmin-session.py. */
  async setLogin(input: string): Promise<void> {
    const session = input.startsWith("{") ? parseSession(input) : await redeemTicket(input);
    const response = await call("GET", "/userprofile-service/socialProfile", session);
    if (!response.ok) throw new GarminError(`Garmin rechazó la sesión (HTTP ${response.status}).`);
    this.storage.put("connect-session", session);
  }

  async request(method: string, path: string, body?: unknown): Promise<unknown> {
    let session = await this.#session();
    let response = await call(method, path, session, body);
    if (response.status === 401) {
      session = await this.#session(session);
      response = await call(method, path, session, body);
    }
    const text = await response.text().catch(() => {
      throw new UnknownOutcomeError("The connection to Garmin Connect failed.");
    });
    if (!response.ok) throw describe(response.status, text);
    if (!text) return null;
    try {
      return JSON.parse(text);
    } catch {
      throw new UnknownOutcomeError(`Garmin Connect returned a non-JSON response for ${path}.`);
    }
  }

  async #session(rejected?: Session): Promise<Session> {
    const stored = this.#stored;
    if (!stored) throw new GarminError(`Gym sessions need a Garmin Connect login. ${LOGIN_HINT}`);
    const fresh = jwtExpiry(stored.accessToken, HOUR_MS * 2) - Date.now() > HOUR_MS;
    if (fresh && stored.accessToken !== rejected?.accessToken) return stored;
    // The refresh token works once: requests in parallel must share the renewal.
    this.#renewal ??= renew(stored)
      .then((renewed) => {
        if (this.#stored?.refreshToken === stored.refreshToken) this.storage.put("connect-session", renewed);
        return renewed;
      })
      .finally(() => (this.#renewal = undefined));
    return this.#renewal;
  }
}

function parseSession(input: string): Session {
  let data: Record<string, unknown>;
  try {
    data = JSON.parse(input);
  } catch {
    throw new GarminError("La sesión pegada no es válida.");
  }
  const { access_token: accessToken, refresh_token: refreshToken, client_id: clientId } = data;
  if (typeof accessToken !== "string" || typeof refreshToken !== "string" || typeof clientId !== "string") {
    throw new GarminError("La sesión pegada no es válida.");
  }
  return { accessToken, refreshToken, clientId };
}

async function redeemTicket(input: string): Promise<Session> {
  const url = URL.parse(input);
  const ticket = url?.searchParams.get("ticket");
  if (!url || !ticket?.startsWith("ST-") || url.origin + url.pathname !== SERVICE_URL) {
    throw new GarminError(`Pega la dirección completa donde termina el login de Garmin: empieza por ${SERVICE_URL}?ticket=ST-`);
  }
  let status = 0;
  for (const clientId of CLIENT_IDS) {
    const response = await requestToken(clientId, {
      grant_type: TICKET_GRANT,
      service_ticket: ticket,
      service_url: SERVICE_URL,
    });
    if (response.ok) return readSession(response, clientId);
    status = response.status;
    if (status === 429) break;
  }
  if (status === 429) throw new GarminError("Garmin está limitando los intentos (HTTP 429). Espera un rato.");
  throw new GarminError(`Garmin no aceptó el ticket (HTTP ${status}). Caduca enseguida: repite el login y pégalo sin esperar.`);
}

async function renew(session: Session): Promise<Session> {
  const response = await requestToken(session.clientId, {
    grant_type: "refresh_token",
    refresh_token: session.refreshToken,
  });
  if (response.ok) return readSession(response, session.clientId, session.refreshToken);
  if (response.status === 400 || response.status === 401) {
    throw new GarminError(`The Garmin Connect session has expired. ${LOGIN_HINT}`);
  }
  throw new GarminError(`Could not renew the Garmin Connect session (HTTP ${response.status}). Try again later.`);
}

async function requestToken(clientId: string, form: Record<string, string>): Promise<Response> {
  try {
    return await send(TOKEN_URL, {
      method: "POST",
      headers: { ...APP_HEADERS, Authorization: `Basic ${btoa(`${clientId}:`)}` },
      body: new URLSearchParams({ client_id: clientId, ...form }),
    });
  } catch {
    throw new GarminError("No se pudo contactar con Garmin para abrir la sesión.");
  }
}

async function readSession(response: Response, clientId: string, previousRefreshToken?: string): Promise<Session> {
  const data = await response.json<Record<string, unknown>>().catch(() => null);
  const accessToken = data?.access_token;
  const refreshToken = data?.refresh_token ?? previousRefreshToken;
  if (typeof accessToken !== "string" || typeof refreshToken !== "string") {
    throw new GarminError("Garmin devolvió una respuesta inesperada al abrir la sesión.");
  }
  const claimed = jwtClaims(accessToken).client_id;
  return { accessToken, refreshToken, clientId: typeof claimed === "string" ? claimed : clientId };
}

async function call(method: string, path: string, session: Session, body?: unknown): Promise<Response> {
  const headers: Record<string, string> = { ...APP_HEADERS, Authorization: `Bearer ${session.accessToken}` };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  try {
    return await send(API_URL + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw new UnknownOutcomeError("The connection to Garmin Connect failed.");
  }
}

function describe(status: number, text: string): GarminError {
  if (status === 401) return new GarminError(`Garmin rejected the session. ${LOGIN_HINT}`);
  if (status === 403) return new GarminError("Garmin Connect refused the request (HTTP 403). It may be blocking this server.");
  if (status === 412) return new GarminError("Garmin needs the user's upload consent first: accept it in Garmin Connect (HTTP 412).");
  if (status === 429) return new GarminError("Garmin rate limit reached (HTTP 429). Wait before trying again.");
  const message = `Garmin Connect error: HTTP ${status}. ${text.slice(0, 300)}`.trim();
  return status >= 500 ? new UnknownOutcomeError(message) : new GarminError(message);
}
