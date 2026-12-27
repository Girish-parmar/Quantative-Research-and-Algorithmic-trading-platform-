import { api, ok, Problem, type Schemas } from "./api";

export type Wish = { symbol: string; source: string; timeframe: Schemas["Timeframe"]; prices: Schemas["Adjustment"]; days: number };
export type Prices = { instrument: Schemas["InstrumentView"]; bars: Schemas["BarsView"] };

/** Stored prices of one symbol up to now. */
export async function readPrices({ symbol, source, timeframe, prices, days }: Wish): Promise<Prices> {
  const instrument = await ok(api.GET("/api/v1/instruments", { params: { query: { symbol: symbol.trim().toUpperCase() } } }));
  const end = new Date(), start = new Date(end.getTime() - days * 86_400_000);
  const query = { instrument_id: instrument.id, timeframe, source, adjustment: prices, start: start.toISOString(), end: end.toISOString() };
  const bars = await ok(api.GET("/api/v1/data/bars", { params: { query } }));
  if (bars.bars.length === 0) throw new Problem("NO_PRICES", "There are no stored prices for this.", "Choose another source or more days, or add prices on the screen Data.");
  return { instrument, bars };
}

/** The age of the newest number, in words. */
export function age(time: string | null, now = new Date()): string {
  if (!time) return "Delay unknown";
  const minutes = Math.max(0, Math.round((now.getTime() - new Date(time).getTime()) / 60_000));
  if (minutes < 60) return `Delay ${String(minutes)} min`;
  return minutes < 48 * 60 ? `Delay ${String(Math.round(minutes / 60))} h` : `Delay ${String(Math.round(minutes / 1440))} days`;
}
