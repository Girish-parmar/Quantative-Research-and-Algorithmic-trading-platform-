import { useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";
import { api, ok, Problem, type Schemas } from "../../shared/api";
import { Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { go, useSearch } from "../../shared/router";
import { Button, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useMay } from "../auth/session";
import { Batches, Live } from "./Quality";
import { Downloads } from "./Downloads";
import { Events } from "./Events";
import { FileForm } from "./FileForm";

export default function DataScreen() {
  const symbol = useSearch().get("symbol") ?? "";
  const mayAdd = useMay("research");
  return (
    <Screen title="Data" about="Which prices are stored, where they came from, and what is wrong with them.">
      <Find key={symbol} symbol={symbol} />
      {symbol ? <Found key={`found ${symbol}`} symbol={symbol} mayAdd={mayAdd} /> : null}
      <Downloads symbol={symbol} mayAdd={mayAdd} />
      {mayAdd ? <FileForm key={`file ${symbol}`} symbol={symbol} /> : null}
      <Events key={`events ${symbol}`} symbol={symbol} mayAdd={mayAdd} />
    </Screen>
  );
}

function Find({ symbol }: { symbol: string }) {
  const [text, setText] = useState(symbol);
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    go(`/data?symbol=${encodeURIComponent(text.trim().toUpperCase())}`);
  };
  return (
    <Panel title="Instrument">
      <form onSubmit={submit} className="row">
        <TextField label="Symbol" value={text} onChange={setText} autoComplete="off" required maxLength={30} />
        <Button type="submit" look="main">Show it</Button>
      </form>
    </Panel>
  );
}

const KINDS = { share: "Share", etf: "Fund (ETF)", option: "Option", future: "Future" } as const;

function Found({ symbol, mayAdd }: { symbol: string; mayAdd: boolean }) {
  const item = useData(["data", "symbol", symbol], () => ok(api.GET("/api/v1/instruments", { params: { query: { symbol } } })));
  if (mayAdd && item.error instanceof Problem && item.error.code === "INPUT_NOT_FOUND") return <AddShare symbol={symbol} />;
  return (
    <Loaded from={item}>{(found) => (
      <>
        <Panel title={found.symbol}>
          <dl className="facts">
            <div><dt>Kind</dt><dd>{KINDS[found.kind]}</dd><dd className="small">{found.exchange}, {found.currency}</dd></div>
            <div><dt>Contract size</dt><dd>{found.multiplier}</dd><dd className="small">Smallest price step {found.tick_size}</dd></div>
            <Live id={found.id} />
          </dl>
        </Panel>
        <Batches id={found.id} />
      </>
    )}</Loaded>
  );
}

const EXCHANGES = [["NYSE", "NYSE"], ["NASDAQ", "Nasdaq"], ["ARCA", "NYSE Arca (many funds)"], ["AMEX", "NYSE American"], ["BATS", "Cboe BZX"]] as const;

function AddShare({ symbol }: { symbol: string }) {
  const queries = useQueryClient();
  const [data, setData] = useState({ kind: "share", exchange: "NYSE", since: "2016-01-01" });
  const set = (name: keyof typeof data) => (value: string) => { setData({ ...data, [name]: value }); };
  const add = useAction(async () => {
    await ok(api.POST("/api/v1/instruments", { body: { symbol, ...data } as Schemas["ShareBody"] }));
    await queries.invalidateQueries({ queryKey: ["data"] });
  });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    void add.run();
  };
  return (
    <Panel title={`Add ${symbol}`}>
      <p><strong>{symbol} is not known yet.</strong> Add it, then download its prices or use your own file. Check the spelling and the exchange, because nobody else does it here.</p>
      <form onSubmit={submit}>
        <div className="row">
          <Select label="Kind of instrument" value={data.kind} choices={[["share", "Share"], ["etf", "Fund (ETF)"]]} onChange={set("kind")} />
          <Select label="Exchange" value={data.exchange} choices={EXCHANGES} onChange={set("exchange")} />
          <TextField type="date" label="Known by this symbol since" hint="Before this day, the symbol may have belonged to another company." value={data.since} onChange={set("since")} required />
        </div>
        {add.error ? <ProblemNote error={add.error} /> : null}
        <Button type="submit" look="main" busy={add.busy}>Add it</Button>
      </form>
    </Panel>
  );
}
