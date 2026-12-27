import { useQueries } from "@tanstack/react-query";
import { api, ok, Problem } from "./api";

/** The symbols of instruments that are known only by their ID. An unknown one shows the start of its ID. */
export function useSymbols(ids: readonly string[]): (id: string) => string {
  const found = useQueries({
    queries: [...new Set(ids)].map((id) => ({
      queryKey: ["data", "instrument", id], staleTime: 3_600_000,
      queryFn: () => ok(api.GET("/api/v1/instruments/{instrument_id}", { params: { path: { instrument_id: id } } })),
    })),
    combine: (all) => new Map(all.flatMap(({ data }) => (data ? [[data.id, data.symbol] as const] : []))),
  });
  return (id) => found.get(id) ?? `${id.slice(0, 8)}…`;
}

/** The instruments behind typed symbols. Every unknown one is named. */
export async function instrumentsOf(symbols: readonly string[]): Promise<string[]> {
  if (symbols.length === 0) throw new Problem("NO_SYMBOL", "Type at least one symbol.");
  const unknown: string[] = [];
  const ids: string[] = [];
  await Promise.all(symbols.map(async (symbol, index) => {
    try {
      ids[index] = (await ok(api.GET("/api/v1/instruments", { params: { query: { symbol } } }))).id;
    } catch (error) {
      if (!(error instanceof Problem) || !error.code.startsWith("INPUT")) throw error;
      unknown.push(symbol);
    }
  }));
  if (unknown.length > 0) throw new Problem("UNKNOWN_SYMBOL", `Not known: ${unknown.sort().join(", ")}.`, "Check the spelling. New symbols are added on the screen Data.");
  return ids;
}

export const symbolsIn = (text: string): string[] => [...new Set(text.toUpperCase().split(/[\s,;]+/).filter(Boolean))];
