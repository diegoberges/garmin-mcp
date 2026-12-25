import { GarminError } from "./errors";
import { jwtExpiry, send } from "./http";

const BASE_URL = "https://personal.connectapi.garmin.com";
const TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token";
const HOUR_MS = 3_600_000;

interface StoredKey {
  key: string;
  token: string;
  expiresAt: number;
}

/** Client of Garmin's official Personal API, which is read-only. */
export class PersonalApi {
  #renewal?: Promise<string>;

  constructor(private readonly storage: SyncKvStorage) {}

  get configured(): boolean {
    return this.#stored !== undefined;
  }

  get #stored(): StoredKey | undefined {
    return this.storage.get<StoredKey>("personal-api");
  }

  /** Checks a key by exchanging it for a token, then stores both. */
  async setKey(key: string): Promise<void> {
    if (!/^[\x21-\x7e]{8,4096}$/.test(key)) throw new GarminError("Eso no parece una Personal API key.");
    this.storage.put("personal-api", await exchange(key));
  }

  async get(path: string, params: Record<string, string | number> = {}): Promise<unknown> {
    const query = new URLSearchParams(Object.entries(params).map(([name, value]) => [name, String(value)]));
    const url = `${BASE_URL}${path}${query.size ? `?${query}` : ""}`;
    let token = await this.#token();
    let response = await this.#send(url, token, path);
    if (response.status === 401) {
      token = await this.#token(token);
      response = await this.#send(url, token, path);
    }
    const body = await response.text().catch(() => {
      throw new GarminError(`The connection to Garmin failed while reading ${path}.`);
    });
    if (!response.ok) throw new GarminError(describe(response.status, body, path));
    if (!body) return null;
    try {
      return JSON.parse(body);
    } catch {
      throw new GarminError(`Garmin returned a non-JSON response for ${path}.`);
    }
  }

  async #send(url: string, token: string, path: string): Promise<Response> {
    try {
      return await send(url, { headers: { Authorization: `Bearer ${token}`, Accept: "application/json" } });
    } catch {
      throw new GarminError(`Could not reach Garmin (${path}).`);
    }
  }

  async #token(rejected?: string): Promise<string> {
    const stored = this.#stored;
    if (!stored) {
      throw new GarminError("No Garmin Personal API key is configured. The user must add it on this server's home page.");
    }
    if (stored.token !== rejected && stored.expiresAt - Date.now() > HOUR_MS) return stored.token;
    // Requests in parallel share one renewal.
    this.#renewal ??= exchange(stored.key)
      .then((renewed) => {
        if (this.#stored?.key === stored.key) this.storage.put("personal-api", renewed);
        return renewed.token;
      })
      .finally(() => (this.#renewal = undefined));
    return this.#renewal;
  }
}

async function exchange(key: string): Promise<StoredKey> {
  let response: Response;
  let token: string;
  try {
    response = await send(BASE_URL + TOKEN_PATH, {
      method: "POST",
      headers: { Authorization: `ApiKey ${key}`, Accept: "*/*" },
    });
    token = (await response.text()).trim();
  } catch {
    throw new GarminError("No se pudo contactar con Garmin para validar la key.");
  }
  if ([400, 401, 403].includes(response.status)) {
    throw new GarminError(
      `Garmin rechazó la Personal API key (HTTP ${response.status}). Puede haber caducado o estar borrada: ` +
        "crea otra y ponla en la página de inicio de este servidor.",
    );
  }
  if (response.status === 429) throw new GarminError("Garmin está limitando las peticiones. Espera y prueba de nuevo.");
  if (!response.ok) throw new GarminError(`Garmin no devolvió un token (HTTP ${response.status}).`);
  if (token.split(".").length !== 3) throw new GarminError("Garmin devolvió una respuesta inesperada al validar la key.");
  return { key, token, expiresAt: jwtExpiry(token, 23 * HOUR_MS) };
}

function describe(status: number, body: string, path: string): string {
  const detail = body.trim().slice(0, 300);
  switch (status) {
    case 400:
      return `Garmin rejected the request to ${path} (HTTP 400). A parameter may be invalid. ${detail}`.trim();
    case 401:
      return "Garmin rejected the access token even after renewing it. The Personal API key may have been revoked.";
    case 403:
      return `Garmin denied access to ${path} (HTTP 403). This data may not be available in the Personal API.`;
    case 404:
      return `Not found: ${path} (HTTP 404). Check the id or date.`;
    case 429:
      return "Garmin rate limit reached (HTTP 429). Wait before trying again.";
    default:
      return `Garmin error on ${path}: HTTP ${status}. ${detail}`.trim();
  }
}
