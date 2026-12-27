import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { money } from "../../shared/format";
import { Loaded } from "../../shared/Loaded";
import { Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useMay } from "../auth/session";
import { useTotals, WithAccount } from "../portfolio/accounts";
import { amount, Attempts } from "../portfolio/Performance";
import { Summary } from "../portfolio/PortfolioScreen";
import { Agreement } from "../portfolio/TotalsPanel";
import { ValueChart } from "../portfolio/ValueChart";
import { useVersionNames } from "../portfolio/versions";
import { valuesText } from "../research/parts";
import { FirstSteps } from "./FirstSteps";

type Deployment = Schemas["DeploymentView"];
type Wanted = Schemas["StageBody"]["stage"];
const STAGES: Record<Deployment["stage"], string> = { running: "Running", paused: "Paused", closing: "Closing", stopped: "Stopped" };

export default function DashboardScreen() {
  return (
    <Screen title="Dashboard" about="What happens now on one account.">
      <FirstSteps />
      <WithAccount>{(account) => <Now key={account.id} id={account.id} />}</WithAccount>
      <Alerts />
    </Screen>
  );
}

function Now({ id }: { id: string }) {
  const totals = useTotals(id);
  return (
    <>
      <Loaded from={totals}>{(found) => <Summary value={found.value}><Agreement totals={found} /></Summary>}</Loaded>
      <Running id={id} />
      <Panel><ValueChart id={id} /></Panel>
    </>
  );
}

function Running({ id }: { id: string }) {
  const { time } = useDisplay();
  const queries = useQueryClient();
  const mayTrade = useMay("trade");
  const [reason, setReason] = useState("");
  const all = useData(["strategies", "deployments", id], () => ok(api.GET("/api/v1/strategies/deployments", { params: { query: { account_id: id } } })));
  const report = useData(["portfolio", "performance", id, ""], () => ok(api.GET("/api/v1/performance/{account_id}", { params: { path: { account_id: id } } })));
  const nameOf = useVersionNames((all.data ?? []).map((item) => item.version_id));
  const move = useAction(async (item: Deployment, stage: Wanted) => {
    await ok(api.POST("/api/v1/strategies/deployments/{deployment_id}/stage", { params: { path: { deployment_id: item.id } }, body: { stage, reason } }));
    setReason("");
    await queries.invalidateQueries({ queryKey: ["strategies"] });
  });
  const part = (item: Deployment) => report.data?.split.parts.find((one) => one.strategy_version_id === item.version_id);
  const step = (item: Deployment, stage: Wanted, words: string) => <Button disabled={move.busy || reason.trim() === ""} aria-label={`${words} ${nameOf(item.version_id)}`} onClick={() => { void move.run(item, stage); }}>{words}</Button>;
  return (
    <Panel title="Strategies on this account">
      <Loaded from={all}>{(rows) => (
        <>
          <Table caption="Strategies on this account" rows={rows} id={(row) => row.id} empty={<>No strategy trades here. <Link to="/strategies">See the strategies</Link>.</>}
            columns={[
              { head: "Strategy", cell: (row) => <><Link to={`/strategies/${row.version_id}`}>{nameOf(row.version_id)}</Link><br /><span className="small">{valuesText(row.values)}</span></> },
              { head: "State", cell: (row) => <><strong>{STAGES[row.stage]}</strong> since {time(row.changed_at)}{row.reason ? <><br /><span className="small">{row.reason}</span></> : null}</> },
              { head: "Money", right: true, cell: (row) => money(row.capital) }, { head: "Costs", right: true, cell: (row) => money(part(row)?.fees ?? "0") }, { head: "Closed trades", right: true, cell: (row) => <Closed account={id} version={row.version_id} /> },
              { head: "Attempts", right: true, cell: (row) => <Attempts id={row.version_id} /> }, { head: "Profit after costs", right: true, cell: (row) => { const own = part(row); return own ? amount(own.total) : money("0"); } },
              ...(mayTrade ? [{ head: "Change", cell: (row: Deployment) => (
                <div className="actions">
                  {row.stage === "running" ? step(row, "paused", "Pause") : row.stage === "paused" ? step(row, "running", "Go on") : null}
                  {row.stage === "running" || row.stage === "paused" ? step(row, "closing", "Close all of it") : null}
                </div>
              ) }] : []),
            ]} />
          {mayTrade && rows.some((row) => row.stage !== "stopped") ? <TextField label="Reason for a change" hint="Pause opens nothing new, but exits go on. Closing sells or buys back everything and then stops." value={reason} onChange={setReason} maxLength={500} /> : null}
          {move.error ? <ProblemNote error={move.error} /> : null}
        </>
      )}</Loaded>
    </Panel>
  );
}

function Closed({ account, version }: { account: string; version: string }) {
  const report = useData(["portfolio", "performance", account, version], () => ok(api.GET("/api/v1/performance/{account_id}", { params: { path: { account_id: account }, query: { strategy_version_id: version } } })));
  return report.data?.trades.trades ?? "…";
}

function Alerts() {
  const { time } = useDisplay();
  const queries = useQueryClient();
  const alerts = useData(["alerts", "open"], () => ok(api.GET("/api/v1/notifications", { params: { query: { open_only: true, limit: 10 } } })));
  const accept = useAction(async (id: string) => {
    await ok(api.POST("/api/v1/notifications/{alert_id}/accept", { params: { path: { alert_id: id } } }));
    await queries.invalidateQueries({ queryKey: ["alerts"] });
  });
  return (
    <Panel title="Open alerts">
      <Loaded from={alerts}>{(rows) => (
        <Table caption="Open alerts" rows={rows} id={(row) => row.id} empty="There is no open alert."
          columns={[
            { head: "Severity", cell: (row) => <strong className={row.severity === "critical" ? "loss" : ""}>{row.severity}</strong> }, { head: "Message", text: true, cell: (row) => <><strong>{row.title}</strong><br />{row.body}<br /><span className="small">{time(row.created_at)}</span></> },
            { head: "Seen", cell: (row) => <Button busy={accept.busy} onClick={() => { void accept.run(row.id); }}>I have seen it</Button> },
          ]} />
      )}</Loaded>
      {accept.error ? <ProblemNote error={accept.error} /> : null}
    </Panel>
  );
}
