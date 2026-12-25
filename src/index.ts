import { AuthorizationError, CimdFetchError, type OAuthHelpers, OAuthProvider } from "@cloudflare/workers-oauth-provider";
import type { GarminUser, SetupResult } from "./garmin-user";
import { page, savedPage, setupPage } from "./page";

export { GarminUser } from "./garmin-user";

type AppEnv = Env & { OAUTH_PROVIDER: OAuthHelpers };

/** The server has one owner. Another person would be another id, with their own Durable Object. */
const OWNER = "owner";
const MAX_FORM_BYTES = 64 * 1024;
const DAY_SECONDS = 86_400;

const userObject = (env: Env, userId: string) =>
  (env.GARMIN_USER as unknown as DurableObjectNamespace<GarminUser>).getByName(userId);

function setup(request: Request, env: Env, form: FormData): Promise<SetupResult> {
  const field = (name: string) => String(form.get(name) ?? "").trim();
  return userObject(env, OWNER).setup({
    password: String(form.get("password") ?? ""),
    ip: request.headers.get("CF-Connecting-IP") ?? "unknown",
    garminKey: field("garmin_key"),
    gymLogin: field("gym_login"),
  });
}

async function authorize(request: Request, env: AppEnv): Promise<Response> {
  const oauth = env.OAUTH_PROVIDER;
  // The form is posted to the same address, so its query still describes the client.
  const authRequest = await oauth.parseAuthRequest(new Request(request.url, { headers: request.headers }));
  const client = await oauth.describeConsent(authRequest);
  if (!env.ALLOWED_REDIRECT_HOSTS.split(",").some((host) => host.trim() === client.redirectHost)) {
    return page("App no permitida", `<p>Este servidor solo se conecta a las apps de <code>ALLOWED_REDIRECT_HOSTS</code>.</p>`, 403);
  }
  if (request.method === "GET") {
    const { handle, headers } = await oauth.beginConsent(authRequest);
    return setupPage({ client, handle, headers });
  }

  const form = await request.formData();
  const handle = String(form.get("handle") ?? "");
  if (form.get("decision") !== "approve") {
    const denied = await oauth.denyConsent(request, handle);
    return new Response(null, { status: 303, headers: denied.headers });
  }
  const result = await setup(request, env, form);
  if (!result.ready) return setupPage({ client, handle, errors: result.errors });

  const approved = await oauth.approveConsent(request, handle);
  const { redirectTo } = await oauth.completeAuthorization({
    request: approved.request,
    userId: OWNER,
    metadata: {},
    scope: approved.request.scope,
    props: { userId: OWNER },
  });
  approved.headers.set("Location", redirectTo);
  return new Response(null, { status: 303, headers: approved.headers });
}

async function home(request: Request, env: AppEnv): Promise<Response> {
  if (request.method === "GET") return setupPage({});
  const form = await request.formData();
  const result = await setup(request, env, form);
  if (!result.ready) return setupPage({ errors: result.errors });
  const disconnect = form.has("disconnect");
  if (disconnect) await disconnectApps(env.OAUTH_PROVIDER);
  return savedPage(result.gymReady, disconnect);
}

async function disconnectApps(oauth: OAuthHelpers): Promise<void> {
  let cursor: string | undefined;
  do {
    const grants = await oauth.listUserGrants(OWNER, { cursor });
    await Promise.all(grants.items.map((grant) => oauth.revokeGrant(grant.id, OWNER)));
    cursor = grants.cursor;
  } while (cursor);
}

const pages = {
  async fetch(request: Request, env: AppEnv): Promise<Response> {
    const { pathname, origin } = new URL(request.url);
    const handler = { "/": home, "/authorize": authorize }[pathname];
    if (!handler) return new Response("Not found", { status: 404 });
    if (request.method !== "GET" && request.method !== "POST") return new Response("Method not allowed", { status: 405 });
    if (request.method === "POST") {
      if (request.headers.get("Origin") !== origin) return new Response("Forbidden", { status: 403 });
      if (Number(request.headers.get("Content-Length") ?? Infinity) > MAX_FORM_BYTES) {
        return new Response("Payload too large", { status: 413 });
      }
    }
    try {
      return await handler(request, env);
    } catch (error) {
      if (error instanceof AuthorizationError && error.redirectTo) return Response.redirect(error.redirectTo, 302);
      if (error instanceof AuthorizationError || error instanceof CimdFetchError) {
        console.warn(error.message);
        return page("No se pudo conectar", "<p>La petición no es válida o ha caducado. Vuelve a iniciar la conexión desde la app.</p>", 400);
      }
      throw error;
    }
  },
};

const mcp = {
  fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    return userObject(env, (ctx.props as { userId: string }).userId).fetch(request);
  },
};

const providers = new Map<string, OAuthProvider<AppEnv>>();

/** The OAuth metadata names the server's own address, which is only known when a request arrives. */
function provider(origin: string): OAuthProvider<AppEnv> {
  let found = providers.get(origin);
  if (!found) {
    found = new OAuthProvider<AppEnv>({
      apiRoute: "/mcp",
      apiHandler: mcp,
      defaultHandler: pages,
      authorizeEndpoint: "/authorize",
      tokenEndpoint: "/oauth/token",
      clientRegistrationEndpoint: "/oauth/register",
      clientIdMetadataDocumentEnabled: true,
      refreshTokenTTL: 90 * DAY_SECONDS,
      refreshTokenIdleTTL: 90 * DAY_SECONDS,
      resourceMetadata: {
        resource: `${origin}/mcp`,
        authorization_servers: [origin],
        bearer_methods_supported: ["header"],
        resource_name: "Garmin MCP",
      },
    });
    providers.set(origin, found);
  }
  return found;
}

export default {
  fetch(request, env, ctx) {
    return provider(new URL(request.url).origin).fetch(request, env as AppEnv, ctx);
  },
} satisfies ExportedHandler<Env>;
