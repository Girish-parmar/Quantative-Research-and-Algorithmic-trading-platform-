import { api, ok } from "../../shared/api";
import { money } from "../../shared/format";
import { LineChart } from "../../shared/LineChart";
import { Loaded } from "../../shared/Loaded";
import { age } from "../../shared/prices";
import { useData } from "../../shared/useData";

const exact = (value: string | null) => (value === null ? null : Number(value));

/** The saved value of every trading day. A day whose prices were not known stays empty. */
export function ValueChart({ id }: { id: string }) {
  const days = useData(["portfolio", "days", id], () => ok(api.GET("/api/v1/performance/{account_id}/days", { params: { path: { account_id: id } } })));
  return (
    <Loaded from={days}>{(rows) => {
      const newest = rows.findLast((row) => row.at !== null)?.at ?? null;
      return (
        <LineChart title="Value of the account" placeName="Day" places={rows.map((row) => row.day)} show={(value) => money(value, 0)}
          lines={[{ name: "Value", values: rows.map((row) => exact(row.equity)) }, { name: "Paid in", values: rows.map((row) => exact(row.deposits)) }]}
          about={{ source: "ledger and closing prices", dataTime: newest, delay: age(newest), missing: rows.filter((row) => row.equity === null).length }} note="Saved once after each trading day." />
      );
    }}</Loaded>
  );
}
