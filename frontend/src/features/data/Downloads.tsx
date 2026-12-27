import { useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { day, number } from "../../shared/format";
import { Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { TIMEFRAMES } from "../../shared/PriceChoice";
import { Table } from "../../shared/Table";
import { Button, Panel, ProblemNote, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { usePrices } from "../auth/session";
import { useKey } from "../../shared/useKey";
import { instrumentsOf, useSymbols } from "../../shared/useSymbols";

type Download = Schemas["DownloadView"];
const STATES: Record<Download["state"], string> = { active: "Running", stopped: "Stopped", failed: "Failed", done: "Finished" };
const SOURCES = [["sample", "Made-up prices (DEMO1 to DEMO5)"], ["alpaca", "Alpaca"], ["ibkr", "Interactive Brokers"]] as const;
const before = (days: number) => new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10);

export function Downloads({ symbol, mayAdd }: { symbol: string; mayAdd: boolean }) {
  const downloads = useData(["data", "downloads"], () => ok(api.GET("/api/v1/data/downloads")), { refetchInterval: 15_000 });
  const nameOf = useSymbols((downloads.data ?? []).map((item) => item.instrument_id));
  return (
    <>
      <Panel title="Downloads">
        <Loaded from={downloads}>{(rows) => (
          <Table caption="Downloads" rows={rows} id={(row) => row.id} empty="Nothing was downloaded yet."
            columns={[
              { head: "Prices", cell: (row) => <><strong>{nameOf(row.instrument_id)}</strong> {row.timeframe}<br /><span className="small">from {row.source}</span></> },
              { head: "Period", cell: (row) => <>{day(row.start)}<br />to {day(row.end)}</> }, { head: "Done until", cell: (row) => day(row.done_until) },
              { head: "State", text: true, cell: (row) => <><strong className={row.state === "failed" ? "loss" : ""}>{STATES[row.state]}</strong>{row.problem ? <><br /><span className="small">{row.problem}</span></> : null}</> },
              { head: "Missing bars", right: true, cell: (row) => number(row.missing, 0) }, { head: "Refused parts", right: true, cell: (row) => number(row.refused, 0) },
              ...(mayAdd ? [{ head: "Change", cell: (row: Download) => <Switch item={row} /> }] : []),
            ]} />
        )}</Loaded>
      </Panel>
      {mayAdd ? <Ask key={symbol} symbol={symbol} /> : null}
    </>
  );
}

function Switch({ item }: { item: Download }) {
  const queries = useQueryClient();
  const runs = item.state === "active";
  const change = useAction(async () => {
    const path = { params: { path: { download_id: item.id } } };
    await ok(runs ? api.POST("/api/v1/data/downloads/{download_id}/stop", path) : api.POST("/api/v1/data/downloads/{download_id}/resume", path));
    await queries.invalidateQueries({ queryKey: ["data"] });
  });
  if (item.state === "done") return "–";
  return <><Button busy={change.busy} onClick={() => { void change.run(); }}>{runs ? "Stop" : "Go on"}</Button>{change.error ? <ProblemNote error={change.error} /> : null}</>;
}

function Ask({ symbol }: { symbol: string }) {
  const queries = useQueryClient();
  const key = useKey();
  const { source } = usePrices();
  const [yesterday] = useState(() => before(1));
  const [data, setData] = useState(() => ({ symbol, source, timeframe: "1d", first: before(3 * 365), last: before(1), accept_reason: "" }));
  const set = (name: keyof typeof data) => (value: string) => { setData({ ...data, [name]: value }); };
  const ask = useAction(async () => {
    const [instrument_id = ""] = await instrumentsOf([data.symbol.trim().toUpperCase()]);
    const body = { source: data.source, instrument_id, timeframe: data.timeframe as Schemas["Timeframe"], start: `${data.first}T00:00:00Z`, end: `${data.last}T23:59:59Z`, accept_reason: data.accept_reason };
    await ok(api.POST("/api/v1/data/downloads", { body, headers: { "Idempotency-Key": key.of(body) } }));
    key.done();
    await queries.invalidateQueries({ queryKey: ["data"] });
  });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    void ask.run();
  };
  return (
    <Panel title="Download prices">
      <form onSubmit={submit}>
        <div className="row">
          <TextField label="Symbol" value={data.symbol} onChange={set("symbol")} required autoComplete="off" maxLength={30} />
          <Select label="Source" value={data.source} choices={SOURCES} onChange={set("source")} />
          <Select label="Bars" value={data.timeframe} choices={TIMEFRAMES} onChange={set("timeframe")} />
          <TextField type="date" label="First day" value={data.first} onChange={set("first")} max={data.last} required />
          <TextField type="date" label="Last day" value={data.last} onChange={set("last")} max={yesterday} required />
          <TextField label="Accept mistakes because" hint="Empty: a part with a serious mistake is refused." value={data.accept_reason} onChange={set("accept_reason")} maxLength={300} />
        </div>
        {ask.error ? <ProblemNote error={ask.error} /> : null}
        <Button type="submit" busy={ask.busy}>Start the download</Button>
      </form>
    </Panel>
  );
}
