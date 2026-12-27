import { money, number } from "../../shared/format";
import { Table } from "../../shared/Table";
import { Note, Panel } from "../../shared/ui";
import { useSymbols } from "../../shared/useSymbols";
import type { Totals } from "./accounts";
import { useVersionNames } from "./versions";

/** Two ways to the same numbers: the fast sums of the screens, and every line of the ledger added up again. */
export function TotalsPanel({ totals: { proof, rows, agrees } }: { totals: Totals }) {
  const symbol = useSymbols(proof.differences.map((item) => item.instrument_id));
  const nameOf = useVersionNames(proof.differences.flatMap((item) => item.strategy_version_id ?? []));
  return (
    <Panel title="Totals and the ledger">
      <Agreement totals={{ proof, agrees }} />
      <Table caption="Totals and the ledger" rows={rows} id={(row) => row.name} empty=""
        columns={[
          { head: "Total", cell: (row) => row.name }, { head: "On this screen", right: true, cell: (row) => money(row.shown) }, { head: "Lines of the ledger", right: true, cell: (row) => money(row.ledger) },
        ]} />
      {proof.differences.length > 0 ? (
        <Table caption="Positions that do not agree" showCaption rows={proof.differences} id={(row) => `${row.instrument_id} ${row.strategy_version_id ?? ""}`} empty=""
          columns={[{ head: "Symbol", cell: (row) => symbol(row.instrument_id) }, { head: "Strategy", cell: (row) => nameOf(row.strategy_version_id) }, { head: "Shown", right: true, cell: (row) => number(row.saved, 8) }, { head: "Ledger", right: true, cell: (row) => number(row.ledger, 8) }]} />
      ) : null}
    </Panel>
  );
}

export function Agreement({ totals: { proof, agrees } }: { totals: Pick<Totals, "proof" | "agrees"> }) {
  if (agrees && proof.lines === 0) return <Note>The ledger has no line yet, so every total is zero.</Note>;
  if (agrees) return <Note kind="good">All totals agree with the {number(proof.lines, 0)} {proof.lines === 1 ? "line" : "lines"} of the ledger.</Note>;
  return <Note kind="bad"><strong>The totals do not agree with the ledger.</strong> Do not trust the numbers on this screen. Pause the strategies and look at the ledger.</Note>;
}
