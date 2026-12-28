/** The saved strategy format, as the screen works with it. The server checks everything again. */
export type Given = number | string | boolean | null; // text such as "$fast" is a parameter; null is still empty
export type Price = { price: string };
export type IndicatorUse = { indicator: string; output?: string; version?: string } & Record<string, Given | undefined>;
export type MeasureUse = { measure: string; field?: string; benchmark?: string; model?: string };
export type Operand = number | string | null | Price | IndicatorUse | MeasureUse;
export type Comparison = { left: Operand; op: string; right: Operand };
export type Condition = Comparison | { all: Condition[] } | { any: Condition[] };

export type Leg =
  | { kind: "share" | "future"; side: "buy" | "sell" }
  | { kind: "option"; side: "buy" | "sell"; right: "call" | "put"; days_to_expiry: { min: number | null; max: number | null }; delta: number | null; ratio: number | null };
export type Action = { type: "reduce" | "add"; fraction: number | null } | { type: "roll" };
export type Adjustment = { id: string; mode: "once" | "continuous"; when: Condition; action: Action; max_times?: number | null; minutes_between?: number | null };
export type Sizing = { method: string } & Record<string, Given>;
export type RuleSet = { id: string; entry: Condition; legs: Leg[]; sizing: Sizing; stop_loss_pct?: number | null; adjustments?: Adjustment[]; exit: Condition };
export type Parameter = { type: "int" | "decimal" | "choice" | "switch"; default: Given; min?: number | null; max?: number | null; step?: number | null; choices?: string[] };
export type EventRule = { type: string; action: string; days: number | null };
export type Execution = { method: string; max_revisions?: number | null; seconds_between?: number | null; final_action?: string; slices?: number | null; duration_minutes?: number | null; price_limit_pct?: number | null };
export type Doc = {
  schema_version: 1;
  name: string;
  universe: string[];
  timeframe: string;
  data?: { source: string; prices: string };
  parameters?: Record<string, Parameter>;
  sets: RuleSet[];
  universal_exit?: Condition;
  events?: EventRule[];
  execution?: Execution;
  limits?: { max_entries_per_day: number | null; on_order_error: string };
};

export const newComparison = (): Comparison => ({ left: { price: "close" }, op: ">", right: null });
export const newCondition = (): Condition => ({ all: [newComparison()] });
export const newSet = (id: string): RuleSet => ({
  id, entry: newCondition(), legs: [{ kind: "share", side: "buy" }], sizing: { method: "share_of_equity", share: 0.02 }, stop_loss_pct: 0.05, adjustments: [], exit: newCondition(),
});
/** Takes only these two: the server refuses a strategy with anything more in it. */
export const newDocument = ({ source, prices }: { source: string; prices: "raw" | "split" }): Doc => ({
  schema_version: 1, name: "", universe: [], timeframe: "1d", data: { source, prices }, parameters: {}, sets: [newSet("main")], events: [],
  execution: { method: "limit", max_revisions: 0, seconds_between: 5, final_action: "cancel" }, limits: { max_entries_per_day: 1, on_order_error: "pause" },
});

/** Only for the made-up market. It passes the checks there, because DEMO5 has a pattern that was planted on purpose. */
export function exampleDocument(): Doc {
  const average = { indicator: "sma", period: "$days" };
  const rule = (op: string): Condition => ({ all: [{ left: { price: "close" }, op, right: average }] });
  const empty = newDocument({ source: "sample", prices: "split" });
  return {
    ...empty, name: "Example", universe: ["DEMO5"], parameters: { days: { type: "int", default: 4, min: 3, max: 8, step: 1 } },
    sets: [{ ...newSet("main"), entry: rule(">"), exit: rule("<"), stop_loss_pct: null }],
  };
}

export const isGroup = (item: Condition): item is { all: Condition[] } | { any: Condition[] } => "all" in item || "any" in item;
export const groupOf = (item: { all: Condition[] } | { any: Condition[] }): { how: "all" | "any"; parts: Condition[] } =>
  "all" in item ? { how: "all", parts: item.all } : { how: "any", parts: item.any };
export const madeGroup = (how: "all" | "any", parts: Condition[]): Condition => (how === "all" ? { all: parts } : { any: parts });

/** A free name such as set_2 that is not used yet. */
export function freeName(start: string, used: string[]): string {
  let number = used.length + 1;
  while (used.includes(`${start}_${String(number)}`)) number += 1;
  return `${start}_${String(number)}`;
}
