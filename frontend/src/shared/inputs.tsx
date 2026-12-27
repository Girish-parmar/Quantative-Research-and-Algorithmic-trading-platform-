import { type ReactNode, type SelectHTMLAttributes, useState } from "react";
import { Field } from "./ui";

type Base = { label: string; hint?: ReactNode; error?: string | undefined };

export type Choice = readonly [value: string, words: string];
type SelectProps = Base & Omit<SelectHTMLAttributes<HTMLSelectElement>, "onChange" | "value"> & { value: string; choices: readonly Choice[] | Record<string, readonly Choice[]>; onChange: (value: string) => void };

const options = (choices: readonly Choice[]) => choices.map(([value, words]) => <option key={value} value={value}>{words}</option>);

/** Choices can be one list or several lists with a heading. */
export function Select({ label, hint, error, choices, value, onChange, ...rest }: SelectProps) {
  const all = Array.isArray(choices) ? (choices as readonly Choice[]) : Object.values(choices as Record<string, readonly Choice[]>).flat();
  return (
    <Field label={label} hint={hint} error={error}>
      {(ids) => (
        <select {...ids} {...rest} value={value} onChange={(event) => { onChange(event.target.value); }}>
          {all.some(([known]) => known === value) ? null : <option value={value}>{value || "Choose…"}</option>}
          {Array.isArray(choices)
            ? options(choices as readonly Choice[])
            : Object.entries(choices as Record<string, readonly Choice[]>).map(([group, items]) => (items.length ? <optgroup key={group} label={group}>{options(items)}</optgroup> : null))}
        </select>
      )}
    </Field>
  );
}

const written = (value: number | null | undefined) => (value === null || value === undefined ? "" : String(value));
const read = (text: string): number | null => (/^-?(\d+\.?\d*|\.\d+)$/.test(text.trim()) ? Number(text) : null);

type NumberProps = Base & { value: number | null | undefined; onChange: (value: number | null) => void; min?: number | undefined; max?: number | undefined; step?: number | undefined; unit?: string; required?: boolean };

/** What is outside of the range is said beside the field at once. Nothing is corrected silently. */
export function NumberField({ label, hint, error, value, onChange, min, max, step, unit, required = true }: NumberProps) {
  const [text, setText] = useState(written(value));
  const [touched, setTouched] = useState(false);
  if (read(text) !== (value ?? null) && !(text !== "" && value === null)) setText(written(value)); // changed from outside
  const mistake = error ?? (touched ? numberMistake(text, { min, max, step, required }) : undefined);
  return (
    <Field label={label} hint={hint ?? rangeWords(min, max, step, unit)} error={mistake}>
      {(ids) => (
        <input {...ids} inputMode="decimal" autoComplete="off" value={text} onBlur={() => { setTouched(true); }}
          onChange={(event) => { setText(event.target.value); onChange(read(event.target.value)); }} />
      )}
    </Field>
  );
}

function rangeWords(min?: number, max?: number, step?: number, unit?: string): string | undefined {
  const parts = [min === undefined ? "" : `from ${String(min)}`, max === undefined ? "" : `to ${String(max)}`, step === undefined ? "" : `in steps of ${String(step)}`];
  const words = parts.filter(Boolean).join(" ");
  const range = words ? `${words.charAt(0).toUpperCase()}${words.slice(1)}.` : "";
  return [unit ?? "", range].filter(Boolean).join(" ") || undefined;
}

export function numberMistake(text: string, { min, max, step, required = true }: { min?: number | undefined; max?: number | undefined; step?: number | undefined; required?: boolean }): string | undefined {
  if (text.trim() === "") return required ? "A number is needed." : undefined;
  const value = read(text);
  if (value === null) return "This is not a number. Use a point, such as 0.5.";
  const low = min !== undefined && value < min, high = max !== undefined && value > max;
  const steps = step ? (value - (min ?? 0)) / step : 0;
  if (low || high || Math.abs(steps - Math.round(steps)) > 1e-9) return `Use a value ${rangeWords(min, max, step)?.toLowerCase() ?? "in the range."}`;
  return undefined;
}

export function Check({ label, checked, onChange, disabled }: { label: string; checked: boolean; onChange: (checked: boolean) => void; disabled?: boolean }) {
  return (
    <label className="check">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(event) => { onChange(event.target.checked); }} /> {label}
    </label>
  );
}
