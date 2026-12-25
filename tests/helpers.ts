import { SELF, env, reset } from "cloudflare:test";
import { afterEach, beforeEach, vi } from "vitest";

export const ORIGIN = "https://garmin.example.workers.dev";
export const PASSWORD = "correct horse battery";
export const CALLBACK = "https://claude.ai/api/mcp/auth_callback";

export function jwt(name: string, expiresInHours = 24): string {
  const encode = (value: object) => btoa(JSON.stringify(value)).replaceAll("=", "");
  return `${encode({})}.${encode({ name, exp: Date.now() / 1000 + expiresInHours * 3600 })}.x`;
}

export interface Call {
  method: string;
  url: URL;
  headers: Headers;
  body: string;
}

/** Garmin's answers by `METHOD host/path`; a request without an answer fails the test. */
export const garmin = {
  calls: [] as Call[],
  routes: new Map<string, (call: Call) => Response | Promise<Response>>(),
  on(route: string, answer: (call: Call) => unknown) {
    this.routes.set(route, async (call) => {
      const result = await answer(call);
      return result instanceof Response ? result : Response.json(result);
    });
  },
  to(route: string) {
    return this.calls.filter((call) => routeOf(call) === route);
  },
};
const routeOf = ({ method, url }: Call) => `${method} ${url.host}${url.pathname}`;

export const KEY_ROUTE = "POST personal.connectapi.garmin.com/personalapitoken-service/personal-api/personal-api-key/token";
export const TOKEN_ROUTE = "POST diauth.garmin.com/di-oauth2-service/oauth/token";
export const PROFILE_ROUTE = "GET connectapi.garmin.com/userprofile-service/socialProfile";

beforeEach(() => {
  garmin.calls = [];
  garmin.routes.clear();
  garmin.on(KEY_ROUTE, () => new Response(jwt("personal")));
  garmin.on(PROFILE_ROUTE, () => ({}));
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const request = new Request(input as RequestInfo, init as RequestInit);
    const call = { method: request.method, url: new URL(request.url), headers: request.headers, body: await request.text() };
    garmin.calls.push(call);
    const answer = garmin.routes.get(routeOf(call));
    if (!answer) throw new Error(`Unexpected request: ${routeOf(call)}`);
    return answer(call);
  });
});

afterEach(async () => {
  vi.restoreAllMocks();
  await reset();
});

export const user = () => env.GARMIN_USER.getByName("owner") as any;

export const session = (name = "gym", expiresInHours = 24) =>
  JSON.stringify({ access_token: jwt(name, expiresInHours), refresh_token: `${name}-refresh`, client_id: "client" });

export async function configure(form: { password?: string; ip?: string; garminKey?: string; gymLogin?: string } = {}) {
  return user().setup({ password: PASSWORD, ip: "1.1.1.1", garminKey: "garmin-key", gymLogin: "", ...form });
}

async function rpc(method: string, params: object, send: (request: Request) => Promise<Response>, token?: string) {
  const response = await send(
    new Request(`${ORIGIN}/mcp`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
        ...(token && { Authorization: `Bearer ${token}` }),
      },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
    }),
  );
  const text = await response.text();
  if (!response.ok) throw new Error(`HTTP ${response.status}: ${text}`);
  const json = text.startsWith("{") ? text : text.split("\n").find((line) => line.startsWith("data: {"))!.slice(6);
  return JSON.parse(json);
}

/** Calls MCP through the public address, with an OAuth token. */
export const remoteRpc = (token: string, method: string, params: object = {}) =>
  rpc(method, params, (request) => SELF.fetch(request), token);

export async function callTool(name: string, args: object = {}): Promise<{ isError: boolean; text: string; data: any }> {
  const { result, error } = await rpc("tools/call", { name, arguments: args }, (request) => user().fetch(request));
  if (error) throw new Error(error.message);
  const text: string = result.content[0].text;
  return { isError: result.isError === true, text, data: result.isError ? undefined : JSON.parse(text) };
}
