import type { Schemas } from "../../shared/api";

export type State = Schemas["VersionView"]["state"];
export const STATES: Record<State, string> = {
  draft: "Draft", tested: "Tested", validated: "Passed the final test", paper: "Paper trading allowed", awaiting_approval: "Waits for approval",
  live: "Live", paused: "Paused", retired: "Retired",
};

/** What a person can do next here. A test result has to show the other steps; that is done beside the result. */
export const STEPS: Partial<Record<State, readonly (readonly [State, string])[]>> = {
  draft: [["retired", "Retire it"]],
  tested: [["retired", "Retire it"]],
  validated: [["paper", "Allow paper trading"], ["retired", "Retire it"]],
  paper: [["paused", "Pause it"], ["retired", "Retire it"]],
  awaiting_approval: [["paper", "Back to paper"], ["paused", "Pause it"], ["retired", "Retire it"]],
  paused: [["paper", "Allow paper trading again"], ["retired", "Retire it"]],
};
export const NEXT: Record<State, string> = {
  draft: "Next: a whole backtest with costs. Then use its result as proof.",
  tested: "Next: a check against all pass marks, and then the final test, once.",
  validated: "Next: allow paper trading.",
  paper: "It may trade on a paper account.",
  awaiting_approval: "It waits for the owner. Live trading cannot be turned on in this version of the application.",
  live: "", paused: "It opens nothing new. Open positions can still be closed.", retired: "It is not used any more.",
};
