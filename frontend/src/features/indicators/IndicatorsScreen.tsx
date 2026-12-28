import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { Loaded } from "../../shared/Loaded";
import { LineChart } from "../../shared/LineChart";
import { PriceChoice } from "../../shared/PriceChoice";
import { age, type Prices, readPrices, type Wish } from "../../shared/prices";
import { NumberField, Select } from "../../shared/inputs";
import { Button, Field, Note, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useMay, usePrices } from "../auth/session";
import { ParametersEditor } from "../parameters/ParametersEditor";
import { definitionsOf, usual, type Values } from "../parameters/sets";
import { ValuesEditor } from "../parameters/ValuesEditor";
import { type Definition, type Indicator, words } from "../strategies/blocks";
import type { Parameter } from "../strategies/document";

export default function IndicatorsScreen() {
  const all = useData(["building", "indicators"], () => ok(api.GET("/api/v1/indicators")));
  const [name, setName] = useState("");
  const mayResearch = useMay("research"), mayCode = useMay("manage_system");
  return (
    <Screen title="Indicators" about="Look at an indicator on stored prices, or write your own. The value of a bar never uses a later bar.">
      <Loaded from={all}>{(items) => {
        const item = items.find((known) => known.name === name) ?? items[0];
        const choices = { "Built in": items.filter((known) => !known.custom), "Your own": items.filter((known) => known.custom) };
        return (
          <Panel title="Preview">
            <Select label="Indicator" value={item?.name ?? ""} onChange={setName}
              choices={Object.fromEntries(Object.entries(choices).map(([group, known]) => [group, known.map((one) => [one.name, one.title] as const)]))} />
            {item ? <p className="small">Version {item.version}. Needs at most {item.warmup_bars} bars before its first value.</p> : null}
            {item && mayResearch ? <Preview key={`${item.name}/${item.version}`} item={item} /> : null}
          </Panel>
        );
      }}</Loaded>
      {mayResearch ? <OwnFormula saved={setName} /> : null}
      {mayCode ? <OwnCode saved={setName} /> : null}
    </Screen>
  );
}

type Shown = Prices & { preview: Schemas["PreviewView"] };
const START = { symbol: "", timeframe: "1d", days: 365 } as const;

const asParameters = (definitions: Definition[]): Record<string, Parameter> => {
  const plain = (value: string | number | null) => (value === null ? null : Number(value));
  return Object.fromEntries(definitions.map(({ name, min, max, step, ...item }) => [name, { ...item, min: plain(min), max: plain(max), step: plain(step) }]));
};

function Preview({ item }: { item: Indicator }) {
  const parameters = asParameters(item.definitions as Definition[]);
  const usualPrices = usePrices();
  const [wish, setWish] = useState<Wish>({ ...START, ...usualPrices });
  const [values, setValues] = useState<Values>(() => usual(parameters));
  const [shown, setShown] = useState<Shown | null>(null);
  const { time, short } = useDisplay();
  const show = useAction(async () => {
    setShown(null);
    const found = await readPrices(wish);
    const bars = found.bars.bars.map(({ start, open, high, low, close, volume }) => ({ start, open: Number(open), high: Number(high), low: Number(low), close: Number(close), volume: Number(volume) }));
    const preview = await ok(api.POST("/api/v1/indicators/preview", { body: { name: item.name, version: item.version, parameters: values, bars } }));
    setShown({ ...found, preview });
  });
  const newest = shown?.bars.bars.at(-1)?.end ?? null;
  const places = shown?.bars.bars.map((bar) => time(bar.end)) ?? [];
  const axis = shown?.bars.bars.map((bar) => short(bar.end, wish.timeframe !== "1d")) ?? [];
  const about = (lines: readonly (readonly (number | null)[])[]) => ({
    source: shown?.bars.source ?? "", dataTime: newest, delay: age(newest), missing: (shown?.bars.missing ?? 0) + (lines[0]?.filter((value) => value === null).length ?? 0),
  });
  const closes = shown?.bars.bars.map((bar) => Number(bar.close)) ?? [];
  const lines = Object.entries(shown?.preview.values ?? {}).map(([name, line]) => ({ name: words(name), values: line }));
  return (
    <form onSubmit={(event) => { event.preventDefault(); void show.run(); }}>
      <div className="row"><PriceChoice value={wish} onChange={setWish} /></div>
      <ValuesEditor parameters={parameters} value={values} onChange={setValues} />
      <div className="actions"><Button type="submit" look="main" busy={show.busy} disabled={show.busy || wish.symbol.trim() === ""}>Show it</Button></div>
      {show.error ? <ProblemNote error={show.error} /> : null}
      {shown ? (
        <>
          <LineChart title={`${shown.instrument.symbol}: closing price`} placeName="Bar until" places={places} axis={axis} lines={[{ name: "Close", values: closes }]} about={{ ...about([]), missing: shown.bars.missing }} height={180} />
          <LineChart title={item.title} placeName="Bar until" places={places} axis={axis} lines={lines} about={about(lines.map((line) => line.values))} note="The first bars have no value yet. They stay empty." />
        </>
      ) : null}
    </form>
  );
}

function useSaved(saved: (name: string) => void) {
  const queries = useQueryClient();
  const [done, setDone] = useState<Indicator | null>(null);
  const finish = async (item: Indicator) => {
    setDone(item);
    await queries.invalidateQueries({ queryKey: ["building", "indicators"] });
    saved(item.name);
  };
  return { finish, clear: () => { setDone(null); }, note: done ? <Note kind="good">Saved as {done.name}, version {done.version}. Strategies that use an older version keep it.</Note> : null };
}

function OwnFormula({ saved }: { saved: (name: string) => void }) {
  const [name, setName] = useState("");
  const [text, setText] = useState("");
  const [parameters, setParameters] = useState<Record<string, Parameter>>({});
  const { finish, clear, note } = useSaved(saved);
  const save = useAction(async () => {
    clear();
    await finish(await ok(api.POST("/api/v1/indicators/formulas", { body: { name, text, definitions: definitionsOf(parameters) } })));
  });
  return (
    <Panel title="Your own formula">
      <p className="small">Use open, high, low, close, volume, the same names with previous_ in front (the bar before), your parameters, + - * / and brackets, min, max, abs, sqrt, and if(condition, a, b).</p>
      <TextField label="Name of the formula" hint="Small letters, digits and _." value={name} onChange={setName} autoComplete="off" />
      <TextField label="Formula" hint="For example: (close - previous_close) / previous_close" value={text} onChange={setText} maxLength={500} autoComplete="off" spellCheck={false} />
      <ParametersEditor value={parameters} onChange={setParameters} />
      {save.error ? <ProblemNote error={save.error} /> : null}
      {note}
      <Button busy={save.busy} disabled={save.busy || !name || !text} onClick={() => { void save.run(); }}>Save the formula</Button>
    </Panel>
  );
}

const EXAMPLE = `def compute(bars, parameters):
    return {"value": bars.close - bars.open}
`;

function OwnCode({ saved }: { saved: (name: string) => void }) {
  const [name, setName] = useState("");
  const [text, setText] = useState(EXAMPLE);
  const [outputs, setOutputs] = useState("value");
  const [warmup, setWarmup] = useState<number | null>(1);
  const { finish, clear, note } = useSaved(saved);
  const save = useAction(async () => {
    clear();
    const names = outputs.split(",").map((item) => item.trim()).filter(Boolean);
    await finish(await ok(api.POST("/api/v1/indicators/python", { body: { name, text, outputs: names, warmup_bars: warmup ?? 1, definitions: [] } })));
  });
  return (
    <Panel title="Your own Python">
      <p className="small">Only the owner sees this. Paste only code that you understand. It runs in a closed process, without network and files. Code that looks at later bars is refused.</p>
      <TextField label="Name of the code" hint="Small letters, digits and _." value={name} onChange={setName} autoComplete="off" />
      <Field label="Python">{(ids) => <textarea {...ids} className="code" rows={8} spellCheck={false} value={text} onChange={(event) => { setText(event.target.value); }} />}</Field>
      <div className="row">
        <TextField label="Lines" hint="Separate them with commas." value={outputs} onChange={setOutputs} />
        <NumberField label="Bars before the first value" min={1} max={1000} step={1} value={warmup} onChange={setWarmup} />
      </div>
      {save.error ? <ProblemNote error={save.error} /> : null}
      {note}
      <Button busy={save.busy} disabled={save.busy || !name} onClick={() => { void save.run(); }}>Save the code</Button>
    </Panel>
  );
}
