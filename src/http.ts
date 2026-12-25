const TIMEOUT_MS = 30_000;

/** Never follows redirects, so credentials cannot leave for another host. */
export function send(url: string, init: RequestInit): Promise<Response> {
  return fetch(url, { ...init, redirect: "manual", signal: AbortSignal.timeout(TIMEOUT_MS) });
}

/** Reads a JWT's claims without verifying it: Garmin does that, we only schedule its renewal. */
export function jwtClaims(token: string): Record<string, unknown> {
  try {
    const payload = token.split(".")[1]!.replaceAll("-", "+").replaceAll("_", "/");
    const claims: unknown = JSON.parse(atob(payload));
    return claims !== null && typeof claims === "object" ? (claims as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

/** Expiry in milliseconds since the epoch. */
export function jwtExpiry(token: string, fallbackMs: number): number {
  const { exp } = jwtClaims(token);
  return typeof exp === "number" ? exp * 1000 : Date.now() + fallbackMs;
}
