import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { Loaded } from "../../shared/Loaded";
import { go, Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useMay } from "../auth/session";
import { Builder } from "./Builder";
import { Deploy } from "./Deploy";
import type { Doc } from "./document";
import { NEXT, type State, STATES, STEPS } from "./states";

type Version = Schemas["VersionView"];

export default function StrategyScreen({ ids: { id = "" } }: { ids: Record<string, string> }) {
  const version = useData(["strategies", "version", id], () => ok(api.GET("/api/v1/strategies/versions/{version_id}", { params: { path: { version_id: id } } })));
  return <Loaded from={version}>{(found) => <OneVersion key={found.id} version={found} />}</Loaded>;
}

function OneVersion({ version }: { version: Version }) {
  const mayBuild = useMay("research");
  const mayTrade = useMay("trade");
  const [same, setSame] = useState(false);
  const saved = (next: Version) => {
    setSame(next.id === version.id);
    if (next.id !== version.id) go(`/strategies/${next.id}`, { saved: true });
  };
  const canRun = version.state === "paper" || version.state === "awaiting_approval";
  return (
    <Screen title={version.name} about={`Version ${String(version.number)}. ${STATES[version.state]}. ${NEXT[version.state]}`}
      actions={<><Link to={`/parameters?version=${version.id}`}>Parameter sets</Link> <Link to={`/research?version=${version.id}`}>Tests</Link></>}>
      {same ? <Note kind="good">Nothing changed, so there is no new version.</Note> : null}
      {canRun && mayTrade ? <Deploy version={version} /> : null}
      <Builder start={version.document as Doc} mayChange={mayBuild} saved={saved} />
      <States version={version} mayTrade={mayTrade} />
      <Versions version={version} />
    </Screen>
  );
}

function Versions({ version }: { version: Version }) {
  const { time } = useDisplay();
  const all = useData(["strategies", "versions", version.strategy_id], () => ok(api.GET("/api/v1/strategies/{strategy_id}/versions", { params: { path: { strategy_id: version.strategy_id } } })));
  return (
    <Panel title="All versions">
      <Loaded from={all}>{(rows) => (
        <Table caption="All versions" rows={[...rows].reverse()} id={(row) => row.id} empty="–"
          columns={[
            { head: "Version", cell: (row) => (row.id === version.id ? <strong>{row.number} (this one)</strong> : <Link to={`/strategies/${row.id}`}>{row.number}</Link>) },
            { head: "State", cell: (row) => STATES[row.state] },
            { head: "Saved", cell: (row) => time(row.created_at) },
            { head: "Fingerprint", cell: (row) => <code>{row.content_hash.slice(0, 12)}</code> },
          ]} />
      )}</Loaded>
    </Panel>
  );
}

function States({ version, mayTrade }: { version: Version; mayTrade: boolean }) {
  const { time } = useDisplay();
  const queries = useQueryClient();
  const [reason, setReason] = useState("");
  const path = { params: { path: { version_id: version.id } } };
  const history = useData(["strategies", "states", version.id], () => ok(api.GET("/api/v1/strategies/versions/{version_id}/states", path)));
  const move = useAction(async (state: State) => {
    await ok(api.POST("/api/v1/strategies/versions/{version_id}/states", { ...path, body: { state, reason } }));
    setReason("");
    await queries.invalidateQueries({ queryKey: ["strategies"] });
  });
  const steps = STEPS[version.state] ?? [];
  return (
    <Panel title="Approval">
      <Loaded from={history}>{(rows) => (
        <Table caption="States of this version" rows={rows} id={(row) => String(row.number)} empty="–"
          columns={[{ head: "When", cell: (row) => time(row.changed_at) }, { head: "State", cell: (row) => STATES[row.state] }, { head: "Reason", cell: (row) => row.reason }]} />
      )}</Loaded>
      {mayTrade && steps.length > 0 ? (
        <>
          <TextField label="Reason for the change" value={reason} onChange={setReason} maxLength={500} />
          <div className="actions">
            {steps.map(([state, words]) => <Button key={state} disabled={move.busy || reason.trim() === ""} onClick={() => { void move.run(state); }}>{words}</Button>)}
          </div>
          {move.error ? <ProblemNote error={move.error} /> : null}
        </>
      ) : null}
    </Panel>
  );
}
