import { useMemo } from "react";
import type { Schemas } from "../../shared/api";
import { api, ok } from "../../shared/api";
import type { Choice } from "../../shared/inputs";
import { useData } from "../../shared/useData";

export type Indicator = Schemas["IndicatorView"];
export type Palette = { indicators: Indicator[]; measures: string[]; parameters: string[]; models: { id: string; words: string }[] };
export type Definition = { name: string; type: "int" | "decimal" | "choice" | "switch"; default: string | number | boolean; min: string | number | null; max: string | number | null; step: string | number | null; choices: string[] };

/** What a condition can be made of. The names come from the server, the words from here. */
export function usePalette({ held, parameters = "" }: { /** Also what belongs to an open position. */ held: boolean; /** Names with a space between them. */ parameters?: string }) {
  const from = useData(["building", "indicators"], () => ok(api.GET("/api/v1/indicators")));
  const { data: measures } = useData(["building", "measures"], () => ok(api.GET("/api/v1/strategies/measures")), { staleTime: Infinity });
  const { data: models } = useData(["research", "models"], () => ok(api.GET("/api/v1/models")));
  const palette = useMemo<Palette>(() => ({
    indicators: from.data ?? [],
    measures: measures ? [...measures.general, ...(held ? [...measures.position, ...measures.strategy] : [])] : [],
    parameters: parameters ? parameters.split(" ") : [],
    models: (models ?? []).map((item) => ({ id: item.id, words: `Model ${String(item.number)} (${item.method}, ${item.state})` })),
  }), [from.data, measures, models, held, parameters]);
  return { from, palette };
}

export const WORDS: Record<string, string> = {
  open: "Open", high: "High", low: "Low", close: "Close", volume: "Volume",
  implied_volatility: "Implied volatility", implied_volatility_change: "Change of implied volatility", historical_volatility: "Historical volatility",
  forecast_volatility: "Forecast volatility", risk_premium: "Volatility risk premium", build_up_calls: "Build-up of calls", build_up_puts: "Build-up of puts",
  ratio_interest: "Put/call ratio of open interest", ratio_volume: "Put/call ratio of volume", ratio_modified: "Modified put/call ratio", unwinding: "Unwinding of puts and calls",
  combined: "Combined options score", seasonality: "Seasonality of today", rotation: "Rotation against a benchmark", model: "Learned model (chance from 0 to 1)",
  har: "HAR (day, week and month)", position_loss_pct: "Loss of the position", position_profit_pct: "Profit of the position", days_held: "Days held", days_to_expiry: "Days to expiry",
  strategy_loss_pct: "Loss of the whole strategy", strategy_profit_pct: "Profit of the whole strategy",
};
export const words = (name: string): string => WORDS[name] ?? `${name.charAt(0).toUpperCase()}${name.slice(1).replaceAll("_", " ")}`;
export const named = (names: readonly string[], kind: string): Choice[] => names.map((name) => [`${kind}:${name}`, words(name)]);

export const OPS: readonly Choice[] = [
  [">", "is above"], [">=", "is at least"], ["<", "is below"], ["<=", "is at most"], ["crosses_above", "crosses above"], ["crosses_below", "crosses below"],
];

export const SIZING: Record<string, { words: string; hint: string; fields: Record<string, { label: string; max?: number; start: number }> }> = {
  share_of_equity: { words: "Share of the equity", hint: "0.02 is 2%.", fields: { share: { label: "Share", max: 1, start: 0.02 } } },
  risk_per_trade: { words: "Risk for each trade", hint: "Loses this share of the equity if the stop is hit. Needs a stop loss.", fields: { risk: { label: "Risk", max: 0.05, start: 0.005 } } },
  fixed_amount: { words: "Fixed amount", hint: "In dollars.", fields: { amount: { label: "Amount", start: 1000 } } },
  fixed_quantity: { words: "Fixed quantity", hint: "Shares or contracts.", fields: { quantity: { label: "Quantity", start: 1 } } },
  volatility_target: { words: "Volatility target", hint: "0.10 lets the position move about 10% of the equity in a year.", fields: { target: { label: "Target", max: 0.5, start: 0.1 } } },
  capped_kelly: { words: "Kelly with a cap", hint: "Needs a history of trades. Both numbers are shares.", fields: { fraction: { label: "Fraction of Kelly", max: 0.5, start: 0.25 }, cap: { label: "Cap", max: 0.5, start: 0.05 } } },
};
