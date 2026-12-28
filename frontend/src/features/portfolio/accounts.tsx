import type { ReactNode } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { minus, same, sum } from "../../shared/exact";
import { Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { go, Link, usePath, useSearch } from "../../shared/router";
import { Panel } from "../../shared/ui";
import { useData } from "../../shared/useData";

export type Account = Schemas["AccountView"] & { id: string };
export type Value = Schemas["ValueView"];
export type Proof = Schemas["ProofView"];

const read = () => ok(api.GET("/api/v1/portfolio"));
export const useAccounts = () => useData(["portfolio", "accounts"], read);

/** The account in the address, or the first one. Its kind is always written beside its name. */
export function WithAccount({ children }: { children: (account: Awaited<ReturnType<typeof read>>[number]) => ReactNode }) {
  const accounts = useAccounts();
  const path = usePath();
  const wanted = useSearch().get("account");
  return (
    <Loaded from={accounts}>{(all) => {
      const chosen = all.find((item) => item.id === wanted) ?? all[0];
      if (!chosen) return <Panel><p>There is no account yet. <Link to="/portfolio">Open a paper account</Link> to begin.</p></Panel>;
      return (
        <>
          <Panel><Select label="Account" value={chosen.id} choices={all.map((item) => [item.id, `${item.name} (${item.mode})`] as const)} onChange={(id) => { go(`${path}?account=${id}`, { replace: true }); }} /></Panel>
          {children(chosen)}
        </>
      );
    }}</Loaded>
  );
}

export type Pair = { name: string; shown: string; ledger: string };
/** What this screen shows beside what the lines of the ledger add up to. */
export const pairs = (value: Value, { books }: Proof): Pair[] => [
  { name: "Cash", shown: value.cash, ledger: books.cash ?? "0" },
  { name: "Cost of what is held", shown: sum(value.held.map((item) => item.cost)), ledger: books.holdings ?? "0" },
  { name: "Closed profit", shown: value.closed_profit, ledger: minus(books.trading_profit ?? "0") },
  { name: "Fees", shown: value.fees, ledger: books.fees ?? "0" },
  { name: "Dividends", shown: value.dividends, ledger: minus(books.dividends ?? "0") },
  { name: "Interest", shown: value.interest, ledger: minus(books.interest ?? "0") },
  { name: "Corrections", shown: value.corrections, ledger: minus(books.corrections ?? "0") },
  { name: "Paid in", shown: value.deposits, ledger: minus(books.deposits ?? "0") },
];

export type Totals = { value: Value; proof: Proof; rows: Pair[]; agrees: boolean };

/** Both answers belong to one moment. A trade between them would look like a mistake, so it asks again. */
async function readTotals(account_id: string): Promise<Totals> {
  const params = { params: { path: { account_id } } };
  for (let left = 2; ; left -= 1) {
    const [value, proof] = await Promise.all([ok(api.GET("/api/v1/portfolio/{account_id}", params)), ok(api.GET("/api/v1/portfolio/{account_id}/proof", params))]);
    const rows = pairs(value, proof);
    const agrees = proof.differences.length === 0 && rows.every((row) => same(row.shown, row.ledger));
    if (agrees || left === 0) return { value, proof, rows, agrees };
  }
}
const MOVING = { meta: { also: ["prices"] } } as const; // both contain the open profit
export const useTotals = (id: string) => useData(["portfolio", "totals", id], () => readTotals(id), MOVING);
export const usePerformance = (id: string, version = "") => useData(["portfolio", "performance", id, version], () =>
  ok(api.GET("/api/v1/performance/{account_id}", { params: { path: { account_id: id }, query: version ? { strategy_version_id: version } : {} } })), MOVING);
