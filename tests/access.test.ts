import { SELF } from "cloudflare:test";
import { describe, expect, it } from "vitest";
import { CALLBACK, KEY_ROUTE, ORIGIN, PASSWORD, configure, garmin, remoteRpc } from "./helpers";

const VERIFIER = "v".repeat(64);

async function challenge(): Promise<string> {
  const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(VERIFIER));
  return btoa(String.fromCharCode(...new Uint8Array(hash))).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}

async function openPage(redirectUri = CALLBACK, clientName = "Claude") {
  const registered = await SELF.fetch(`${ORIGIN}/oauth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ client_name: clientName, redirect_uris: [redirectUri], token_endpoint_auth_method: "none" }),
  });
  const { client_id: clientId } = await registered.json<{ client_id: string }>();
  const url = `${ORIGIN}/authorize?${new URLSearchParams({
    response_type: "code",
    client_id: clientId,
    redirect_uri: redirectUri,
    state: "abc",
    code_challenge: await challenge(),
    code_challenge_method: "S256",
    resource: `${ORIGIN}/mcp`,
  })}`;
  const response = await SELF.fetch(url);
  const html = await response.text();
  return {
    url,
    clientId,
    response,
    html,
    cookie: response.headers.get("Set-Cookie")?.split(";")[0] ?? "",
    handle: html.match(/name="handle" value="([^"]+)"/)?.[1] ?? "",
  };
}

function submit(url: string, fields: Record<string, string>, headers: Record<string, string> = {}) {
  return SELF.fetch(url, {
    method: "POST",
    redirect: "manual",
    headers: { Origin: ORIGIN, ...headers },
    body: new URLSearchParams(fields),
  });
}

async function connect() {
  const { url, clientId, cookie, handle } = await openPage();
  const fields = { handle, decision: "approve", password: PASSWORD, garmin_key: "garmin-key" };
  const response = await submit(url, fields, { Cookie: cookie });
  expect(response.status).toBe(303);
  const location = new URL(response.headers.get("Location")!);
  expect(location.origin + location.pathname).toBe(CALLBACK);
  expect(location.searchParams.get("state")).toBe("abc");
  const tokens = await SELF.fetch(`${ORIGIN}/oauth/token`, {
    method: "POST",
    body: new URLSearchParams({
      grant_type: "authorization_code",
      code: location.searchParams.get("code")!,
      client_id: clientId,
      redirect_uri: CALLBACK,
      code_verifier: VERIFIER,
    }),
  });
  return (await tokens.json<{ access_token: string }>()).access_token;
}

describe("connecting an app", () => {
  it("announces the login of its own address", async () => {
    const response = await SELF.fetch(`${ORIGIN}/mcp`, { method: "POST" });
    expect(response.status).toBe(401);
    expect(response.headers.get("WWW-Authenticate")).toContain(`${ORIGIN}/.well-known/oauth-protected-resource/mcp`);
    const metadata = await SELF.fetch(`${ORIGIN}/.well-known/oauth-authorization-server`);
    expect(await metadata.json()).toMatchObject({ issuer: ORIGIN, client_id_metadata_document_supported: true });
  });

  it("goes from the form to the tools", async () => {
    const token = await connect();
    const { result } = await remoteRpc(token, "tools/list");
    expect(result.tools).toHaveLength(22);
    const writes = result.tools.filter((tool: any) => !tool.annotations.readOnlyHint).map((tool: any) => tool.name);
    expect(writes).toEqual(["log_gym_session", "set_gym_sets"]);
    garmin.on("GET personal.connectapi.garmin.com/hrv-service/hrv/2026-07-01", () => ({ avg: 50 }));
    const call = await remoteRpc(token, "tools/call", { name: "get_hrv", arguments: { date: "2026-07-01" } });
    expect(call.result.content[0].text).toContain('"avg":50');
  });

  it("keeps the form usable after a mistake, without repeating the secrets", async () => {
    const { url, cookie, handle } = await openPage();
    const wrong = await submit(url, { handle, decision: "approve", password: "wrong", garmin_key: "s3cret-key" }, { Cookie: cookie });
    const html = await wrong.text();
    expect(html).toContain("Contraseña incorrecta");
    expect(html).not.toContain("s3cret-key");
    expect(garmin.to(KEY_ROUTE)).toHaveLength(0);
    const fields = { handle, decision: "approve", password: PASSWORD, garmin_key: "garmin-key" };
    expect((await submit(url, fields, { Cookie: cookie })).status).toBe(303);
  });

  it("needs the browser that opened the form", async () => {
    const { url, handle } = await openPage();
    const response = await submit(url, { handle, decision: "approve", password: PASSWORD, garmin_key: "garmin-key" });
    expect(response.status).toBe(400);
    expect(response.headers.get("Location")).toBeNull();
  });

  it("returns to the app when the user cancels", async () => {
    const { url, cookie, handle } = await openPage();
    const response = await submit(url, { handle, decision: "deny" }, { Cookie: cookie });
    expect(response.headers.get("Location")).toContain("error=access_denied");
  });

  it("only shows the form to allowed apps", async () => {
    const { response, handle } = await openPage("https://evil.example/callback");
    expect([response.status, handle]).toEqual([403, ""]);
  });

  it("escapes the client's name and cannot be framed", async () => {
    const { response, html } = await openPage(CALLBACK, "<script>x</script>");
    expect(html).not.toContain("<script>");
    expect(response.headers.get("Content-Security-Policy")).toContain("frame-ancestors 'none'");
  });

  it("disconnects every app on request", async () => {
    const token = await connect();
    const response = await submit(`${ORIGIN}/`, { password: PASSWORD, disconnect: "on" });
    expect(await response.text()).toContain("desconectado");
    await expect(remoteRpc(token, "tools/list")).rejects.toThrow("401");
  });
});

describe("setup", () => {
  it("does not reveal the state without the password", async () => {
    const before = await (await SELF.fetch(ORIGIN)).text();
    await configure();
    expect(await (await SELF.fetch(ORIGIN)).text()).toBe(before);
  });

  it("requires a key the first time and keeps it later", async () => {
    expect((await configure({ garminKey: "" })).errors).toEqual(["Falta la key de Garmin."]);
    await configure();
    expect(await configure({ garminKey: "" })).toEqual({ ready: true, gymReady: false, errors: [] });
  });

  it("keeps the previous key when Garmin rejects the new one", async () => {
    await configure();
    garmin.on(KEY_ROUTE, () => new Response("", { status: 401 }));
    expect((await configure({ garminKey: "other-key" })).errors[0]).toContain("rechazó");
    expect((await configure({ garminKey: "" })).ready).toBe(true);
  });

  it("locks an address after five wrong passwords, even in parallel", async () => {
    const attempts = await Promise.all(Array.from({ length: 8 }, () => configure({ password: "wrong" })));
    expect(attempts.filter((r) => r.errors[0] === "Contraseña incorrecta.")).toHaveLength(5);
    expect((await configure()).errors[0]).toContain("Demasiados intentos");
    expect((await configure({ ip: "2.2.2.2" })).ready).toBe(true);
  });

  it("rejects forms from other sites", async () => {
    expect((await submit(`${ORIGIN}/`, { password: PASSWORD }, { Origin: "https://evil.example" })).status).toBe(403);
  });
});
