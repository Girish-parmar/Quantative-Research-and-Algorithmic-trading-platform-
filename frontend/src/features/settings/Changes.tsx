import { api, ok, type Schemas } from "../../shared/api";
import { useRecentCode } from "../../shared/Guarded";
import { Loaded } from "../../shared/Loaded";
import { Table } from "../../shared/Table";
import { Panel } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { usePerson } from "../auth/session";

type Line = Schemas["AuditLine"];

/** Every change is written down when it begins and when it ends. The end is enough, if there is one. */
function ended(lines: readonly Line[]): Line[] {
  const finished = new Set(lines.filter((line) => line.outcome !== "started").map((line) => `${line.trace_id ?? ""} ${line.action}`));
  return lines.filter((line) => line.outcome !== "started" || !finished.has(`${line.trace_id ?? ""} ${line.action}`));
}

function answer({ outcome }: Line): string {
  if (outcome === "started") return "Began. No end is known.";
  if (outcome === "done" || /^[23]\d\d$/.test(outcome)) return "Done";
  return /^5\d\d$/.test(outcome) ? `Failed (${outcome})` : `Refused (${outcome})`;
}

export function Changes() {
  const { time } = useDisplay();
  const me = usePerson();
  const people = useData(["people"], () => ok(api.GET("/api/v1/users")), { enabled: useRecentCode() }).data ?? []; // the names need a recent code
  const lines = useData(["people", "changes"], () => ok(api.GET("/api/v1/audit")), { refetchInterval: 30_000 });
  const nameOf = (id: string | null) => (id === null ? "Nobody signed in" : id === me.user_id ? "You" : (people.find((person) => person.user_id === id)?.name ?? "Another person"));
  return (
    <Panel title="Who changed what">
      <p className="small">The newest 100 lines. Nobody can change or delete them here.</p>
      <Loaded from={lines}>{(all) => (
        <Table caption="Who changed what" rows={ended(all).map((line, place) => ({ ...line, place }))} id={(row) => String(row.place)} empty="Nothing was changed yet."
          columns={[
            { head: "Time", cell: (row) => time(row.at) }, { head: "Who", cell: (row) => <strong>{nameOf(row.user_id)}</strong> },
            { head: "What", text: true, cell: (row) => <code>{row.action.replace("/api/v1", "")}</code> }, { head: "Answer", cell: (row) => <span className={answer(row) === "Done" ? "" : "loss"}>{answer(row)}</span> },
            { head: "From", cell: (row) => row.address ?? "This computer" },
          ]} />
      )}</Loaded>
    </Panel>
  );
}
