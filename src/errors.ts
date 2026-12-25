/** An error whose message is safe to show to the user or the model. */
export class GarminError extends Error {}

/** The request may or may not have been applied by Garmin. */
export class UnknownOutcomeError extends GarminError {}
