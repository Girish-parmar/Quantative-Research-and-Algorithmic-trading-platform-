import type { Schemas } from "../../shared/api";
import type { About } from "../../shared/Figure";
import { number, percent } from "../../shared/format";
import { age } from "../../shared/prices";
import { Table } from "../../shared/Table";
import { useDisplay } from "../../shared/useDisplay";
import { words } from "../strategies/blocks";

export type Measure = Schemas["OptionsView"]["calls"];
type Row = { measure: Measure; title?: string; percent?: boolean };

const QUALITY = { good: "Good", late: "Late", none: "No value" } as const;
const plain = (value: unknown, share = false): string => {
  if (value === null || value === undefined) return "missing";
  if (typeof value === "number") return share ? percent(value) : number(value, 4);
  if (typeof value === "boolean") return value ? "yes" : "no";
  return typeof value === "string" ? value : JSON.stringify(value);
};

/** What a chart says about its data, taken from the reading behind it. */
export const aboutOf = (measure: Measure, missing: number): About => ({
  source: measure.source || "none", dataTime: measure.available_at, delay: measure.delayed ? `${age(measure.available_at)}, delayed` : age(measure.available_at), missing,
});

/** Each reading with its numbers, its data day and the reason when there is none. Missing is a word, never a zero. */
export function MeasureTable({ caption, rows }: { caption: string; rows: readonly Row[] }) {
  const { time } = useDisplay();
  return (
    <Table caption={caption} rows={rows} id={(row) => row.measure.name} empty="–"
      columns={[
        { head: "Reading", cell: (row) => <strong>{row.title ?? words(row.measure.name)}</strong> },
        { head: "Value", right: true, cell: (row) => plain(row.measure.value, row.percent) },
        { head: "Signal (−1 to 1)", right: true, cell: (row) => (row.measure.signal === null ? "none" : number(row.measure.signal, 2)) },
        { head: "Data", cell: ({ measure }) => (
          measure.available_at === null ? <>{measure.reason || "There is no data."}</> : (
            <>Day {measure.data_day ?? "unknown"}, known since {time(measure.available_at)}{measure.delayed ? <strong> · delayed</strong> : null}{measure.reason ? <><br />{measure.reason}</> : null}</>
          )
        ) },
        { head: "Source", cell: ({ measure }) => measure.source || "none" },
        { head: "Quality", cell: ({ measure }) => `${QUALITY[measure.quality]}, ${String(measure.sample_size)} numbers` },
        { head: "Behind it", cell: ({ measure }) => (
          Object.keys(measure.details).length === 0 ? "–" : (
            <details><summary>Raw numbers</summary><dl className="raw">{Object.entries(measure.details).map(([name, value]) => <div key={name}><dt>{words(name)}</dt><dd>{plain(value)}</dd></div>)}</dl></details>
          )
        ) },
      ]} />
  );
}
