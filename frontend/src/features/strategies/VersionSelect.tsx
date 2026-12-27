import { api, ok } from "../../shared/api";
import { Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { Link } from "../../shared/router";
import { useData } from "../../shared/useData";
import { STATES } from "./states";

/** The newest version of each strategy, and the one that is open already. */
export function VersionSelect({ value, onChange }: { value: string; onChange: (id: string) => void }) {
  const all = useData(["strategies"], () => ok(api.GET("/api/v1/strategies")));
  const open = useData(["strategies", "version", value], () => ok(api.GET("/api/v1/strategies/versions/{version_id}", { params: { path: { version_id: value } } })), { enabled: value !== "" });
  return (
    <Loaded from={all}>{(newest) => {
      const items = open.data && !newest.some((item) => item.id === value) ? [open.data, ...newest] : newest;
      if (items.length === 0) return <p>There is no strategy yet. <Link to="/strategies">Build one first</Link>.</p>;
      return <Select label="Strategy" value={value} choices={items.map((item) => [item.id, `${item.name}, version ${String(item.number)} (${STATES[item.state].toLowerCase()})`] as const)} onChange={onChange} />;
    }}</Loaded>
  );
}
