import { DurableObject } from "cloudflare:workers";
import { type McpHttpHandler, McpServer, createMcpHandler } from "@modelcontextprotocol/server";
import { ConnectApi } from "./connect-api";
import { registerDataTools } from "./data-tools";
import { GarminError } from "./errors";
import { registerGymTools } from "./gym-tools";
import { PersonalApi } from "./personal-api";
import { toolDefiner } from "./tool";

const INSTRUCTIONS = `\
Access to the user's own Garmin Connect data. Gym sessions can also be logged: search_exercises, then
log_gym_session, or set_gym_sets if the watch already recorded the activity. Never invent reps, weights, dates or times.
Dates are YYYY-MM-DD in the user's local calendar; 'today', 'yesterday' and '-N' (N days ago) also work.
Start with get_daily_summary for general questions about a day or week, get_sleep / get_hrv / get_body_battery for
recovery, and list_activities, then get_activity, for workouts.
Long series are downsampled unless raw=true.`;

const MIN_PASSWORD_LENGTH = 12;
const LOCK_MS = 15 * 60_000;
const MAX_FAILURES_PER_IP = 5;
const MAX_FAILURES = 20;

export interface SetupForm {
  password: string;
  ip: string;
  garminKey: string;
  gymLogin: string;
}

export interface SetupResult {
  ready: boolean;
  gymReady: boolean;
  errors: string[];
}

interface Failures {
  since: number;
  byIp: Record<string, number>;
}

/**
 * Everything that belongs to one person: their Garmin credentials and the MCP server that uses them.
 *
 * It is a Durable Object because Garmin's refresh token needs a single writer, and because the free plan gives it
 * more CPU per request than a Worker.
 */
export class GarminUser extends DurableObject<Env> {
  readonly #personalApi = new PersonalApi(this.ctx.storage.kv);
  readonly #connectApi = new ConnectApi(this.ctx.storage.kv);
  readonly #mcp: McpHttpHandler = createMcpHandler(() => {
    const server = new McpServer({ name: "garmin", title: "Garmin Connect", version: "1.0.0" }, { instructions: INSTRUCTIONS });
    const tool = toolDefiner(server);
    registerDataTools(tool, this.#personalApi, this.env.TIMEZONE);
    registerGymTools(tool, this.#connectApi, this.env.TIMEZONE);
    return server;
  });

  override fetch(request: Request): Promise<Response> {
    return this.#mcp.fetch(request);
  }

  /** Checks the owner's password and stores the credentials that Garmin accepts. */
  async setup(form: SetupForm): Promise<SetupResult> {
    const denied = await this.#checkPassword(form.password, form.ip);
    if (denied) return { ready: false, gymReady: false, errors: [denied] };

    const errors: string[] = [];
    const save = async (label: string, value: string, store: (value: string) => Promise<void>) => {
      if (!value) return;
      try {
        await store(value);
      } catch (error) {
        if (!(error instanceof GarminError)) throw error;
        errors.push(`${label}: ${error.message}`);
      }
    };
    await Promise.all([
      save("Key de Garmin", form.garminKey, (key) => this.#personalApi.setKey(key)),
      save("Gimnasio", form.gymLogin, (login) => this.#connectApi.setLogin(login)),
    ]);
    if (!this.#personalApi.configured && !form.garminKey) errors.push("Falta la key de Garmin.");
    return { ready: errors.length === 0, gymReady: this.#connectApi.configured, errors };
  }

  async #checkPassword(password: string, ip: string): Promise<string | undefined> {
    if ((this.env.OWNER_PASSWORD ?? "").length < MIN_PASSWORD_LENGTH) {
      return `El secreto OWNER_PASSWORD debe tener al menos ${MIN_PASSWORD_LENGTH} caracteres.`;
    }
    const kv = this.ctx.storage.kv;
    let failures = kv.get<Failures>("failures");
    if (!failures || Date.now() - failures.since > LOCK_MS) failures = { since: Date.now(), byIp: {} };
    const total = Object.values(failures.byIp).reduce((sum, count) => sum + count, 0);
    if ((failures.byIp[ip] ?? 0) >= MAX_FAILURES_PER_IP || total >= MAX_FAILURES) {
      return "Demasiados intentos. Espera 15 minutos.";
    }
    // Counted before the comparison, so that requests in parallel cannot exceed the limit.
    failures.byIp[ip] = (failures.byIp[ip] ?? 0) + 1;
    kv.put("failures", failures);
    if (!(await sameText(password, this.env.OWNER_PASSWORD))) return "Contraseña incorrecta.";
    kv.delete("failures");
    return undefined;
  }
}

async function sameText(a: string, b: string): Promise<boolean> {
  const encoder = new TextEncoder();
  const [hashA, hashB] = await Promise.all([a, b].map((text) => crypto.subtle.digest("SHA-256", encoder.encode(text))));
  return crypto.subtle.timingSafeEqual(hashA!, hashB!);
}
