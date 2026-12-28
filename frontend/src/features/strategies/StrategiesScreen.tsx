import { api, ok } from "../../shared/api";
import { Loaded } from "../../shared/Loaded";
import { go, Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Panel, Screen } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useMay } from "../auth/session";
import { STATES } from "./states";

export default function StrategiesScreen() {
  const all = useData(["strategies"], () => ok(api.GET("/api/v1/strategies")));
  const mayBuild = useMay("research");
  const { time } = useDisplay();
  return (
    <Screen title="Strategies" about="A change is always a new version. The versions before it stay as they are."
      actions={mayBuild ? <Button look="main" onClick={() => { go("/strategies/new"); }}>New strategy</Button> : null}>
      <Panel>
        <Loaded from={all}>{(rows) => (
          <Table caption="Strategies" rows={rows} id={(row) => row.id} empty="There is no strategy yet."
            columns={[
              { head: "Name", cell: (row) => <Link to={`/strategies/${row.id}`}>{row.name}</Link> },
              { head: "Newest version", cell: (row) => row.number, right: true },
              { head: "State", cell: (row) => STATES[row.state] },
              { head: "Symbols", cell: (row) => (row.document.universe as string[]).join(", ") },
              { head: "Saved", cell: (row) => time(row.created_at) },
            ]} />
        )}</Loaded>
      </Panel>
    </Screen>
  );
}
