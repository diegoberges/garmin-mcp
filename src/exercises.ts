import rows from "./exercises.json";

export interface Exercise {
  category: string;
  /** Garmin sends no name for the generic exercise of a category. */
  wireName: string | null;
  name: string;
  muscles: string[];
  equipment: string[];
}

const normalize = (text: string) => text.toLowerCase().replaceAll("-", " ").trim().split(/\s+/).join(" ");

const catalog = new Map(
  (rows as [string, string, string, string[], string[]][]).map(([category, key, name, muscles, equipment]) => [
    normalize(name),
    { category, wireName: key && key !== category ? key : null, name, muscles, equipment } satisfies Exercise,
  ]),
);
const names = new Map([...catalog.values()].map((e) => [`${e.category}/${e.wireName ?? ""}`, e.name]));

export const getExercise = (name: string): Exercise | undefined => catalog.get(normalize(name));

export function exerciseName(category: string | null | undefined, wireName: string | null | undefined): string | undefined {
  const name = wireName && wireName !== category ? wireName : "";
  return names.get(`${category}/${name}`) ?? (name || category || undefined);
}

/** Exercises that match the most words of the query, shortest names first. */
export function findExercises(query: string, limit = 15): Exercise[] {
  const words = normalize(query).split(" ");
  let best = 1;
  let found: [string, Exercise][] = [];
  for (const entry of catalog) {
    const score = words.filter((word) => entry[0].includes(word)).length;
    if (score > best) {
      best = score;
      found = [];
    }
    if (score === best) found.push(entry);
  }
  return found
    .sort(([a], [b]) => a.length - b.length || (a < b ? -1 : 1))
    .slice(0, limit)
    .map(([, exercise]) => exercise);
}
