import { expect, it } from "vitest";
import { KEY_ROUTE, callTool, configure, garmin, jwt } from "./helpers";

const API = "GET personal.connectapi.garmin.com";
const HRV = `${API}/hrv-service/hrv/2026-07-01`;

it("asks for the key when it is missing", async () => {
  const result = await callTool("get_hrv", { date: "2026-07-01" });
  expect(result.isError).toBe(true);
  expect(result.text).toContain("No Garmin Personal API key");
});

it("reuses the stored token and shapes the answer", async () => {
  await configure();
  garmin.on(HRV, () => ({ avg: 50, empty: null }));
  await callTool("get_hrv", { date: "2026-07-01" });
  const result = await callTool("get_hrv", { date: "2026-07-01" });
  expect(result.data).toEqual({ date: "2026-07-01", data: { avg: 50 } });
  expect(garmin.to(KEY_ROUTE)).toHaveLength(1);
  expect(garmin.to(KEY_ROUTE)[0]!.headers.get("Authorization")).toBe("ApiKey garmin-key");
});

it("renews a rejected token once, also for requests in parallel", async () => {
  const tokens = [jwt("first"), jwt("second")];
  garmin.on(KEY_ROUTE, () => new Response(tokens[garmin.to(KEY_ROUTE).length - 1]));
  await configure();
  garmin.on(HRV, ({ headers }) =>
    headers.get("Authorization") === `Bearer ${tokens[0]}` ? new Response("", { status: 401 }) : { ok: true },
  );
  const results = await Promise.all([1, 2, 3].map(() => callTool("get_hrv", { date: "2026-07-01" })));
  expect(results.map((r) => r.isError)).toEqual([false, false, false]);
  expect(garmin.to(KEY_ROUTE)).toHaveLength(2);
});

it("splits long ranges at Garmin's limit", async () => {
  await configure();
  garmin.on(`${API}/usersummary-service/stats/steps/daily/2026-06-01/2026-06-28`, () => [1]);
  garmin.on(`${API}/usersummary-service/stats/steps/daily/2026-06-29/2026-06-30`, () => [2]);
  const { data } = await callTool("get_steps", { start_date: "2026-06-01", end_date: "2026-06-30" });
  expect(data.data).toEqual([1, 2]);
});

it("passes the activity filters", async () => {
  await configure();
  garmin.on(`${API}/activitylist-service/activities/search/activities`, () => []);
  await callTool("list_activities", { start_date: "2026-06-01", activity_type: "running", limit: 5 });
  expect(garmin.calls.at(-1)!.url.search).toBe("?start=0&limit=5&startDate=2026-06-01&activityType=running");
});

it("blocks paths outside the data API", async () => {
  await configure();
  const before = garmin.calls.length;
  for (const path of [
    "/personalapitoken-service/x",
    "/./personalapitoken-service/x",
    "/a/../download-service/x",
    "//evil.com/x",
    "@evil.com",
    "/a?b=1",
    "/%70ersonalapitoken-service/x",
  ]) {
    expect((await callTool("garmin_api_get", { path })).text, path).toBe("Invalid or disallowed path.");
  }
  expect(garmin.calls).toHaveLength(before);
});

it("hides unexpected errors and explains Garmin's", async () => {
  await configure();
  garmin.on(HRV, () => new Response("nope", { status: 429 }));
  expect((await callTool("get_hrv", { date: "2026-07-01" })).text).toContain("rate limit");
  garmin.on(HRV, () => new Response("<html>"));
  expect((await callTool("get_hrv", { date: "2026-07-01" })).text).toContain("non-JSON");
});
