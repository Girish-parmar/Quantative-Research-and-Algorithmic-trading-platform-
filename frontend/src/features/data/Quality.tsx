import { useQueryClient } from "@tanstack/react-query";
import { api, ok, type Schemas } from "../../shared/api";
import { day, marketTime, number, price } from "../../shared/format";
import { Loaded } from "../../shared/Loaded";
import { Table } from "../../shared/Table";
import { Button, Panel, ProblemNote, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useMay } from "../auth/session";

const STATUS: Record<Schemas["PriceStatus"], string> = { fresh: "Fresh", stale: "Old", gap: "After a gap", bad: "Impossible price", closed: "Market is closed", missing: "Nothing arrived yet" };

export function Live({ id }: { id: string }) {
  const { time } = useDisplay();
  const queries = useQueryClient();
  const mayChange = useMay("trade");
  const prices = useData(["prices", "live"], () => ok(api.GET("/api/v1/live")));
  const now = prices.data?.find((item) => item.instrument_id === id);
  const path = { params: { path: { instrument_id: id } } };
  const change = useAction(async () => {
    await ok(now ? api.DELETE("/api/v1/live/{instrument_id}", path) : api.PUT("/api/v1/live/{instrument_id}", path));
    await queries.invalidateQueries({ queryKey: ["prices"] });
  });
  return (
    <div>
      <dt>Live price</dt>
      <dd>{prices.error ? "Not known" : !prices.data ? "…" : !now ? "Not followed" : now.bid && now.ask ? `${price(now.bid)} / ${price(now.ask)}` : "missing"}</dd>
      <dd className="small">{now ? `${STATUS[now.status]}. Data time: ${time(now.priced_at)}` : "Prices only arrive for what is followed."}</dd>
      {mayChange && prices.data ? <dd><Button busy={change.busy} onClick={() => { void change.run(); }}>{now ? "Stop following it" : "Follow it"}</Button></dd> : null}
      {change.error ? <dd><ProblemNote error={change.error} /></dd> : null}
    </div>
  );
}

export const ADJUSTED: Record<Schemas["Adjustment"], string> = { raw: "nothing", split: "splits", all: "splits and dividends" };

/** Every delivery stays as it came. What was found in it stands beside it. */
export function Batches({ id }: { id: string }) {
  const batches = useData(["data", "batches", id], () => ok(api.GET("/api/v1/data/batches", { params: { query: { instrument_id: id } } })));
  return (
    <Panel title="Stored prices and their quality">
      <Loaded from={batches}>{(rows) => (
        <Table caption="Stored prices and their quality" rows={rows} id={(row) => row.id} empty="No prices are stored for it."
          columns={[
            { head: "Bars", cell: (row) => <><strong>{row.timeframe}</strong><br /><span className="small">from {row.source}, adjusted for {ADJUSTED[row.adjustment]}</span></> },
            { head: "Period", cell: (row) => <>{day(row.start)}<br />to {day(row.end)}</> }, { head: "Number", right: true, cell: (row) => number(row.bar_count, 0) },
            { head: "Used", cell: (row) => <strong className={row.accepted ? "" : "loss"}>{row.accepted ? "Yes" : "No, refused"}</strong> },
            { head: "File", cell: (row) => (row.accepted ? <SaveFile id={id} batch={row} /> : "–") },
            { head: "What was found", text: true, cell: (row) => <Findings batch={row} /> },
          ]} />
      )}</Loaded>
    </Panel>
  );
}

const MOST = 9_000;

/** The same form that "Use my own file" reads. A long period is cut to its newest bars. */
function SaveFile({ id, batch }: { id: string; batch: Schemas["BatchView"] }) {
  const save = useAction(async () => {
    const [first, last] = [Date.parse(batch.start), Date.parse(batch.end)];
    const start = new Date(batch.bar_count > MOST ? last - ((last - first) * MOST) / batch.bar_count : first).toISOString();
    const query = { instrument_id: id, timeframe: batch.timeframe, source: batch.source, adjustment: batch.adjustment, start, end: batch.end };
    const { bars } = await ok(api.GET("/api/v1/data/bars", { params: { query } }));
    const daily = batch.timeframe === "1d";
    const lines = bars.map((bar) => [daily ? bar.start.slice(0, 10) : marketTime(bar.start), bar.open, bar.high, bar.low, bar.close, bar.volume].join(","));
    const address = URL.createObjectURL(new Blob([`${daily ? "date" : "time"},open,high,low,close,volume\n${lines.join("\n")}\n`], { type: "text/csv" }));
    Object.assign(document.createElement("a"), { href: address, download: `${batch.source}-${batch.timeframe}.csv` }).click();
    URL.revokeObjectURL(address);
  });
  return <><Button busy={save.busy} onClick={() => { void save.run(); }}>Save as CSV</Button>{save.error ? <ProblemNote error={save.error} /> : null}</>;
}

export function Findings({ batch }: { batch: Schemas["BatchView"] }) {
  if (batch.findings.length === 0) return "Nothing wrong";
  return (
    <>
      <ul className="notes">{batch.findings.map((item) => <li key={`${item.check} ${item.first_at}`}><strong>{item.severity}:</strong> {item.detail || item.check} {item.count > 1 ? `(${number(item.count, 0)} times)` : ""}</li>)}</ul>
      {batch.accepted && batch.accept_reason ? <span className="small">Accepted because: {batch.accept_reason}</span> : null}
    </>
  );
}
