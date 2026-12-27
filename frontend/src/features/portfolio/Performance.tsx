import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { money, percent } from "../../shared/format";
import { Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { Table } from "../../shared/Table";
import { Note, Panel } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useSymbols } from "../../shared/useSymbols";
import { plain, range, Result, sentences, share, STRENGTH } from "../research/parts";
import { useAttempts, useVersionNames } from "./versions";

type Report = Schemas["quantdesk__performance__api__ReportView"];
type Part = Schemas["PartView"];
export const amount = (value: string | null | undefined) => (value === null || value === undefined ? "missing" : <span className={value.startsWith("-") ? "loss" : ""}>{money(value)}</span>);

export function Performance({ id }: { id: string }) {
  const [chosen, setChosen] = useState("");
  const query = chosen ? { strategy_version_id: chosen } : {};
  const report = useData(["portfolio", "performance", id, chosen], () => ok(api.GET("/api/v1/performance/{account_id}", { params: { path: { account_id: id }, query } })));
  return <Loaded from={report}>{(found) => <Found report={found} chosen={chosen} choose={setChosen} />}</Loaded>;
}

function Found({ report: { metrics, trades, split }, chosen, choose }: { report: Report; chosen: string; choose: (id: string) => void }) {
  const ids = split.parts.flatMap((part) => part.strategy_version_id ?? []);
  const nameOf = useVersionNames(ids);
  const attempts = useAttempts(chosen ? [chosen] : ids);
  const rows: [string, string][] = [
    ["Return of the account", share(metrics.total_return)], ["Return for one year", share(metrics.yearly_return)], ["Volatility for one year", share(metrics.yearly_volatility)],
    ["Largest fall", share(metrics.drawdown?.largest)], ["Sharpe ratio for one year", plain(metrics.sharpe)], ["Sharpe ratio for one year, 95% range", range(metrics.sharpe_range, plain)],
    ["Loss of a bad day (the worst 5%)", share(metrics.value_at_risk)], ["Average of these bad days", share(metrics.expected_shortfall)],
  ];
  const counted: [string, string][] = [
    ["Winning trades", trades.win_rate === null ? "missing" : `${String(trades.wins)} of ${String(trades.trades)} (${percent(trades.win_rate, 0)})`], ["Winning trades, 95% range", range(trades.win_rate_range, share)],
    ["Average trade", trades.expectancy === null ? "missing" : money(trades.expectancy)], ["Average trade, 95% range", range(trades.expectancy_range, (value) => money(value))],
    ["Largest win", trades.largest_win === null ? "missing" : money(trades.largest_win)], ["Largest loss", trades.largest_loss === null ? "missing" : money(trades.largest_loss)],
    ["Won for each lost dollar", plain(trades.profit_factor)], ["Most losses in a row", String(trades.longest_losing_streak)],
  ];
  const columns = [{ head: "Number", cell: ([name]: [string, string]) => name }, { head: "Value", right: true, cell: ([, value]: [string, string]) => value }];
  return (
    <>
      <Result title="Trading so far" facts={{
        costs: Number(trades.fees), costParts: "Fees of the closed trades. Slippage is part of the prices.", trades: trades.trades, tradeParts: `${String(trades.open_trades)} open`, trials: attempts,
        strength: STRENGTH[trades.evidence.strength] ?? "None", reasons: trades.evidence.reasons,
      }}>
        {ids.length > 0 ? <Select label="Trades of" value={chosen} choices={[["", "the whole account"], ...[...new Set(ids)].map((id) => [id, nameOf(id)] as const)]} onChange={choose} /> : null}
        <p>Result of the trades after costs: <strong>{amount(trades.result)}</strong></p>
        {trades.expectancy_range && Math.min(...trades.expectancy_range) > 0 && trades.evidence.strength === "enough_for_tests"
          ? <p>The range of the average trade is above zero. That can still be luck.</p>
          : <Note kind="warn"><strong>No edge was shown.</strong> {trades.trades === 0 ? "No trade was closed yet." : "Luck alone can explain this result."}</Note>}
        <Table caption="Closed trades" showCaption rows={counted} id={([name]) => name} empty="" columns={columns} />
        {metrics.evidence.strength === "enough_for_tests" ? null : <Note kind="warn">Evidence of the days: {(STRENGTH[metrics.evidence.strength] ?? "None").toLowerCase()}. {sentences(metrics.evidence.reasons)}</Note>}
        <Table caption="The whole account, day by day" showCaption rows={rows} id={([name]) => name} empty="" columns={columns} />
      </Result>
      <Split split={split} nameOf={nameOf} />
    </>
  );
}

function Split({ split, nameOf }: { split: Report["split"]; nameOf: (id: string | null) => string }) {
  return (
    <Panel title="Where the profit comes from">
      <Table<Part> caption="Profit by strategy" rows={split.parts} id={(row) => row.strategy_version_id ?? "hand"} empty="Nothing was traded yet."
        columns={[
          { head: "Strategy", cell: (row) => nameOf(row.strategy_version_id) }, { head: "Closed", right: true, cell: (row) => amount(row.closed_profit) }, { head: "Open", right: true, cell: (row) => amount(row.open_profit) },
          { head: "Dividends", right: true, cell: (row) => amount(row.dividends) }, { head: "Fees", right: true, cell: (row) => money(row.fees) }, { head: "Corrections", right: true, cell: (row) => amount(row.corrections) },
          { head: "Attempts", right: true, cell: (row) => <Attempts id={row.strategy_version_id} /> }, { head: "Total", right: true, cell: (row) => <strong>{amount(row.total)}</strong> },
        ]} />
      <dl className="raw">
        <div><dt>Interest</dt><dd>{amount(split.interest)}</dd></div><div><dt>Fees of the account</dt><dd>{money(split.account_fees)}</dd></div><div><dt>Corrections of the account</dt><dd>{amount(split.account_corrections)}</dd></div>
        <div><dt>Before costs</dt><dd>{amount(split.before_costs)}</dd></div><div><dt><strong>Profit after costs</strong></dt><dd><strong>{amount(split.total)}</strong></dd></div>
      </dl>
    </Panel>
  );
}

export function Attempts({ id }: { id: string | null }) {
  const attempts = useAttempts(id === null ? [] : [id]);
  return id === null ? "–" : (attempts ?? "…");
}

export function Trades({ id }: { id: string }) {
  const { time } = useDisplay();
  const trades = useData(["portfolio", "trades", id], () => ok(api.GET("/api/v1/performance/{account_id}/trades", { params: { path: { account_id: id } } })));
  const symbol = useSymbols((trades.data ?? []).flatMap((row) => row.instrument_ids));
  const nameOf = useVersionNames((trades.data ?? []).flatMap((row) => row.strategy_version_id ?? []));
  return (
    <Panel title="Closed trades">
      <Loaded from={trades}>{(rows) => (
        <Table caption="Closed trades" rows={rows} id={(row) => row.id} empty="No trade was closed yet."
          columns={[
            { head: "Symbol", cell: (row) => <strong>{row.instrument_ids.map(symbol).join(", ")}</strong> }, { head: "Strategy", cell: (row) => nameOf(row.strategy_version_id) }, { head: "Opened", cell: (row) => time(row.opened_at) }, { head: "Closed", cell: (row) => time(row.closed_at) },
            { head: "Best moment", right: true, cell: (row) => amount(row.best) }, { head: "Worst moment", right: true, cell: (row) => amount(row.worst) }, { head: "Fees", right: true, cell: (row) => money(row.fees) }, { head: "Result after costs", right: true, cell: (row) => amount(row.result) },
          ]} />
      )}</Loaded>
    </Panel>
  );
}
