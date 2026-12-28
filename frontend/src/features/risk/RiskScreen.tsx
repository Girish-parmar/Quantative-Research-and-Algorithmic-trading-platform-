import { api, ok, type Schemas } from "../../shared/api";
import { number, percent } from "../../shared/format";
import { Loaded } from "../../shared/Loaded";
import { Mode } from "../../shared/Mode";
import { Table } from "../../shared/Table";
import { Note, Panel, Screen } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useSymbols } from "../../shared/useSymbols";
import { SIDES } from "../orders/words";
import { WithAccount } from "../portfolio/accounts";
import { useVersionNames } from "../portfolio/versions";
import { OUTCOMES, RULES } from "./words";

type Use = Schemas["UseView"];

export default function RiskScreen() {
  return (
    <Screen title="Risk" about="Every order must pass these limits. They cannot be changed on a screen.">
      <WithAccount>{(account) => <><Usage key={account.id} id={account.id} /><Decisions id={account.id} /></>}</WithAccount>
      <Limits />
    </Screen>
  );
}

function Usage({ id }: { id: string }) {
  const { time } = useDisplay();
  const usage = useData(["risk", "usage", id], () => ok(api.GET("/api/v1/risk/usage/{account_id}", { params: { path: { account_id: id } } })), { refetchInterval: 15_000 });
  return (
    <Loaded from={usage}>{(now) => (
      <Panel title="Limits now" side={<p className="small">As of {time(now.as_of)}</p>}>
        {now.blocked.length > 0
          ? <Note kind="warn"><strong>Nothing new can begin now.</strong> Exits still work. <ul className="notes">{now.blocked.map((reason) => <li key={reason}>{reason}</li>)}</ul></Note>
          : <Note kind="good">New positions may begin, inside of these limits.</Note>}
        <Table caption="How much of each limit is used" rows={now.uses} id={(row) => row.rule} empty=""
          columns={[
            { head: "Limit", cell: (row) => RULES[row.rule] ?? row.rule }, { head: "Used", right: true, cell: (row) => (row.used === null ? "missing" : show(row, row.used)) },
            { head: "Most", right: true, cell: (row) => show(row, row.limit) }, { head: "Part of the limit", cell: (row) => <Part use={row} /> },
          ]} />
        <p className="small">In parts of the account value. Entries that are not filled yet count as if they were.</p>
      </Panel>
    )}</Loaded>
  );
}

const show = (use: Use, value: string) => (use.is_count ? number(value, 0) : percent(value));

function Part({ use }: { use: Use }) {
  if (use.used === null) return "Not known without a fresh price. Until then risk refuses new positions.";
  const part = Number(use.used) / Number(use.limit);
  return <span className="part"><meter min={0} max={1} value={Math.min(part, 1)} aria-label={`${RULES[use.rule] ?? use.rule}, part of the limit`} />{part >= 1 ? <strong className="loss">Reached</strong> : percent(part, 0)}</span>;
}

function Decisions({ id }: { id: string }) {
  const { time } = useDisplay();
  const decisions = useData(["risk", "decisions", id], () => ok(api.GET("/api/v1/risk/decisions", { params: { query: { account_id: id, limit: 500 } } })));
  const symbol = useSymbols((decisions.data ?? []).flatMap((item) => item.legs.map((leg) => leg.instrument_id)));
  const nameOf = useVersionNames((decisions.data ?? []).map((item) => item.strategy_version_id));
  return (
    <Panel title="Refused or made smaller">
      <Loaded from={decisions}>{(all) => (
        <Table caption="Refused or made smaller" rows={all.filter((item) => item.outcome !== "allow")} id={(row) => row.id} empty="Risk has refused nothing yet."
          columns={[
            { head: "Time", cell: (row) => time(row.decided_at) }, { head: "Money", cell: (row) => <Mode mode={row.mode} /> },
            { head: "Order", cell: (row) => row.legs.map((leg) => `${SIDES[leg.side]} ${number(leg.quantity, 8)} ${symbol(leg.instrument_id)}`).join(", ") }, { head: "Strategy", cell: (row) => nameOf(row.strategy_version_id) },
            { head: "Answer", cell: (row) => <strong className={row.outcome === "refuse" ? "loss" : ""}>{OUTCOMES[row.outcome]}</strong> },
            { head: "Reasons", text: true, cell: (row) => row.rules.filter((rule) => rule.reason).map((rule) => rule.reason).join(" ") || "–" },
          ]} />
      )}</Loaded>
    </Panel>
  );
}

const ORDER: Record<keyof Schemas["OrderLimits"], string> = {
  max_order_value: "Size of one order", max_loss_per_trade: "Loss of one trade", max_price_distance: "Distance of the limit price from the market", max_price_age_seconds: "Age of a price in seconds",
  max_share_of_daily_volume: "Part of the daily volume", max_option_spread: "Distance between bid and ask of an option",
};

function Limits() {
  const limits = useData(["risk", "limits"], () => ok(api.GET("/api/v1/risk/limits")));
  return (
    <Panel title="Other limits">
      <Loaded from={limits}>{({ file, order, limits: { live, eligibility, portfolio, loss } }) => {
        const rows: [string, string][] = [
          ...Object.entries(order).map(([name, value]): [string, string] => [ORDER[name as keyof typeof ORDER], name === "max_price_age_seconds" ? String(value) : percent(value)]),
          ["Entries of a strategy in a day", String(loss.max_entries_per_strategy_per_day)], ["Options are confirmed", eligibility.options_confirmed ? "Yes" : "No"], ["Futures are confirmed", eligibility.futures_confirmed ? "Yes" : "No"],
          ["Sold options without an end to the loss", portfolio.allow_undefined_risk_options ? "Allowed" : "Refused"], ["Trading with real money", live.enabled ? "ON" : "Off"], ["The owner approves each live order", live.require_approval_per_order ? "Yes" : "No"],
        ];
        return (
          <>
            <p>The limits are in the file <code>{file}</code>. Only the owner changes them there, and then starts the application again.</p>
            <Table caption="Other limits" rows={rows} id={([name]) => name} empty="" columns={[{ head: "Limit", cell: ([name]) => name }, { head: "Value", right: true, cell: ([, value]) => value }]} />
          </>
        );
      }}</Loaded>
    </Panel>
  );
}
