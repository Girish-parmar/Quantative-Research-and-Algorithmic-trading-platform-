import { NumberField, Select } from "../../shared/inputs";
import { words } from "../strategies/blocks";
import type { Parameter } from "../strategies/document";
import type { Values } from "./sets";

type Props = { parameters: Record<string, Parameter>; value: Values; onChange: (value: Values) => void };

/** One field for each parameter, with its range. What does not fit is said beside the field. */
export function ValuesEditor({ parameters, value, onChange }: Props) {
  const put = (name: string, next: string | number | boolean) => { onChange({ ...value, [name]: next }); };
  return (
    <div className="row">
      {Object.entries(parameters).map(([name, item]) => {
        const now = value[name];
        if (item.type === "switch") return <Select key={name} label={words(name)} value={String(now)} choices={[["true", "on"], ["false", "off"]]} onChange={(next) => { put(name, next === "true"); }} />;
        if (item.type === "choice") return <Select key={name} label={words(name)} value={String(now)} choices={(item.choices ?? []).map((choice) => [choice, choice] as const)} onChange={(next) => { put(name, next); }} />;
        return (
          <NumberField key={name} label={words(name)} min={item.min ?? undefined} max={item.max ?? undefined} step={item.step ?? undefined} value={now === "" ? null : Number(now)}
            onChange={(next) => { put(name, next === null ? "" : item.type === "decimal" ? String(next) : next); }} />
        );
      })}
    </div>
  );
}
