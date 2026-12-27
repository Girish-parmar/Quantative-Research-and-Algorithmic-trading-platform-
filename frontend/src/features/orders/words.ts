import type { Schemas } from "../../shared/api";

export type Order = Schemas["OrderView"];
export const STATES: Record<Order["state"], string> = {
  created: "Made", risk_refused: "Refused by risk", approved: "Allowed by risk", waiting_for_owner: "Waits for the owner", declined: "Declined", submitting: "Being sent",
  unknown: "Not clear, being checked", not_received: "Never arrived at the broker", accepted: "At the broker", partly_filled: "Partly filled", filled: "Filled", cancel_requested: "Being cancelled", cancelled: "Cancelled", rejected: "Refused by the broker", expired: "Ended by itself",
};
export const PURPOSES: Record<string, string> = { entry: "Entry", adjustment: "Adjustment", exit: "Exit", universal_exit: "Exit of all", emergency: "Emergency" };
export const SIDES: Record<Schemas["Side"], string> = { buy: "Buy", sell: "Sell" };
