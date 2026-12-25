import { runInDurableObject } from "cloudflare:test";
import { expect, it } from "vitest";
import { PROFILE_ROUTE, TOKEN_ROUTE, callTool, configure, garmin, jwt, session, user } from "./helpers";

const API = "connectapi.garmin.com/activity-service/activity";
const CREATE = `POST ${API}`;
const READ = `GET ${API}/7/exerciseSets`;
const WRITE = `PUT ${API}/7/exerciseSets`;
const GYM = {
  date: "2026-07-01",
  start_time: "18:30",
  duration_minutes: 60,
  exercises: [{ exercise: "barbell bench press", sets: [{ reps: 8, weight_kg: 62.5, rest_seconds: 90 }] }],
};
const TICKET = "https://mobile.integration.garmin.com/gcm/android?ticket=ST-1-abc";

/** Garmin stores the sets it receives and returns them. */
function storeSets(initial: unknown[] = []) {
  let stored = { exerciseSets: initial };
  garmin.on(READ, () => stored);
  garmin.on(WRITE, ({ body }) => {
    stored = JSON.parse(body);
    return new Response(null, { status: 204 });
  });
}

it("creates the activity and returns what Garmin saved", async () => {
  await configure({ gymLogin: session() });
  garmin.on(CREATE, () => ({ activityId: 7 }));
  storeSets();
  const { data } = await callTool("log_gym_session", GYM);
  expect(data).toEqual({
    activityId: 7,
    url: "https://connect.garmin.com/app/activity/7",
    savedSets: [{ exercise: "Barbell Bench Press", reps: 8, weight_kg: 62.5 }],
  });
  expect(JSON.parse(garmin.to(CREATE)[0]!.body)).toMatchObject({
    activityTypeDTO: { typeKey: "strength_training" },
    timeZoneUnitDTO: { unitKey: "Europe/Madrid" },
    summaryDTO: { startTimeLocal: "2026-07-01T18:30:00.000", duration: 3600 },
  });
  expect(JSON.parse(garmin.to(WRITE)[0]!.body)).toEqual({
    activityId: 7,
    exerciseSets: [
      {
        setType: "ACTIVE",
        exercises: [{ category: "BENCH_PRESS", name: "BARBELL_BENCH_PRESS", probability: 100 }],
        repetitionCount: 8,
        weight: 62500,
        duration: null,
      },
      { setType: "REST", exercises: [], repetitionCount: null, weight: -1, duration: 90 },
    ],
  });
});

it("validates everything before writing", async () => {
  await configure({ gymLogin: session() });
  const unknown = await callTool("log_gym_session", { ...GYM, exercises: [{ exercise: "bench pres", sets: [{ reps: 1 }] }] });
  expect(unknown.text).toContain("Similar:");
  const empty = await callTool("log_gym_session", { ...GYM, exercises: [{ exercise: "Plank", sets: [{ weight_kg: 5 }] }] });
  expect(empty.text).toContain("needs reps or duration_seconds");
  const badTime = await callTool("log_gym_session", { ...GYM, start_time: "25:00" });
  expect(badTime.isError).toBe(true);
  expect(garmin.to(CREATE)).toHaveLength(0);
});

it("does not invite to duplicate an activity", async () => {
  await configure({ gymLogin: session() });
  garmin.on(CREATE, () => new Response("", { status: 502 }));
  expect((await callTool("log_gym_session", GYM)).text).toContain("Check list_activities before retrying");
  garmin.on(CREATE, () => ({ activityId: 7 }));
  garmin.on(WRITE, () => new Response("", { status: 500 }));
  expect((await callTool("log_gym_session", GYM)).text).toContain("set_gym_sets with activity_id=7");
});

it("does not overwrite sets without permission", async () => {
  await configure({ gymLogin: session() });
  storeSets([{ setType: "ACTIVE", exercises: [{ category: "SQUAT", name: null }], repetitionCount: 5, weight: 80000, duration: 30 }]);
  const args = { activity_id: 7, exercises: GYM.exercises };
  const refused = await callTool("set_gym_sets", args);
  expect(refused.text).toContain("already has 1 sets");
  expect(garmin.to(WRITE)).toHaveLength(0);
  const replaced = await callTool("set_gym_sets", { ...args, replace_existing: true });
  expect(replaced.data.savedSets).toHaveLength(1);
});

it("renews the session once for requests in parallel and stores the new refresh token", async () => {
  await configure({ gymLogin: session("old", 0.5) });
  storeSets();
  garmin.on(TOKEN_ROUTE, () => ({ access_token: jwt("new"), refresh_token: "new-refresh" }));
  const results = await Promise.all([1, 2, 3].map(() => callTool("get_gym_sets", { activity_id: 7 })));
  expect(results.every((r) => !r.isError)).toBe(true);
  expect(garmin.to(TOKEN_ROUTE)).toHaveLength(1);
  expect(new URLSearchParams(garmin.to(TOKEN_ROUTE)[0]!.body).get("refresh_token")).toBe("old-refresh");
  await runInDurableObject(user(), (_, state) => {
    expect(state.storage.kv.get("connect-session")).toMatchObject({ refreshToken: "new-refresh", clientId: "client" });
  });
});

it("explains an expired session", async () => {
  await configure({ gymLogin: session("old", 0.5) });
  garmin.on(TOKEN_ROUTE, () => new Response("", { status: 400 }));
  expect((await callTool("get_gym_sets", { activity_id: 7 })).text).toContain("has expired");
});

it("exchanges the ticket of the browser login", async () => {
  garmin.on(TOKEN_ROUTE, ({ body }) =>
    body.includes("2025Q2") ? new Response("", { status: 400 }) : { access_token: jwt("gym"), refresh_token: "r" },
  );
  expect(await configure({ gymLogin: TICKET })).toEqual({ ready: true, gymReady: true, errors: [] });
  const form = new URLSearchParams(garmin.to(TOKEN_ROUTE)[1]!.body);
  expect(form.get("service_ticket")).toBe("ST-1-abc");
  expect(form.get("service_url")).toBe("https://mobile.integration.garmin.com/gcm/android");
});

it("rejects other addresses and sessions Garmin does not accept", async () => {
  for (const gymLogin of ["hola", "https://evil.com/?ticket=ST-1", TICKET.split("?")[0]!, "{}", "{"]) {
    const result = await configure({ gymLogin });
    expect([result.gymReady, result.errors.length], gymLogin).toEqual([false, 1]);
  }
  expect(garmin.to(TOKEN_ROUTE)).toHaveLength(0);
  garmin.on(PROFILE_ROUTE, () => new Response("", { status: 403 }));
  expect((await configure({ gymLogin: session() })).gymReady).toBe(false);
});
