import type { Schemas } from "../../shared/api";

export const OUTCOMES: Record<Schemas["Outcome"], string> = { allow: "Allowed", shrink: "Made smaller", refuse: "Refused" };
export const RULES: Record<string, string> = {
  mode: "Paper or live", position: "Closes only what is held", duplicate: "Not sent twice", price: "Price near the market", blocked: "New positions are allowed", eligibility: "Kind of instrument is allowed",
  restrictions: "No halt or other stop", fresh_prices: "Prices are new", option_spread: "Bid and ask are close", daily_loss: "Loss of today", drawdown: "Fall from the highest value", orders_per_minute: "Orders in one minute",
  entries_per_day: "Entries of a strategy in a day", order_value: "Size of one order", loss_per_trade: "Loss of one trade", daily_volume: "Part of the daily volume", cash: "Enough free cash", position_limit: "Most of one instrument",
  total_exposure: "Everything held together", futures_margin: "Money tied up in futures", loss_in_a_move: "Loss if everything moves 10% against you", undefined_risk: "Loss has an end", quantity: "Quantity is possible", snapshot: "Account is known",
};
