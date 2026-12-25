import * as z from "zod";
import type { ConnectApi } from "./connect-api";
import { parseDay } from "./dates";
import { GarminError, UnknownOutcomeError } from "./errors";
import { exerciseName, findExercises, getExercise } from "./exercises";
import type { DefineTool } from "./tool";

const ACTIVITY_PATH = "/activity-service/activity";

const gymSet = z.strictObject({
  reps: z.int().min(1).max(1000).optional().describe("Repetitions. Omit for timed exercises."),
  weight_kg: z.number().min(0).max(1000).optional().describe("Load in kg. Omit for bodyweight."),
  duration_seconds: z.number().positive().max(7200).optional().describe("Time under work."),
  rest_seconds: z.number().positive().max(7200).optional().describe("Rest after this set."),
});
const gymExercises = z
  .array(
    z.strictObject({
      exercise: z.string().describe("Exact name returned by search_exercises."),
      sets: z.array(gymSet).min(1).max(50),
    }),
  )
  .min(1)
  .max(60)
  .describe("In the order performed; repeat an exercise for supersets.");
const activityId = z.int().positive().describe("Strength activity id from list_activities.");

/** A set as Garmin stores it: weight in grams (-1 means no load) and each rest as its own set. */
interface WireSet {
  setType: string;
  exercises: { category: string; name: string | null; probability?: number }[] | null;
  repetitionCount: number | null;
  weight: number | null;
  duration: number | null;
}

function toWireSets(exercises: z.output<typeof gymExercises>): WireSet[] {
  const out: WireSet[] = [];
  for (const { exercise, sets } of exercises) {
    const match = getExercise(exercise);
    if (!match) {
      const similar = findExercises(exercise, 5).map((e) => e.name).join(", ") || "none";
      throw new GarminError(`Unknown exercise '${exercise}'. Similar: ${similar}. Use search_exercises.`);
    }
    for (const set of sets) {
      if (set.reps === undefined && set.duration_seconds === undefined) {
        throw new GarminError(`Each set of ${match.name} needs reps or duration_seconds.`);
      }
      out.push({
        setType: "ACTIVE",
        exercises: [{ category: match.category, name: match.wireName, probability: 100 }],
        repetitionCount: set.reps ?? null,
        weight: set.weight_kg === undefined ? -1 : Math.round(set.weight_kg * 1000),
        duration: set.duration_seconds ?? null,
      });
      if (set.rest_seconds) {
        out.push({ setType: "REST", exercises: [], repetitionCount: null, weight: -1, duration: set.rest_seconds });
      }
    }
  }
  return out;
}

function toReadableSets(payload: unknown) {
  const sets = (payload as { exerciseSets?: WireSet[] | null } | null)?.exerciseSets ?? [];
  return sets
    .filter((set) => set.setType === "ACTIVE")
    .map((set) => {
      // The watch may offer several guesses; Garmin shows the first.
      const guess = set.exercises?.[0];
      return {
        exercise: exerciseName(guess?.category, guess?.name),
        reps: set.repetitionCount ?? undefined,
        weight_kg: set.weight && set.weight > 0 ? set.weight / 1000 : undefined,
        duration_seconds: set.duration ?? undefined,
      };
    });
}

export function registerGymTools(tool: DefineTool, api: ConnectApi, timeZone: string): void {
  const readSets = async (id: number) => toReadableSets(await api.request("GET", `${ACTIVITY_PATH}/${id}/exerciseSets`));

  async function writeSets(id: number, exerciseSets: WireSet[]) {
    await api.request("PUT", `${ACTIVITY_PATH}/${id}/exerciseSets`, { activityId: id, exerciseSets });
    return { activityId: id, url: `https://connect.garmin.com/app/activity/${id}`, savedSets: await readSets(id) };
  }

  tool(
    "search_exercises",
    "Find Garmin's exact names of gym exercises. Translate the user's words to English first.",
    { query: z.string().trim().min(2).max(100).describe("Words of the ENGLISH name, e.g. 'barbell bench press'.") },
    async ({ query }) => findExercises(query).map(({ name, muscles, equipment }) => ({ exercise: name, muscles, equipment })),
  );

  tool(
    "get_gym_sets",
    "Exercises, reps and weights of a strength activity. Useful to compare with earlier sessions.",
    { activity_id: activityId },
    async ({ activity_id }) => ({ activityId: activity_id, sets: await readSets(activity_id) }),
  );

  tool(
    "log_gym_session",
    "Create a strength activity in Garmin Connect with its sets. First check with list_activities " +
      "(activity_type fitness_equipment) whether the watch already recorded that session: if so use set_gym_sets, " +
      "or it will be duplicated. Ask the user for any missing date, time, duration, reps or weight: never invent them.",
    {
      exercises: gymExercises,
      date: z.string().min(1).describe("Day (YYYY-MM-DD, 'today', 'yesterday' or '-N')."),
      start_time: z.string().regex(/^([01]\d|2[0-3]):[0-5]\d$/).describe("Local start time, HH:MM (24 h)."),
      duration_minutes: z.int().min(1).max(600),
      name: z.string().min(1).max(100).default("Gimnasio").describe("Title of the activity."),
    },
    async (args) => {
      const sets = toWireSets(args.exercises);
      const activity = {
        activityTypeDTO: { typeKey: "strength_training" },
        accessControlRuleDTO: { typeId: 2, typeKey: "private" },
        timeZoneUnitDTO: { unitKey: timeZone },
        activityName: args.name,
        metadataDTO: { autoCalcCalories: true },
        summaryDTO: {
          startTimeLocal: `${parseDay(args.date, timeZone)}T${args.start_time}:00.000`,
          distance: 0,
          duration: args.duration_minutes * 60,
        },
      };
      let id: number;
      try {
        const created = (await api.request("POST", ACTIVITY_PATH, activity)) as { activityId?: unknown } | null;
        id = Number(created?.activityId);
        if (!Number.isSafeInteger(id) || id <= 0) throw new UnknownOutcomeError("No activity id.");
      } catch (error) {
        if (!(error instanceof UnknownOutcomeError)) throw error;
        throw new GarminError(
          "Garmin did not confirm whether the activity was created. Check list_activities before retrying, to avoid a duplicate.",
        );
      }
      try {
        return await writeSets(id, sets);
      } catch (error) {
        const reason = error instanceof GarminError ? error.message : "Unexpected error.";
        throw new GarminError(
          `Activity ${id} was created, but its sets could not be confirmed: ${reason} ` +
            `Do not create it again: check get_gym_sets and, if needed, use set_gym_sets with activity_id=${id}.`,
        );
      }
    },
    { writes: true },
  );

  tool(
    "set_gym_sets",
    "Put exercises, reps and weights in an existing strength activity, such as one recorded by the watch. It replaces " +
      "all of its sets, including the timing recorded by the watch, so it refuses to do so unless replace_existing is true.",
    {
      activity_id: activityId,
      exercises: gymExercises,
      replace_existing: z
        .boolean()
        .default(false)
        .describe("Overwrite the sets already recorded. Only after the user agrees."),
    },
    async (args) => {
      const sets = toWireSets(args.exercises);
      const existing = await readSets(args.activity_id);
      if (existing.length && !args.replace_existing) {
        throw new GarminError(
          `Activity ${args.activity_id} already has ${existing.length} sets: ${JSON.stringify(existing.slice(0, 10))}. ` +
            "Ask the user before overwriting them with replace_existing=true.",
        );
      }
      return writeSets(args.activity_id, sets);
    },
    { writes: true },
  );
}
