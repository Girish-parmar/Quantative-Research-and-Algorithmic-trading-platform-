import { useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { moment } from "../../shared/format";
import { Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { go } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Panel, ProblemNote, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useKey } from "../../shared/useKey";
import { instrumentsOf, useSymbols } from "../../shared/useSymbols";

type Kind = Schemas["EventKind"];
type Event = Schemas["EventsView"]["events"][number];
const KINDS: Record<Kind, string> = {
  earnings: "Company results", ex_dividend: "Dividend day", split: "Split", expiry: "Expiry", central_bank: "Central bank", inflation: "Inflation report", jobs: "Jobs report",
  halt: "Trading halt", short_sale: "Short sale stop", broker: "Stop by the broker",
};
const DAY = 86_400_000;

export function Events({ symbol, mayAdd }: { symbol: string; mayAdd: boolean }) {
  const { time } = useDisplay();
  const [today] = useState(() => new Date().toISOString().slice(0, 10));
  const events = useData(["data", "events", today, symbol], async () => {
    // An unknown symbol says so above. Here the events of the whole market remain.
    const instrument_id = symbol ? (await instrumentsOf([symbol]).catch(() => []))[0] : undefined;
    const query = { start: `${today}T00:00:00Z`, end: new Date(Date.parse(today) + 60 * DAY).toISOString(), ...(instrument_id ? { instrument_id } : {}) };
    return ok(api.GET("/api/v1/events", { params: { query } }));
  });
  const nameOf = useSymbols((events.data?.events ?? []).flatMap((item) => item.instrument_id ?? []));
  return (
    <>
      <Panel title="Events of the next 60 days">
        <p>{symbol ? `Of ${symbol} and of the whole market.` : "Of the whole market. Choose a symbol above to see its own events too."}</p>
        <Loaded from={events}>{({ events: rows }) => (
          <Table caption="Events of the next 60 days" rows={rows.filter((row) => !row.cancelled)} id={(row) => row.key} empty="No event is known. That does not mean that there is none."
            columns={[
              { head: "Begins", cell: (row) => time(row.starts_at) }, { head: "Ends", cell: (row) => time(row.ends_at) }, { head: "Of", cell: (row) => (row.instrument_id ? nameOf(row.instrument_id) : "The whole market") },
              { head: "Event", text: true, cell: (row) => <><strong>{KINDS[row.kind]}</strong><br />{row.title}<br /><span className="small">Source: {row.source}. Known since {time(row.available_at)}</span></> },
              ...(mayAdd ? [{ head: "Change", cell: (row: Event) => <CallOff id={row.key} /> }] : []),
            ]} />
        )}</Loaded>
      </Panel>
      {mayAdd ? <Add symbol={symbol} /> : null}
    </>
  );
}

function CallOff({ id }: { id: string }) {
  const queries = useQueryClient();
  const cancel = useAction(async () => {
    await ok(api.POST("/api/v1/events/{event_id}/revisions", { params: { path: { event_id: id } }, body: { available_at: new Date().toISOString(), source: "by hand", cancelled: true } }));
    await queries.invalidateQueries({ queryKey: ["data"] });
  });
  return <><Button busy={cancel.busy} onClick={() => { void cancel.run(); }}>Call it off</Button>{cancel.error ? <ProblemNote error={cancel.error} /> : null}</>;
}

function Add({ symbol }: { symbol: string }) {
  const { zone } = useDisplay();
  const queries = useQueryClient();
  const key = useKey();
  const empty = { kind: "earnings", symbol, begins: "", ends: "", source: "", title: "" };
  const [data, setData] = useState(empty);
  const set = (name: keyof typeof data) => (value: string) => { setData({ ...data, [name]: value }); };
  const add = useAction(async () => {
    const name = data.symbol.trim().toUpperCase();
    const [instrument_id = null] = name ? await instrumentsOf([name]) : [];
    const wish = { kind: data.kind as Kind, instrument_id, starts_at: moment(zone, data.begins), ends_at: data.ends ? moment(zone, data.ends) : null, source: data.source, title: data.title };
    await ok(api.POST("/api/v1/events", { body: { ...wish, available_at: new Date().toISOString() }, headers: { "Idempotency-Key": key.of(wish) } }));
    key.done();
    setData(empty);
    await queries.invalidateQueries({ queryKey: ["data"] });
    if (name && name !== symbol) go(`/data?symbol=${encodeURIComponent(name)}`); // where it can be seen
  });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    void add.run();
  };
  return (
    <Panel title="Add an event by hand">
      <p>It counts from now on. Tests of older days do not see it, because nobody knew it then.</p>
      <form onSubmit={submit}>
        <div className="row">
          <Select label="Kind" value={data.kind} choices={Object.entries(KINDS)} onChange={set("kind")} />
          <TextField label="Symbol" hint="Empty for the whole market." value={data.symbol} onChange={set("symbol")} autoComplete="off" maxLength={30} />
          <TextField type="datetime-local" label="Begins" hint={`Time in ${zone}.`} value={data.begins} onChange={set("begins")} required />
          <TextField type="datetime-local" label="Ends" hint="Can stay empty." value={data.ends} onChange={set("ends")} min={data.begins} />
          <TextField label="What it is" value={data.title} onChange={set("title")} required maxLength={300} />
          <TextField label="Where you read it" value={data.source} onChange={set("source")} required maxLength={300} />
        </div>
        {add.error ? <ProblemNote error={add.error} /> : null}
        <Button type="submit" busy={add.busy}>Add it</Button>
      </form>
    </Panel>
  );
}
