import type { McpServer } from "@modelcontextprotocol/server";
import * as z from "zod";
import { GarminError } from "./errors";

const READ_ONLY = { readOnlyHint: true, destructiveHint: false, openWorldHint: true };
const WRITES = { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true };

export type DefineTool = <Shape extends z.ZodRawShape>(
  name: string,
  description: string,
  shape: Shape,
  run: (args: z.output<z.ZodObject<Shape>>) => Promise<unknown>,
  options?: { writes: boolean },
) => void;

/** Tools answer with JSON text; only errors meant for the user reach the model. */
export function toolDefiner(server: McpServer): DefineTool {
  return (name, description, shape, run, options) => {
    server.registerTool(
      name,
      { description, inputSchema: z.strictObject(shape), annotations: options?.writes ? WRITES : READ_ONLY },
      async (args) => {
        try {
          const result = await run(args as Parameters<typeof run>[0]);
          return { content: [{ type: "text", text: JSON.stringify(result) }] };
        } catch (error) {
          if (!(error instanceof GarminError)) console.error(name, error);
          const text = error instanceof GarminError ? error.message : "Unexpected error in the Garmin server.";
          return { content: [{ type: "text", text }], isError: true };
        }
      },
    );
  };
}
