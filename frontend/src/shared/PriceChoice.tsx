import type { Schemas } from "./api";
import { NumberField, Select } from "./inputs";
import type { Wish } from "./prices";
import { TextField } from "./ui";

export const TIMEFRAMES = [["1m", "1 minute"], ["5m", "5 minutes"], ["15m", "15 minutes"], ["1h", "1 hour"], ["1d", "1 day"]] as const;
export const ADJUSTED = [["raw", "nothing"], ["split", "splits"], ["all", "splits and dividends"]] as const;

/** Which stored prices to use. */
export function PriceChoice({ value, onChange }: { value: Wish; onChange: (value: Wish) => void }) {
  return (
    <>
      <TextField label="Symbol" value={value.symbol} onChange={(symbol) => { onChange({ ...value, symbol }); }} autoComplete="off" />
      <TextField label="Source of the prices" hint="Such as sample, alpaca, ibkr or file." value={value.source} onChange={(source) => { onChange({ ...value, source }); }} />
      <Select label="Bars" value={value.timeframe} choices={TIMEFRAMES} onChange={(timeframe) => { onChange({ ...value, timeframe: timeframe as Schemas["Timeframe"] }); }} />
      <Select label="Adjusted for" value={value.prices} choices={ADJUSTED} onChange={(prices) => { onChange({ ...value, prices: prices as Schemas["Adjustment"] }); }} />
      <NumberField label="Days back" min={1} max={3650} step={1} value={value.days} onChange={(days) => { onChange({ ...value, days: days ?? 0 }); }} />
    </>
  );
}
