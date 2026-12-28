import { useState } from "react";
import { NumberField, numberMistake, Select } from "../../shared/inputs";
import { Button, TextField } from "../../shared/ui";
import type { Parameter } from "../strategies/document";

const TYPES = [["int", "Whole number"], ["decimal", "Number with a point"], ["choice", "One of a list"], ["switch", "On or off"]] as const;
const START: Record<string, Parameter> = {
  int: { type: "int", default: 20, min: 5, max: 50, step: 1 },
  decimal: { type: "decimal", default: 0.5, min: 0, max: 1, step: 0.1 },
  choice: { type: "choice", default: "a", choices: ["a", "b"] },
  switch: { type: "switch", default: false },
};

type Props = { value: Record<string, Parameter>; onChange: (value: Record<string, Parameter>) => void };

/** The parameters of one strategy. A default outside of its own range is said beside the field. */
export function ParametersEditor({ value, onChange }: Props) {
  const [name, setName] = useState("");
  const entries = Object.entries(value);
  const put = (key: string, item: Parameter) => { onChange({ ...value, [key]: item }); };
  const wrong = name !== "" && !/^[a-z][a-z0-9_]{0,39}$/.test(name) ? "Begin with a small letter. Then small letters, digits and _." : name in value ? "This name is used already." : undefined;
  return (
    <>
      {entries.map(([key, item]) => (
        <fieldset className="row parameter" key={key}>
          <legend>{key}</legend>
          <Select label="Type" value={item.type} choices={TYPES} onChange={(type) => { put(key, START[type] ?? item); }} />
          <DefaultField value={item} onChange={(next) => { put(key, next); }} />
          <Button look="link" onClick={() => { onChange(Object.fromEntries(entries.filter(([other]) => other !== key))); }}>Remove {key}</Button>
        </fieldset>
      ))}
      <div className="row">
        <TextField label="Name of a new parameter" value={name} onChange={setName} error={wrong} autoComplete="off" />
        <Button disabled={name === "" || wrong !== undefined} onClick={() => { put(name, START.int as Parameter); setName(""); }}>Add the parameter</Button>
      </div>
    </>
  );
}

function DefaultField({ value, onChange }: { value: Parameter; onChange: (value: Parameter) => void }) {
  if (value.type === "switch") return <Select label="Usual value" value={String(value.default)} choices={[["true", "on"], ["false", "off"]]} onChange={(next) => { onChange({ ...value, default: next === "true" }); }} />;
  if (value.type === "choice") return <Choices value={value} onChange={onChange} />;
  const whole = value.type === "int" ? { step: 1 } : {};
  const number = typeof value.default === "number" ? value.default : null;
  const range = { min: value.min ?? undefined, max: value.max ?? undefined, step: value.step ?? undefined };
  return (
    <>
      <NumberField label="Usual value" {...range} value={number} error={number === null ? undefined : numberMistake(String(number), range)} onChange={(next) => { onChange({ ...value, default: next }); }} />
      <NumberField label="Smallest" {...whole} value={value.min} hint="" onChange={(min) => { onChange({ ...value, min }); }} />
      <NumberField label="Largest" {...whole} value={value.max} hint="" onChange={(max) => { onChange({ ...value, max }); }} />
      <NumberField label="Step" {...whole} value={value.step} hint="" onChange={(step) => { onChange({ ...value, step }); }} />
    </>
  );
}

function Choices({ value, onChange }: { value: Parameter; onChange: (value: Parameter) => void }) {
  const [text, setText] = useState((value.choices ?? []).join(", "));
  const choices = value.choices ?? [];
  return (
    <>
      <TextField label="List" hint="Separate them with commas." value={text} onChange={(next) => {
        setText(next);
        const found = next.split(",").map((item) => item.trim()).filter(Boolean);
        onChange({ ...value, choices: found, default: found.includes(String(value.default)) ? value.default : (found[0] ?? "") });
      }} />
      <Select label="Usual value" value={String(value.default)} choices={choices.map((item) => [item, item] as const)} onChange={(next) => { onChange({ ...value, default: next }); }} />
    </>
  );
}
