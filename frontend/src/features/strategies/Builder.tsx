import { type ReactNode, useMemo, useState } from "react";
import { api, ok, Problem, type Schemas } from "../../shared/api";
import { NumberField, Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { ADJUSTED, TIMEFRAMES } from "../../shared/PriceChoice";
import { omit } from "../../shared/omit";
import { useUnsaved } from "../../shared/router";
import { Button, Note, Panel, ProblemNote, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { ParametersEditor } from "../parameters/ParametersEditor";
import { useBlocks } from "./blocks";
import { ConditionEditor, PaletteContext } from "./ConditionEditor";
import { type Doc, type EventRule, type Execution, freeName, newCondition, newSet } from "./document";
import { SetEditor } from "./SetEditor";

type Version = Schemas["VersionView"];

const EVENTS = [["earnings", "Earnings"], ["ex_dividend", "Ex-dividend day"], ["split", "Split"], ["central_bank", "Central bank meeting"], ["inflation", "Inflation numbers"], ["jobs", "Jobs numbers"]] as const;
const METHODS = [["limit", "One limit order"], ["limit_chase", "Limit order that follows the price"], ["twap", "Equal parts over time"], ["vwap", "Parts by the usual volume"], ["tranches", "Several parts, one after the other"]] as const;

/** The server names each mistake with its place, such as "main.entry: …; sets.0.legs: …". */
function placed(error: unknown): { place: string; text: string }[] {
  if (!(error instanceof Problem) || !error.code.startsWith("INPUT")) return [];
  return error.message.split("; ").map((item) => {
    const cut = /^([a-z0-9_.]+): (.*)$/s.exec(item);
    return { place: cut?.[1] ?? "", text: cut?.[2] ?? item };
  });
}

export function Builder({ start, mayChange, saved }: { start: Doc; mayChange: boolean; saved: (version: Version) => void }) {
  const [doc, setDoc] = useState(start);
  const blocks = useBlocks();
  const models = useData(["research", "models"], () => ok(api.GET("/api/v1/models")));
  const changed = JSON.stringify(doc) !== JSON.stringify(start);
  useUnsaved(changed);
  const [fine, setFine] = useState(false);
  const check = useAction(async () => {
    await ok(api.POST("/api/v1/strategies/check", { body: doc }));
    setFine(true);
  });
  const save = useAction(async () => { saved(await ok(api.POST("/api/v1/strategies", { body: doc }))); });
  const error = save.error ?? check.error;
  const mistakes = placed(error);

  const change = (part: Partial<Doc>) => {
    setFine(false);
    setDoc((old) => ({ ...old, ...part }));
  };
  const mistakesAt = (index: number, id: string) => (place: string): ReactNode => {
    const found = mistakes.filter((item) => item.place === `${id}.${place}` || item.place.startsWith(`sets.${String(index)}.${place}`));
    return found.length ? <p className="mistake" key={place}>{found.map((item) => item.text).join(" ")}</p> : null;
  };
  const parameters = doc.parameters ?? {};
  const names = Object.keys(parameters).join(" ");
  const palette = useMemo(() => ({
    indicators: blocks.indicators.data ?? [],
    measures: blocks.measures.data ? [...blocks.measures.data.general, ...blocks.measures.data.position, ...blocks.measures.data.strategy] : [],
    parameters: names ? names.split(" ") : [],
    models: (models.data ?? []).map((item) => ({ id: item.id, words: `Model ${String(item.number)} (${item.method}, ${item.state})` })),
  }), [blocks.indicators.data, blocks.measures.data, names, models.data]);

  return (
    <Loaded from={blocks.indicators}>{() => (
      <PaletteContext value={palette}>
        <fieldset className="plain" disabled={!mayChange}>
          <Panel title="What it is">
            <div className="row">
              <TextField label="Name of the strategy" value={doc.name} onChange={(name) => { change({ name }); }} maxLength={100} />
              <SymbolsField value={doc.universe} onChange={(universe) => { change({ universe }); }} />
              <Select label="Bars" value={doc.timeframe} choices={TIMEFRAMES} onChange={(timeframe) => { change({ timeframe }); }} />
              <TextField label="Source of the prices" hint="Such as alpaca, ibkr or file." value={doc.data?.source ?? "alpaca"} onChange={(source) => { change({ data: { prices: "raw", ...doc.data, source } }); }} />
              <Select label="Adjusted for" value={doc.data?.prices ?? "raw"} choices={ADJUSTED} onChange={(prices) => { change({ data: { source: "alpaca", ...doc.data, prices } }); }} />
            </div>
          </Panel>
          <Panel title="Parameters">
            <p className="small">Numbers that you may change or search later. Use them in conditions, indicators and sizing.</p>
            <ParametersEditor value={parameters} onChange={(next) => { change({ parameters: next }); }} />
            {mistakes.filter((item) => item.place.startsWith("parameters")).map((item) => <p key={item.text} className="mistake">{item.text}</p>)}
          </Panel>
          {doc.sets.map((item, index) => (
            <Panel key={index} title={`Rules: ${item.id || "no name"}`}>
              <SetEditor value={item} mistakes={mistakesAt(index, item.id)} onChange={(next) => { change({ sets: doc.sets.map((old, place) => (place === index ? next : old)) }); }}
                remove={doc.sets.length > 1 ? () => { change({ sets: doc.sets.filter((_, place) => place !== index) }); } : undefined} />
            </Panel>
          ))}
          <p className="actions"><Button onClick={() => { change({ sets: [...doc.sets, newSet(freeName("set", doc.sets.map((item) => item.id)))] }); }}>Add another set of rules</Button></p>
          <Panel title="For the whole strategy">
            {doc.universal_exit ? (
              <>
                <ConditionEditor label="Close everything when" value={doc.universal_exit} onChange={(universal_exit) => { change({ universal_exit }); }} />
                <Button look="link" onClick={() => { setFine(false); setDoc(omit(doc, "universal_exit")); }}>Remove this exit</Button>
              </>
            ) : <Button onClick={() => { change({ universal_exit: newCondition() }); }}>Add an exit for everything</Button>}
            <Events value={doc.events ?? []} onChange={(events) => { change({ events }); }} />
            <ExecutionEditor value={doc.execution ?? { method: "limit" }} onChange={(execution) => { change({ execution }); }} />
            <div className="row">
              <NumberField label="Most entries in a day" min={1} max={100} step={1} value={doc.limits?.max_entries_per_day ?? 1} onChange={(max_entries_per_day) => { change({ limits: { on_order_error: "pause", ...doc.limits, max_entries_per_day } }); }} />
              <Select label="After an error with an order" value={doc.limits?.on_order_error ?? "pause"} choices={[["pause", "stop new entries"], ["exit_and_pause", "close the position and stop"]]} onChange={(on_order_error) => { change({ limits: { max_entries_per_day: 1, ...doc.limits, on_order_error } }); }} />
            </div>
          </Panel>
        </fieldset>
        {mayChange ? (
          <div className="save-bar">
            {error ? <ProblemNote error={error} /> : null}
            {fine ? <Note kind="good">No mistakes were found. This says nothing about profit.</Note> : null}
            <div className="actions">
              <Button look="main" busy={save.busy} onClick={() => { check.clear(); void save.run(); }}>Save as a new version</Button>
              <Button busy={check.busy} onClick={() => { save.clear(); setFine(false); void check.run(); }}>Only check it</Button>
              <span className="small">{changed ? "There are changes that are not saved." : "Nothing changed since it was saved."}</span>
            </div>
          </div>
        ) : null}
      </PaletteContext>
    )}</Loaded>
  );
}

function SymbolsField({ value, onChange }: { value: string[]; onChange: (value: string[]) => void }) {
  const [text, setText] = useState(value.join(", "));
  return (
    <TextField label="Symbols" hint="Separate them with commas, such as SPY, QQQ." value={text} autoComplete="off" onBlur={() => { setText(value.join(", ")); }}
      onChange={(next) => { setText(next); onChange(next.toUpperCase().split(/[\s,;]+/).filter(Boolean)); }} />
  );
}

function Events({ value, onChange }: { value: EventRule[]; onChange: (value: EventRule[]) => void }) {
  const change = (index: number, part: Partial<EventRule>) => { onChange(value.map((old, place) => (place === index ? { ...old, ...part } : old))); };
  return (
    <section className="part" aria-label="Events">
      <h3>Events</h3>
      {value.map((item, index) => (
        <div className="row" key={index}>
          <Select label="Before" value={item.type} choices={EVENTS} onChange={(type) => { change(index, { type }); }} />
          <NumberField label="Days before" min={0} max={30} step={1} value={item.days} onChange={(days) => { change(index, { days }); }} />
          <Select label="Do this" value={item.action} choices={[["block_entries", "open nothing new"], ["exit_before", "close the position"]]} onChange={(action) => { change(index, { action }); }} />
          <Button look="link" onClick={() => { onChange(value.filter((_, place) => place !== index)); }}>Remove the event</Button>
        </div>
      ))}
      <Button onClick={() => { onChange([...value, { type: "earnings", action: "block_entries", days: 2 }]); }}>Add an event</Button>
    </section>
  );
}

function ExecutionEditor({ value, onChange }: { value: Execution; onChange: (value: Execution) => void }) {
  const inTime = value.method === "twap" || value.method === "vwap";
  const choose = (method: string) => {
    const parts = method === "limit" || method === "limit_chase" ? {} : { slices: 4 };
    onChange({ ...omit(value, "slices", "duration_minutes", "price_limit_pct"), method, ...parts, ...(method === "twap" || method === "vwap" ? { duration_minutes: 30 } : {}) });
  };
  return (
    <section className="part" aria-label="Orders">
      <h3>Orders</h3>
      <div className="row">
        <Select label="How to enter" value={value.method} choices={METHODS} onChange={choose} />
        <NumberField label="New prices for one order" min={0} max={20} step={1} value={value.max_revisions ?? 0} onChange={(max_revisions) => { onChange({ ...value, max_revisions }); }} />
        <NumberField label="Seconds between them" min={1} max={600} step={1} value={value.seconds_between ?? 5} onChange={(seconds_between) => { onChange({ ...value, seconds_between }); }} />
        {value.slices === undefined ? null : <NumberField label="Parts" min={2} max={50} step={1} value={value.slices} onChange={(slices) => { onChange({ ...value, slices }); }} />}
        {inTime ? <NumberField label="Minutes in total" min={1} max={390} step={1} value={value.duration_minutes} onChange={(duration_minutes) => { onChange({ ...value, duration_minutes }); }} /> : null}
      </div>
    </section>
  );
}
