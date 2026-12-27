import type { ReactNode } from "react";
import { NumberField, Select } from "../../shared/inputs";
import { omit } from "../../shared/omit";
import { Button, TextField } from "../../shared/ui";
import { SIZING } from "./blocks";
import { ConditionEditor, GivenField } from "./ConditionEditor";
import { type Action, type Adjustment, freeName, type Leg, newCondition, type RuleSet, type Sizing } from "./document";

const SIDES = [["buy", "Buy"], ["sell", "Sell"]] as const;
const KINDS = [["share", "Shares or an ETF"], ["future", "Futures"], ["option", "Options"]] as const;
const NAME = "Small letters, digits and _.";

type Edit<T> = { value: T; onChange: (value: T) => void };
const replaced = <T,>(items: T[], index: number, item: T): T[] => items.map((old, place) => (place === index ? item : old));
const without = <T,>(items: T[], index: number): T[] => items.filter((_, place) => place !== index);

export function SetEditor({ value, onChange, mistakes, remove }: Edit<RuleSet> & { mistakes: (place: string) => ReactNode; remove?: (() => void) | undefined }) {
  const adjustments = value.adjustments ?? [];
  const change = (part: Partial<RuleSet>) => { onChange({ ...value, ...part }); };
  const setAdjustments = (next: Adjustment[]) => { change({ adjustments: next }); };
  return (
    <div className="rule-set">
      <div className="row">
        <TextField label="Name of the set" hint={NAME} value={value.id} onChange={(id) => { change({ id }); }} />
        {remove ? <Button look="link" onClick={remove}>Remove this set</Button> : null}
      </div>
      <Part title="1. Entry" about="When to open a position. It acts at the next bar.">
        <ConditionEditor label="Entry conditions" value={value.entry} onChange={(entry) => { change({ entry }); }} />
        {mistakes("entry")}
      </Part>
      <Part title="2. What to trade">
        <Legs value={value.legs} onChange={(legs) => { change({ legs }); }} />
        {mistakes("legs")}
      </Part>
      <Part title="3. How much" about="Your limits still apply. The order can only become smaller.">
        <SizingEditor value={value.sizing} onChange={(sizing) => { change({ sizing }); }} />
        <NumberField label="Stop loss" hint="0.05 closes the position after a loss of 5%. Empty means none." required={false} value={value.stop_loss_pct}
          onChange={(stop) => { onChange(stop === null ? omit(value, "stop_loss_pct") : { ...value, stop_loss_pct: stop }); }} />
        {mistakes("sizing")}
      </Part>
      <Part title="4. Adjustments" about="Changes to an open position, before its exit.">
        {adjustments.map((item, index) => (
          <AdjustmentEditor key={index} value={item} onChange={(next) => { setAdjustments(replaced(adjustments, index, next)); }} remove={() => { setAdjustments(without(adjustments, index)); }} />
        ))}
        <Button onClick={() => { setAdjustments([...adjustments, { id: freeName("change", adjustments.map((item) => item.id)), mode: "once", when: newCondition(), action: { type: "reduce", fraction: 0.5 } }]); }}>Add an adjustment</Button>
        {adjustments.map((item) => mistakes(item.id))}
        {mistakes("adjustments")}
      </Part>
      <Part title="5. Exit" about="When to close the position. The exit is checked before adjustments and entries.">
        <ConditionEditor label="Exit conditions" value={value.exit} onChange={(exit) => { change({ exit }); }} />
        {mistakes("exit")}
      </Part>
    </div>
  );
}

const Part = ({ title, about, children }: { title: string; about?: string; children: ReactNode }) => (
  <section className="part" aria-label={title.replace(/^\d\. /, "")}><h3>{title}</h3>{about ? <p className="small">{about}</p> : null}{children}</section>
);

function Legs({ value, onChange }: Edit<Leg[]>) {
  const options = value[0]?.kind === "option";
  const newOption = (): Leg => ({ kind: "option", side: "buy", right: "call", days_to_expiry: { min: 20, max: 45 }, delta: 0.4, ratio: 1 });
  const setKind = (kind: string) => { onChange([kind === "option" ? newOption() : { kind: kind as "share" | "future", side: value[0]?.side ?? "buy" }]); };
  return (
    <>
      <Select label="Kind" value={value[0]?.kind ?? "share"} choices={KINDS} onChange={setKind} />
      {options ? <p className="small">Options and futures stay blocked until you confirm them in <code>config/risk_limits.toml</code>.</p> : null}
      {value.map((leg, index) => (
        <fieldset key={index} className="row leg">
          <legend>{options ? `Leg ${String(index + 1)}` : "Side"}</legend>
          <Select label="Side" value={leg.side} choices={SIDES} onChange={(side) => { onChange(replaced(value, index, { ...leg, side: side as "buy" | "sell" })); }} />
          {leg.kind === "option" ? <OptionFields value={leg} onChange={(next) => { onChange(replaced(value, index, next)); }} /> : null}
          {options && value.length > 1 ? <Button look="link" onClick={() => { onChange(without(value, index)); }}>Remove the leg</Button> : null}
        </fieldset>
      ))}
      {options && value.length < 4 ? <Button onClick={() => { onChange([...value, newOption()]); }}>Add a leg</Button> : null}
    </>
  );
}

function OptionFields({ value, onChange }: Edit<Extract<Leg, { kind: "option" }>>) {
  const days = value.days_to_expiry;
  return (
    <>
      <Select label="Right" value={value.right} choices={[["call", "Call"], ["put", "Put"]]} onChange={(right) => { onChange({ ...value, right: right as "call" | "put" }); }} />
      <NumberField label="Fewest days to expiry" min={0} max={1000} step={1} value={days.min} onChange={(min) => { onChange({ ...value, days_to_expiry: { ...days, min } }); }} />
      <NumberField label="Most days to expiry" min={0} max={1000} step={1} value={days.max} onChange={(max) => { onChange({ ...value, days_to_expiry: { ...days, max } }); }} />
      <NumberField label="Delta" hint="Without its sign, such as 0.3." min={0} max={1} value={value.delta} onChange={(delta) => { onChange({ ...value, delta }); }} />
      <NumberField label="Ratio" min={1} max={10} step={1} value={value.ratio} onChange={(ratio) => { onChange({ ...value, ratio }); }} />
    </>
  );
}

function SizingEditor({ value, onChange }: Edit<Sizing>) {
  const method = SIZING[value.method];
  const choose = (name: string) => {
    const fields = Object.entries(SIZING[name]?.fields ?? {}).map(([field, { start }]) => [field, start]);
    onChange({ method: name, ...Object.fromEntries(fields) } as Sizing);
  };
  return (
    <div className="row">
      <Select label="Method" value={value.method} hint={method?.hint} choices={Object.entries(SIZING).map(([name, item]) => [name, item.words] as const)} onChange={choose} />
      {Object.entries(method?.fields ?? {}).map(([field, { label, max }]) => (
        <GivenField key={field} definition={{ name: label.toLowerCase(), type: "decimal", default: "0.01", min: 0, max: max ?? null, step: null, choices: [] }} value={value[field] ?? null}
          onChange={(next) => { onChange({ ...value, [field]: next }); }} />
      ))}
    </div>
  );
}

const ACTIONS = [["reduce", "Close a part of it"], ["add", "Add to it"], ["roll", "Roll the options to later ones"]] as const;

function AdjustmentEditor({ value, onChange, remove }: Edit<Adjustment> & { remove: () => void }) {
  const setMode = (mode: string) => {
    const rest = omit(value, "max_times", "minutes_between");
    onChange(mode === "once" ? { ...rest, mode } : { ...rest, mode: "continuous", max_times: 3, minutes_between: 60 });
  };
  const setAction = (type: string) => { onChange({ ...value, action: (type === "roll" ? { type } : { type, fraction: 0.5 }) as Action }); };
  return (
    <fieldset className="adjustment">
      <legend>Adjustment {value.id}</legend>
      <div className="row">
        <TextField label="Name of the adjustment" hint={NAME} value={value.id} onChange={(id) => { onChange({ ...value, id }); }} />
        <Select label="Action" value={value.action.type} choices={ACTIONS} onChange={setAction} />
        {value.action.type === "roll" ? null : (
          <NumberField label="Part of the position" hint="0.5 is one half." min={0} max={1} value={value.action.fraction} onChange={(fraction) => { onChange({ ...value, action: { ...value.action, fraction } as Action }); }} />
        )}
        <Select label="How often" value={value.mode} choices={[["once", "Once for each position"], ["continuous", "Again and again, with limits"]]} onChange={setMode} />
        {value.mode === "continuous" ? (
          <>
            <NumberField label="Most times" min={1} max={20} step={1} value={value.max_times} onChange={(max_times) => { onChange({ ...value, max_times }); }} />
            <NumberField label="Minutes between" min={1} max={100000} step={1} value={value.minutes_between} onChange={(minutes_between) => { onChange({ ...value, minutes_between }); }} />
          </>
        ) : null}
        <Button look="link" onClick={remove}>Remove the adjustment</Button>
      </div>
      <ConditionEditor label="Adjust when" value={value.when} onChange={(when) => { onChange({ ...value, when }); }} />
    </fieldset>
  );
}
