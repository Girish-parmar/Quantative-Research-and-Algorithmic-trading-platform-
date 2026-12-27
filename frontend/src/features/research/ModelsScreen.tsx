import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { Check, NumberField, Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { go, Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useKey } from "../../shared/useKey";
import { instrumentsOf, symbolsIn, useSymbols } from "../../shared/useSymbols";
import { useMay, usePrices } from "../auth/session";
import { words } from "../strategies/blocks";
import { type Method, METHODS } from "./methods";
import { isOpen, JOBS } from "./parts";

type Feature = Schemas["FeatureBody"];

export default function ModelsScreen() {
  const mayLearn = useMay("research");
  const { time } = useDisplay();
  const runs = useData(["research", "runs"], () => ok(api.GET("/api/v1/models/runs")));
  const symbol = useSymbols((runs.data ?? []).flatMap((run) => run.instrument_ids));
  return (
    <Screen title="Models" about="A model learns from past prices and gives a number to a strategy. It is always compared with a dummy that learned nothing. It never trades by itself.">
      <Saved />
      <Panel title="Learning runs">
        <Loaded from={runs}>{(rows) => (
          <Table caption="Learning runs" rows={rows} id={(row) => row.id} empty="No model has learned yet."
            columns={[
              { head: "Asked", cell: (row) => <Link to={`/models/runs/${row.id}`}>{time(row.asked_at)}</Link> }, { head: "Symbols", cell: (row) => row.instrument_ids.map(symbol).join(", ") },
              { head: "Days", cell: (row) => `${row.start} to ${row.end}` }, { head: "Methods", cell: (row) => row.methods.map((name) => METHODS[name]).join(", ") },
              { head: "State", cell: (row) => (isOpen(row.state) ? `${JOBS[row.state]}, ${String(Math.round(row.progress * 100))}%` : JOBS[row.state]) },
            ]} />
        )}</Loaded>
      </Panel>
      {mayLearn ? <Learn /> : null}
    </Screen>
  );
}

function Saved() {
  const mayLearn = useMay("research");
  const { time } = useDisplay();
  const models = useData(["research", "models"], () => ok(api.GET("/api/v1/models")));
  const [reason, setReason] = useState("");
  const retire = useAction(async (id: string) => {
    await ok(api.POST("/api/v1/models/{model_id}/retire", { params: { path: { model_id: id } }, body: { reason } }));
    setReason("");
  });
  return (
    <Panel title="Saved models">
      <Loaded from={models}>{(rows) => (
        <>
          <Table caption="Saved models" rows={rows} id={(row) => row.id} empty="No model was better than the dummy yet, so none was saved. That is the usual result."
            columns={[
              { head: "Model", cell: (row) => <Link to={`/models/runs/${row.run_id}`}>Model {row.number}</Link> }, { head: "Method", cell: (row) => METHODS[row.method] }, { head: "Learned until", cell: (row) => time(row.learned_until) },
              { head: "State", cell: (row) => `${words(row.state)}${row.reason ? `: ${row.reason}` : ""}` },
              ...(mayLearn ? [{ head: "Retire", cell: (row: Schemas["ModelView"]) => (row.state === "retired" ? "–" : <Button disabled={retire.busy || reason.trim() === ""} onClick={() => { void retire.run(row.id); }}>Retire model {row.number}</Button>) }] : []),
            ]} />
          {mayLearn && rows.some((row) => row.state !== "retired") ? <TextField label="Reason for retiring a model" value={reason} onChange={setReason} maxLength={300} /> : null}
          {retire.error ? <ProblemNote error={retire.error} /> : null}
        </>
      )}</Loaded>
    </Panel>
  );
}

const DAY = 86_400_000;
const day = (back: number) => new Date(Date.now() - back * DAY).toISOString().slice(0, 10);
const KINDS = [["return", "Change of the price"], ["historical_volatility", "Historical volatility"], ["implied_volatility", "Implied volatility"], ["days_to_earnings", "Days to earnings"], ["indicator", "Indicator"]] as const;
const START: readonly Feature[] = [1, 5, 20].map((bars) => ({ name: `return_${String(bars)}`, kind: "return", bars, lag: 0, indicator: "", output: "value", parameters: {} }));
const nameOf = (item: Feature) => [item.kind === "indicator" ? item.indicator : item.kind, item.bars, ...(item.lag ? ["lag", item.lag] : [])].join("_");

function Learn() {
  const indicators = useData(["building", "indicators"], () => ok(api.GET("/api/v1/indicators")));
  const [symbols, setSymbols] = useState("");
  const { source } = usePrices();
  const [data, setData] = useState({ start: day(366 + 730), end: day(366), source });
  const [features, setFeatures] = useState(START);
  const [methods, setMethods] = useState<readonly Method[]>(["logistic", "forest", "boosting"]);
  const [bars, setBars] = useState<number | null>(5);
  const [parts, setParts] = useState<number | null>(4);
  const key = useKey();
  const learn = useAction(async () => {
    const instrument_ids = await instrumentsOf(symbolsIn(symbols));
    const body = { instrument_ids, ...data, prices: "split" as const, features: features.map((item) => ({ ...item, name: nameOf(item) })), label: { kind: "direction" as const, bars: bars ?? 0, rise: 0, width: 1 }, methods: [...methods], parts: parts ?? 0, seed: 1, spread: 0.0005 };
    const run = await ok(api.POST("/api/v1/models/runs", { params: { header: { "Idempotency-Key": key.of(body) } }, body }));
    key.done();
    go(`/models/runs/${run.id}`);
  });
  const change = (index: number, part: Partial<Feature>) => { setFeatures(features.map((item, place) => (place === index ? { ...item, ...part } : item))); };
  return (
    <Panel title="Let models learn">
      <div className="row">
        <TextField label="Symbols" hint="Separate them with commas." value={symbols} onChange={setSymbols} autoComplete="off" />
        <TextField type="date" label="First day" value={data.start} onChange={(start) => { setData({ ...data, start }); }} />
        <TextField type="date" label="Last day" hint={`At most ${day(366)}. The last year is kept for final tests.`} max={day(366)} value={data.end} onChange={(end) => { setData({ ...data, end }); }} />
        <TextField label="Source of the prices" value={data.source} onChange={(source) => { setData({ ...data, source }); }} />
        <NumberField label="Will it rise in so many days?" min={1} max={60} step={1} value={bars} onChange={setBars} />
        <NumberField label="Parts of the time" hint="It learns on the past and is asked about the part after it." min={2} max={10} step={1} value={parts} onChange={setParts} />
      </div>
      <fieldset className="plain"><legend>What the model sees</legend>
        {features.map((item, index) => (
          <div className="row" key={index} role="group" aria-label={`Input ${String(index + 1)}`}>
            <Select label="Input" value={item.kind} choices={KINDS} onChange={(kind) => { change(index, { kind: kind as Feature["kind"], indicator: kind === "indicator" ? (indicators.data?.[0]?.name ?? "") : "" }); }} />
            {item.kind === "indicator" ? <Select label="Indicator" value={item.indicator} choices={(indicators.data ?? []).map((one) => [one.name, words(one.name)] as const)} onChange={(indicator) => { change(index, { indicator, output: indicators.data?.find((one) => one.name === indicator)?.outputs[0] ?? "value" }); }} /> : null}
            {item.kind === "return" || item.kind === "historical_volatility" ? <NumberField label="Over days" min={1} max={250} step={1} value={item.bars} onChange={(next) => { change(index, { bars: next ?? 0 }); }} /> : null}
            <Button disabled={features.length === 1} onClick={() => { setFeatures(features.filter((_, place) => place !== index)); }}>Remove input {index + 1}</Button>
          </div>
        ))}
        <Button onClick={() => { setFeatures([...features, { ...(START[0] as Feature), bars: 10 }]); }}>Add an input</Button>
      </fieldset>
      <fieldset className="plain"><legend>Methods to compare with the dummy</legend>
        {(Object.keys(METHODS) as Method[]).filter((name) => name !== "dummy").map((name) => <Check key={name} label={METHODS[name]} checked={methods.includes(name)} onChange={(on) => { setMethods(on ? [...methods, name] : methods.filter((item) => item !== name)); }} />)}
      </fieldset>
      {learn.error ? <ProblemNote error={learn.error} /> : null}
      <Button look="main" busy={learn.busy} disabled={learn.busy || methods.length === 0 || symbols.trim() === "" || !bars || !parts} onClick={() => { void learn.run(); }}>Start learning</Button>
    </Panel>
  );
}
