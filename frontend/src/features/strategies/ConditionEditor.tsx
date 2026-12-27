import { createContext, useContext } from "react";
import { NumberField, Select } from "../../shared/inputs";
import { Button, Field } from "../../shared/ui";
import { type Definition, type Indicator, named, OPS, words } from "./blocks";
import { type Comparison, type Condition, type Given, groupOf, type IndicatorUse, isGroup, madeGroup, type MeasureUse, newComparison, newCondition, type Operand } from "./document";

export type Palette = { indicators: Indicator[]; measures: string[]; parameters: string[]; models: { id: string; words: string }[] };
export const PaletteContext = createContext<Palette>({ indicators: [], measures: [], parameters: [], models: [] });

const MOST_LEVELS = 5;
type Edit<T> = { value: T; onChange: (value: T) => void };

export function ConditionEditor({ label, value, onChange, level = 0, remove }: Edit<Condition> & { label: string; level?: number; remove?: () => void }) {
  if (!isGroup(value)) return <Row label={label} value={value} onChange={onChange} remove={remove} extend={level === 0 ? () => { onChange({ all: [value, newComparison()] }); } : undefined} />;
  const { how, parts } = groupOf(value);
  const change = (index: number, part: Condition) => { onChange(madeGroup(how, parts.map((old, place) => (place === index ? part : old)))); };
  return (
    <fieldset className={`conditions ${how}`}>
      <legend>{label}</legend>
      <div className="how">
        <Select label="True when" value={how} choices={[["all", "all of these are true"], ["any", "one of these is true"]]} onChange={(next) => { onChange(madeGroup(next as "all" | "any", parts)); }} />
        {remove ? <Button look="link" onClick={remove}>Remove this group</Button> : null}
      </div>
      {parts.map((part, index) => (
        <ConditionEditor key={index} label={isGroup(part) ? `Group ${String(index + 1)}` : `Condition ${String(index + 1)}`} level={level + 1} value={part}
          onChange={(next) => { change(index, next); }}
          {...(parts.length > 1 ? { remove: () => { onChange(madeGroup(how, parts.filter((_, place) => place !== index))); } } : {})} />
      ))}
      <div className="actions">
        <Button onClick={() => { onChange(madeGroup(how, [...parts, newComparison()])); }}>Add a condition</Button>
        {level + 1 < MOST_LEVELS ? <Button onClick={() => { onChange(madeGroup(how, [...parts, newCondition()])); }}>Add a group</Button> : null}
      </div>
    </fieldset>
  );
}

function Row({ label, value, onChange, remove, extend }: Edit<Comparison> & { label: string; remove?: (() => void) | undefined; extend?: (() => void) | undefined }) {
  const hint = [value.left, value.right].some((side) => isMeasure(side) && side.measure.endsWith("_pct")) ? "5% is written as 0.05." : undefined;
  return (
    <fieldset className="comparison">
      <legend>{label}</legend>
      <OperandEditor label="Value" hint={hint} value={value.left} onChange={(left) => { onChange({ ...value, left }); }} />
      <Select label="Compare" value={value.op} choices={OPS} onChange={(op) => { onChange({ ...value, op }); }} />
      <OperandEditor label="With" hint={hint} value={value.right} onChange={(right) => { onChange({ ...value, right }); }} />
      {remove ? <Button look="link" onClick={remove}>Remove</Button> : null}
      {extend ? <Button onClick={extend}>Add a condition</Button> : null}
    </fieldset>
  );
}

const PRICES = ["open", "high", "low", "close", "volume"];
const isIndicator = (item: Operand): item is IndicatorUse => typeof item === "object" && item !== null && "indicator" in item;
const isMeasure = (item: Operand): item is MeasureUse => typeof item === "object" && item !== null && "measure" in item;

function nameOf(item: Operand): string {
  if (item === null || typeof item === "number") return "number";
  if (typeof item === "string") return `parameter:${item}`;
  if (isIndicator(item)) return `indicator:${item.indicator}`;
  return isMeasure(item) ? `measure:${item.measure}` : `price:${item.price}`;
}

function made(choice: string): Operand {
  const [kind, name = ""] = choice.split(/:(.*)/s);
  if (kind === "number") return null;
  if (kind === "parameter") return name;
  if (kind === "indicator") return { indicator: name };
  return kind === "measure" ? { measure: name } : { price: name };
}

export function OperandEditor({ label, hint, value, onChange }: Edit<Operand> & { label: string; hint?: string | undefined }) {
  const { indicators, measures, parameters } = useContext(PaletteContext);
  const choices = {
    "A number": [["number", "Number"], ...parameters.map((name) => [`parameter:$${name}`, `Parameter ${name}`] as const)] as const,
    Prices: named(PRICES, "price"),
    Indicators: indicators.map((item) => [`indicator:${item.name}`, item.custom ? `${item.title} (own)` : item.title] as const),
    Measures: named(measures, "measure"),
  };
  return (
    <div className="operand">
      <Select label={label} value={nameOf(value)} choices={choices} onChange={(next) => { onChange(made(next)); }} />
      {value === null || typeof value === "number" ? <NumberField label="Number" hint={hint} value={value} onChange={onChange} /> : null}
      {isIndicator(value) ? <IndicatorDetails value={value} onChange={onChange} /> : null}
      {isMeasure(value) ? <MeasureDetails value={value} onChange={onChange} /> : null}
    </div>
  );
}

function IndicatorDetails({ value, onChange }: Edit<IndicatorUse>) {
  const item = useContext(PaletteContext).indicators.find((known) => known.name === value.indicator);
  if (!item) return <p className="small">Version {value.version ?? "unknown"}. This indicator is not in the list.</p>;
  const outputs = item.outputs.map((name) => [name, words(name)] as const);
  return (
    <>
      {(item.definitions as Definition[]).map((definition) => (
        <GivenField key={definition.name} definition={definition} value={value[definition.name] ?? asGiven(definition.default)}
          onChange={(next) => { onChange({ ...value, [definition.name]: next }); }} />
      ))}
      {outputs.length > 1 ? <Select label="Line" value={value.output ?? "value"} choices={outputs} onChange={(output) => { onChange({ ...value, output }); }} /> : null}
      {value.version && value.version !== item.version ? (
        <p className="small">Uses version {value.version}. <Button look="link" onClick={() => { onChange({ ...value, version: item.version }); }}>Use version {item.version}</Button></p>
      ) : null}
    </>
  );
}

const asNumber = (value: string | number | null) => (value === null ? undefined : Number(value));
const asGiven = (value: string | number | boolean): Given => (typeof value === "string" && value.trim() !== "" && Number.isFinite(Number(value)) ? Number(value) : value);

/** One value of an indicator or a sizing method: typed here, or taken from a parameter of the strategy. */
export function GivenField({ definition, value, onChange }: Edit<Given> & { definition: Definition }) {
  const { parameters } = useContext(PaletteContext);
  const label = words(definition.name);
  if (definition.type === "choice") return <Select label={label} value={String(value)} choices={definition.choices.map((item) => [item, words(item)] as const)} onChange={onChange} />;
  if (definition.type === "switch") return <Select label={label} value={String(value)} choices={[["true", "on"], ["false", "off"]]} onChange={(next) => { onChange(next === "true"); }} />;
  const isParameter = typeof value === "string" && value.startsWith("$");
  const from = [["", "typed here"], ...parameters.map((name) => [`$${name}`, `parameter ${name}`] as const)] as const;
  return (
    <div className="given">
      {isParameter ? null : (
        <NumberField label={label} value={typeof value === "number" ? value : null} min={asNumber(definition.min)} max={asNumber(definition.max)} step={asNumber(definition.step)} onChange={onChange} />
      )}
      {parameters.length > 0 || isParameter ? <Select label={isParameter ? label : `${label}: from`} value={isParameter ? value : ""} choices={from} onChange={(next) => { onChange(next === "" ? asGiven(definition.default) : next); }} /> : null}
    </div>
  );
}

function MeasureDetails({ value, onChange }: Edit<MeasureUse>) {
  const { models } = useContext(PaletteContext);
  if (value.measure === "model") {
    return <Select label="Model" value={value.model ?? ""} choices={models.map((item) => [item.id, item.words] as const)} onChange={(model) => { onChange({ ...value, model }); }} />;
  }
  if (value.measure === "rotation") {
    return (
      <Field label="Benchmark" hint="The ID of an instrument, from the screen Instruments.">
        {(ids) => <input {...ids} value={value.benchmark ?? ""} onChange={(event) => { onChange({ ...value, benchmark: event.target.value }); }} />}
      </Field>
    );
  }
  if (value.measure !== "implied_volatility") return null;
  return <Select label="Which number" value={value.field ?? "value"} choices={[["value", "the value"], ["percentile", "its place in the past year (0 to 100)"]]} onChange={(field) => { onChange({ ...value, field }); }} />;
}
