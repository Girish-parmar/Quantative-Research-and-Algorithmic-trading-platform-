import { useQueryClient } from "@tanstack/react-query";
import { api, ok, type Schemas } from "../../shared/api";
import { number } from "../../shared/format";
import { Guarded, useRecentCode } from "../../shared/Guarded";
import { Loaded } from "../../shared/Loaded";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";

export default function OperationsScreen() {
  const enabled = useRecentCode();
  const health = useData(["operations", "health"], () => ok(api.GET("/api/v1/operations/health")), { enabled, refetchInterval: (query) => (query.state.error ? false : 15_000) });
  return (
    <Screen title="Operations" about="If the application is well, and what went wrong.">
      <Guarded title="Health" from={health}>{(now) => <><Health now={now} /><Errors /><Backups /></>}</Guarded>
    </Screen>
  );
}

function Health({ now }: { now: Schemas["HealthView"] }) {
  const { time } = useDisplay();
  return (
    <>
      <Panel title="Health">
        {now.ok ? <Note kind="good"><strong>Everything works.</strong></Note> : <Note kind="bad"><strong>Something does not work.</strong> Look at the lines below.</Note>}
        <Table caption="Parts" showCaption rows={now.items} id={(row) => row.name} empty="" columns={[{ head: "Part", cell: (row) => row.name }, { head: "State", cell: (row) => <State ok={row.ok} good="Works" bad="Does not work" /> }, { head: "Detail", text: true, cell: (row) => row.detail || "–" }]} />
        <Table caption="Programs" showCaption rows={now.processes} id={(row) => row.name} empty="No program has reported yet."
          columns={[{ head: "Program", cell: (row) => row.name }, { head: "State", cell: (row) => <State ok={row.running} good="Runs" bad="Does not run" /> }, { head: "Last sign", cell: (row) => time(row.last_beat_at) }, { head: "Version", cell: (row) => row.version || "–" }]} />
      </Panel>
      <Panel title="Versions">
        <Table caption="Versions" rows={Object.entries(now.versions)} id={([name]) => name} empty="" columns={[{ head: "What", cell: ([name]) => name.replaceAll("_", " ") }, { head: "Version", cell: ([, value]) => <code>{value}</code> }]} />
      </Panel>
    </>
  );
}

const State = ({ ok: well, good, bad }: { ok: boolean; good: string; bad: string }) => <strong className={well ? "" : "loss"}>{well ? good : bad}</strong>;

function Errors() {
  const { time } = useDisplay();
  const errors = useData(["operations", "errors"], () => ok(api.GET("/api/v1/operations/errors")));
  return (
    <Panel title="Errors">
      <Loaded from={errors}>{(rows) => (
        <Table caption="Errors" rows={rows} id={(row) => row.fingerprint} empty="No error was recorded."
          columns={[
            { head: "Last seen", cell: (row) => time(row.last_seen) }, { head: "Severity", cell: (row) => <strong className={row.severity === "critical" ? "loss" : ""}>{row.severity}</strong> }, { head: "Times", right: true, cell: (row) => number(row.count, 0) },
            { head: "What", text: true, cell: (row) => <>{row.message}<br /><span className="small">{row.code} · {row.place}{row.trace_id ? <> · Trace <code>{row.trace_id}</code></> : null}<br />First seen {time(row.first_seen)}</span></> },
          ]} />
      )}</Loaded>
    </Panel>
  );
}

function Backups() {
  const { time } = useDisplay();
  const queries = useQueryClient();
  const backups = useData(["operations", "backups"], () => ok(api.GET("/api/v1/operations/backups")));
  const make = useAction(async () => {
    await ok(api.POST("/api/v1/operations/backups"));
    await queries.invalidateQueries({ queryKey: ["operations"] });
  });
  return (
    <Panel title="Backups" side={<Button busy={make.busy} onClick={() => { void make.run(); }}>Make one now</Button>}>
      <p>A backup is made every day. Copy it to another place too, because it lies on this computer. Your own price files are not in it.</p>
      {make.error ? <ProblemNote error={make.error} /> : null}
      <Loaded from={backups}>{(rows) => (
        <Table caption="Backups" rows={rows} id={(row) => row.id} empty="There is no backup yet."
          columns={[{ head: "Made", cell: (row) => time(row.created_at) }, { head: "File", text: true, cell: (row) => <><code>{row.file}</code><br /><span className="small">Fingerprint {row.sha256.slice(0, 16)}…</span></> }, { head: "Rows", right: true, cell: (row) => number(row.rows, 0) }, { head: "Megabytes", right: true, cell: (row) => number(row.size / 1e6, 2) }]} />
      )}</Loaded>
    </Panel>
  );
}
