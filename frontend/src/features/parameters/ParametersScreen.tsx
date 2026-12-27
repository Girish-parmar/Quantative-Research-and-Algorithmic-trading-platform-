import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { Loaded } from "../../shared/Loaded";
import { go, Link, useSearch } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useMay } from "../auth/session";
import { VersionSelect } from "../strategies/VersionSelect";
import { definitionsOf, type ParameterSet, parametersOf, usual, useSets, type Values } from "./sets";
import { ValuesEditor } from "./ValuesEditor";

export default function ParametersScreen() {
  const id = useSearch().get("version") ?? "";
  const version = useData(["strategies", "version", id], () => ok(api.GET("/api/v1/strategies/versions/{version_id}", { params: { path: { version_id: id } } })), { enabled: id !== "" });
  return (
    <Screen title="Parameters" about="A set gives every parameter of one strategy version a value. Saving a change makes a new version of the set.">
      <Panel><VersionSelect value={id} onChange={(next) => { go(`/parameters?version=${next}`, { replace: true }); }} /></Panel>
      {id ? <Loaded from={version}>{(found) => <Sets key={found.id} version={found} />}</Loaded> : null}
    </Screen>
  );
}

function Sets({ version }: { version: Schemas["VersionView"] }) {
  const parameters = parametersOf(version.document);
  const queries = useQueryClient();
  const maySave = useMay("research");
  const sets = useSets(version.id);
  const { time } = useDisplay();
  const [name, setName] = useState("");
  const [values, setValues] = useState<Values>(() => usual(parameters));
  const [saved, setSaved] = useState<ParameterSet | null>(null);
  const save = useAction(async () => {
    setSaved(null);
    setSaved(await ok(api.POST("/api/v1/parameters/sets", { body: { strategy_version_id: version.id, name: name.trim(), definitions: definitionsOf(parameters), values } })));
    await queries.invalidateQueries({ queryKey: ["building", "sets"] });
  });
  if (Object.keys(parameters).length === 0) return <Note>This version has no parameters. Add them <Link to={`/strategies/${version.id}`}>in the strategy</Link>.</Note>;
  const open = (item: ParameterSet) => {
    setName(item.name);
    setValues({ ...item.values });
    setSaved(null);
  };
  return (
    <>
      {maySave ? (
        <Panel title="Values">
          <TextField label="Name of the set" value={name} onChange={setName} maxLength={100} />
          <ValuesEditor key={saved?.id ?? name} parameters={parameters} value={values} onChange={setValues} />
          {save.error ? <ProblemNote error={save.error} /> : null}
          {saved ? <Note kind="good">Saved as {saved.name}, version {saved.version}.</Note> : null}
          <Button look="main" busy={save.busy} disabled={save.busy || name.trim() === ""} onClick={() => { void save.run(); }}>Save the set</Button>
        </Panel>
      ) : null}
      <Panel title="Saved sets">
        <Loaded from={sets}>{(rows) => (
          <Table caption="Saved sets" rows={rows} id={(row) => row.id} empty="There is no saved set for this version."
            columns={[
              { head: "Name", cell: (row) => (maySave ? <Button look="link" onClick={() => { open(row); }}>{row.name}</Button> : row.name) },
              { head: "Version", cell: (row) => row.version, right: true },
              { head: "Values", cell: (row) => Object.entries(row.values).map(([key, value]) => `${key} = ${String(value)}`).join(", ") },
              { head: "Saved", cell: (row) => time(row.created_at) },
            ]} />
        )}</Loaded>
      </Panel>
    </>
  );
}
