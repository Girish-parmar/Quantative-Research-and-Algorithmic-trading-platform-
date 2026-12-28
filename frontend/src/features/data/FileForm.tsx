import { useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";
import { api, ok, Problem, type Schemas } from "../../shared/api";
import { MARKET, number } from "../../shared/format";
import { Select } from "../../shared/inputs";
import { ADJUSTED as CHOICES, TIMEFRAMES } from "../../shared/PriceChoice";
import { Button, Field, Note, Panel, ProblemNote, TextField, useAction } from "../../shared/ui";
import { useKey } from "../../shared/useKey";
import { instrumentsOf } from "../../shared/useSymbols";
import { Findings } from "./Quality";

const DAY = /^\d{4}-\d{2}-\d{2}/;

/** The period goes from the first to the last line of the file. */
function periodOf(text: string): { start: string; end: string } {
  const days = text.split(/\r?\n/).slice(1).map((line) => DAY.exec(line)?.[0]).filter((day) => day !== undefined).sort();
  const [first, last] = [days[0], days.at(-1)];
  if (!first || !last) throw new Problem("FILE", "This file has no line with a date.", "The first value of each line must be a date such as 2024-01-31.");
  return { start: `${first}T00:00:00Z`, end: `${last}T23:59:59Z` };
}

export function FileForm({ symbol }: { symbol: string }) {
  const queries = useQueryClient();
  const key = useKey();
  const [data, setData] = useState({ symbol, timeframe: "1d", adjustment: "raw", time_zone: MARKET, accept_reason: "" });
  const [file, setFile] = useState<File | null>(null);
  const [saved, setSaved] = useState<Schemas["BatchView"] | null>(null);
  const set = (name: keyof typeof data) => (value: string) => { setData({ ...data, [name]: value }); };
  const send = useAction(async () => {
    setSaved(null);
    if (!file) throw new Problem("FILE", "Choose a file first.");
    const text = await file.text();
    const [instrument_id = ""] = await instrumentsOf([data.symbol.trim().toUpperCase()]);
    const body = { instrument_id, text, ...periodOf(text), timeframe: data.timeframe as Schemas["Timeframe"], adjustment: data.adjustment as Schemas["Adjustment"], time_zone: data.time_zone, accept_reason: data.accept_reason };
    setSaved(await ok(api.POST("/api/v1/data/files", { body, headers: { "Idempotency-Key": key.of(body) } })));
    key.done();
    await queries.invalidateQueries({ queryKey: ["data"] });
  });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    void send.run();
  };
  return (
    <Panel title="Use my own file">
      <p>A CSV file with prices of any symbol. To see one, use “Save as CSV” beside stored prices, for example those of DEMO1. Its first line is <code>{data.timeframe === "1d" ? "date" : "time"},open,high,low,close,volume</code>.</p>
      <form onSubmit={submit}>
        <div className="row">
          <Field label="File" hint="It stays on this computer.">{(ids) => <input {...ids} type="file" accept=".csv,text/csv" onChange={(event) => { setFile(event.target.files?.[0] ?? null); }} />}</Field>
          <TextField label="Symbol" value={data.symbol} onChange={set("symbol")} required autoComplete="off" maxLength={30} />
          <Select label="Bars" value={data.timeframe} choices={TIMEFRAMES} onChange={set("timeframe")} />
          <Select label="Already adjusted for" value={data.adjustment} choices={CHOICES} onChange={set("adjustment")} />
          <TextField label="Time zone of the times" hint="That of the stock market." value={data.time_zone} onChange={set("time_zone")} required />
          <TextField label="Accept mistakes because" hint="Empty: a file with a serious mistake is refused." value={data.accept_reason} onChange={set("accept_reason")} maxLength={300} />
        </div>
        {send.error ? <ProblemNote error={send.error} /> : null}
        {saved ? <Note kind="good"><strong>{number(saved.bar_count, 0)} bars are saved. Their source is called “file”.</strong> <Findings batch={saved} /></Note> : null}
        <Button type="submit" busy={send.busy}>Check and save it</Button>
      </form>
    </Panel>
  );
}
