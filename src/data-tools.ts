import * as z from "zod";
import { type Range, parseDay, parseRange, splitRange } from "./dates";
import { GarminError } from "./errors";
import type { PersonalApi } from "./personal-api";
import { compact, mergeRanges } from "./shaping";
import type { DefineTool } from "./tool";

const DAY_FORMAT = "YYYY-MM-DD, 'today', 'yesterday' or '-N' for N days ago";
const oneDay = z.string().optional().describe(`Day (${DAY_FORMAT}). Default: today.`);
const startDate = z.string().optional().describe(`First day (${DAY_FORMAT}). Default: 6 days before end_date.`);
const startDate30 = z.string().optional().describe(`First day (${DAY_FORMAT}). Default: 29 days before end_date.`);
const endDate = z.string().optional().describe(`Last day, inclusive (${DAY_FORMAT}). Default: today.`);
const raw = z.boolean().default(false).describe("Return Garmin's full response, without downsampling long series.");
const activityId = z.int().positive();

type Params = Record<string, string | number>;
type Request = [path: string, params?: Params];

const byQuery = (path: string) => ([a, b]: Range): Request => [path, { startDate: a, endDate: b }];
const byPath = (path: string, params?: Params) => ([a, b]: Range): Request => [`${path}/${a}/${b}`, params];

export function registerDataTools(tool: DefineTool, api: PersonalApi, timeZone: string): void {
  const shape = (data: unknown, full: boolean) => (full ? data : compact(data));

  async function day(value: string | undefined, full: boolean, request: (day: string) => Request) {
    const date = parseDay(value, timeZone);
    return { date, data: shape(await api.get(...request(date)), full) };
  }

  /** `maxDays` is the longest range Garmin accepts in one request. */
  async function range(
    args: { start_date?: string; end_date?: string; raw: boolean },
    maxDays: number,
    request: (range: Range) => Request,
    defaultDays = 7,
  ) {
    const dates = parseRange(args.start_date, args.end_date, defaultDays, timeZone);
    const ranges = splitRange(dates, maxDays);
    const answers = await Promise.all(ranges.map((part) => api.get(...request(part))));
    return { startDate: dates[0], endDate: dates[1], data: shape(mergeRanges(ranges, answers), args.raw) };
  }

  const rangeShape = { start_date: startDate, end_date: endDate, raw };
  const dayShape = { date: oneDay, raw };
  const dayOrRangeShape = { date: oneDay, ...rangeShape };

  tool("get_profile", "User profile settings (units, birthdate, gender, weight, height...) and heart rate zones.", {}, async () => {
    const [profile, heartRateZones] = await Promise.all([
      api.get("/userprofile-service/userprofile/settings"),
      api.get("/biometric-service/heartRateZones/v2"),
    ]);
    return { profile: compact(profile), heartRateZones: compact(heartRateZones) };
  });

  tool(
    "get_daily_summary",
    "Summary of each day: steps, calories, distance, intensity minutes, floors, resting/min/max heart rate, stress, " +
      "Body Battery... Best starting point for 'how was my day/week'.",
    rangeShape,
    (args) => range(args, 365, byQuery("/usersummary-service/v2/dailysummaries")),
  );

  tool(
    "get_sleep",
    "Sleep. With `date` (or no arguments): one night in detail (stages, score, SpO2, respiration, HRV). " +
      "With start_date/end_date: a summary of each night.",
    dayOrRangeShape,
    (args) =>
      args.start_date || args.end_date
        ? range(args, 31, byQuery("/sleep-service/sleep/dailySleepSummariesByDate"))
        : day(args.date, args.raw, (date) => ["/sleep-service/sleep/dailySleep", { date }]),
  );

  tool("get_heart_rate", "Heart rate of one day: resting, min, max and the intraday series.", dayShape, (args) =>
    day(args.date, args.raw, (date) => ["/wellness-service/wellness/dailyHeartRate", { date }]),
  );

  tool(
    "get_hrv",
    "Heart rate variability. With `date`: that night's summary and readings. " +
      "With start_date/end_date: daily summaries (weekly average, baseline, status).",
    dayOrRangeShape,
    (args) =>
      args.start_date || args.end_date
        ? range(args, 28, byPath("/hrv-service/hrv/daily"))
        : day(args.date, args.raw, (date) => [`/hrv-service/hrv/${date}`]),
  );

  tool("get_body_battery", "Body Battery of each day: charged, drained, highs, lows and intraday values.", rangeShape, (args) =>
    range(args, 31, byQuery("/wellness-service/wellness/bodyBattery/reports/daily")),
  );

  tool("get_stress", "Average and maximum stress of each day.", rangeShape, (args) =>
    range(args, 28, byPath("/usersummary-service/stats/stress/daily")),
  );

  tool("get_steps", "Steps, step goal and distance of each day.", rangeShape, (args) =>
    range(args, 28, byPath("/usersummary-service/stats/steps/daily")),
  );

  tool("get_spo2", "Pulse oximetry (SpO2) of one day.", dayShape, (args) =>
    day(args.date, args.raw, (date) => [`/wellness-service/wellness/daily/spo2acclimation/${date}`]),
  );

  tool("get_hydration", "Hydration of each day: intake and goal.", rangeShape, (args) =>
    range(args, 31, byPath("/usersummary-service/stats/hydration/daily")),
  );

  tool("get_food_logs", "Nutrition and food logs of one day.", dayShape, (args) =>
    day(args.date, args.raw, (date) => [`/nutrition-service/food/logs/${date}`]),
  );

  tool(
    "get_vo2max",
    "Daily VO2 max estimates. Default range: last 30 days.",
    {
      start_date: startDate30,
      end_date: endDate,
      sport: z.string().optional().describe("Sport filter, e.g. RUNNING or CYCLING."),
      raw,
    },
    (args) => range(args, 90, byPath("/metrics-service/metrics/maxmet/daily", args.sport ? { sport: args.sport } : {}), 30),
  );

  tool("get_fitness_age", "Fitness age and the factors behind it.", dayShape, (args) =>
    day(args.date, args.raw, (date) => [`/fitnessage-service/fitnessage/v2/${date}`]),
  );

  tool(
    "get_weight",
    "Weight and body composition. Default range: last 30 days.",
    { start_date: startDate30, end_date: endDate, raw },
    (args) => range(args, 90, byPath("/weight-service/weight/range", { includeAll: "true" }), 30),
  );

  tool(
    "list_activities",
    "Search activities, most recent first. Returns summaries: id, name, type, start time, distance, duration, pace, " +
      "heart rate, calories, training effect... Use get_activity for the detail.",
    {
      start_date: z.string().optional().describe(`Only activities on or after this day (${DAY_FORMAT}).`),
      end_date: z.string().optional().describe(`Only activities on or before this day (${DAY_FORMAT}).`),
      activity_type: z
        .string()
        .optional()
        .describe("Parent type, e.g. running, cycling, swimming or fitness_equipment (gym). See get_activity_types."),
      activity_sub_type: z.string().optional().describe("Child type, e.g. trail_running or strength_training."),
      limit: z.int().min(1).max(100).default(20),
      offset: z.int().min(0).default(0),
    },
    async (args) => {
      const params: Params = { start: args.offset, limit: args.limit };
      if (args.start_date) params.startDate = parseDay(args.start_date, timeZone);
      if (args.end_date) params.endDate = parseDay(args.end_date, timeZone);
      if (args.activity_type) params.activityType = args.activity_type;
      if (args.activity_sub_type) params.activitySubType = args.activity_sub_type;
      const activities = await api.get("/activitylist-service/activities/search/activities", params);
      return { offset: args.offset, limit: args.limit, activities: compact(activities) };
    },
  );

  tool(
    "get_activity",
    "Full detail of one activity: metrics, laps or splits, device, location.",
    {
      activity_id: activityId.describe("Activity id from list_activities."),
      include_workouts: z.boolean().default(false).describe("Also return the structured workout linked to the activity."),
      raw,
    },
    async (args) => {
      const path = `/activity-service/activity/${args.activity_id}`;
      const [data, workouts] = await Promise.all([
        api.get(path),
        args.include_workouts ? api.get(`${path}/workouts`) : undefined,
      ]);
      return {
        activityId: args.activity_id,
        data: shape(data, args.raw),
        ...(args.include_workouts && { workouts: compact(workouts) }),
      };
    },
  );

  tool("get_activity_types", "Activity types and their sub-types, to filter list_activities.", {}, async () => ({
    activityTypes: compact(await api.get("/activity-service/activity/activityTypes/simple"), Infinity),
  }));

  tool(
    "garmin_api_get",
    "Advanced: GET any other endpoint of Garmin's read-only Personal API, as listed in its Swagger documentation.",
    {
      path: z
        .string()
        .describe("Path starting with '/', e.g. /wellnessactivity-service/activity/summary/range/2026-11-01/2026-11-07"),
      params: z.record(z.string(), z.string()).optional().describe("Query string parameters."),
      raw,
    },
    async ({ path, params, raw: full }) => {
      const allowed = /^\/[\w\-./]+$/.test(path) && !path.includes("..") && !path.includes("//");
      if (!allowed || /^\/(\.\/)*(personalapitoken|download)-service/i.test(path)) {
        throw new GarminError("Invalid or disallowed path.");
      }
      return { path, data: shape(await api.get(path, params), full) };
    },
  );
}
