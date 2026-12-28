import type { ReactNode } from "react";
import type { Schemas } from "../../shared/api";
import { money, number, percent } from "../../shared/format";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, useAction } from "../../shared/ui";
import { useMay } from "../auth/session";

export type JobState = Schemas["quantdesk__backtest__models__State"];
export const JOBS: Record<JobState, string> = { waiting: "Waits", running: "Runs", done: "Finished", failed: "Failed", stopped: "Stopped" };
export const isOpen = (state: JobState) => state === "waiting" || state === "running";

export const share = (value: number | null | undefined) => (value === null || value === undefined ? "missing" : percent(value));
export const plain = (value: number | null | undefined, digits = 2) => (value === null || value === undefined ? "missing" : number(value, digits));
export const range = (pair: readonly number[] | null | undefined, show: (value: number) => string) => (pair ? pair.map((value) => show(value)).join(" to ") : "missing");
export const valuesText = (values: Record<string, unknown>) => Object.entries(values).map(([name, value]) => `${name} = ${String(value)}`).join(", ") || "the usual values";

export const sentences = (texts: readonly string[]) => texts.map((text) => (text.endsWith(".") ? text : `${text}.`)).join(" ");

type Costs = { fees: string; slippage: string; borrowing: string };
export const total = ({ fees, slippage, borrowing }: Costs) => Number(fees) + Number(slippage) + Number(borrowing);

export type Facts = {
  /** All costs together. Nothing means that this way of testing counts none. */
  costs: number | null; costParts?: string; /** The costs are a part of the money, not dollars. */ share?: boolean;
  trades: number | null; tradeWord?: string; tradeParts?: string;
  /** Everything that was tried until then. */
  trials: number | null;
  strength?: string; reasons?: readonly string[];
};

/** No result is shown without what it cost, how many trades it rests on and how many attempts there were. */
export function Result({ title, facts, side, children }: { title: string; facts: Facts; side?: ReactNode; children: ReactNode }) {
  const { costs, trades, trials, strength, reasons = [] } = facts;
  return (
    <Panel title={title} side={side}>
      <dl className="facts">
        <div><dt>Costs</dt><dd>{costs === null ? "Not counted" : facts.share ? percent(costs) : money(costs)}</dd><dd className="small">{costs === null ? "A real trade always costs something." : facts.costParts}</dd></div>
        <div><dt>{facts.tradeWord ?? "Closed trades"}</dt><dd>{trades === null ? "None" : number(trades, 0)}</dd><dd className="small">{facts.tradeParts}</dd></div>
        <div><dt>Attempts so far</dt><dd>{trials === null ? "…" : number(trials, 0)}</dd><dd className="small">{trials === null ? null : trials > 1 ? "The best of many can be luck." : trials === 1 ? "The first one." : "No test was made."}</dd></div>
        {strength ? <div><dt>Evidence</dt><dd>{strength}</dd><dd className="small">{sentences(reasons)}</dd></div> : null}
      </dl>
      {children}
    </Panel>
  );
}

export const STRENGTH: Record<string, string> = { none: "None", weak: "Weak", enough_for_tests: "Enough for the next test" };
const ORDER = Object.keys(STRENGTH);

type Tested = { costs: Schemas["CostsView"]; trades: Schemas["TradesView"]; metrics: Schemas["quantdesk__backtest__api__MetricsView"] };
export const factsOf = ({ costs, trades, metrics }: Tested, trials: number, counted = true): Facts => ({
  costs: counted ? total(costs) : null, costParts: `Fees ${money(costs.fees)}, slippage ${money(costs.slippage)}, borrowing ${money(costs.borrowing)}`,
  trades: trades.trades, tradeParts: trades.open_trades > 0 ? `${String(trades.open_trades)} still open at the end` : "None open at the end", trials,
  strength: STRENGTH[ORDER[Math.min(ORDER.indexOf(metrics.evidence), ORDER.indexOf(trades.evidence))] ?? "none"] ?? "None", reasons: [...new Set([...metrics.reasons, ...trades.reasons])],
});

type Metrics = Tested["metrics"];
export function Numbers({ metrics, benchmark, trades, fast = false }: { metrics: Metrics; benchmark: Metrics; trades: Tested["trades"]; fast?: boolean }) {
  const rows: [string, string, string][] = [
    ["Return", share(metrics.total_return), share(benchmark.total_return)],
    ["Return for one year", share(metrics.yearly_return), share(benchmark.yearly_return)],
    ["Volatility for one year", share(metrics.yearly_volatility), share(benchmark.yearly_volatility)],
    ["Largest fall", share(metrics.largest_fall), share(benchmark.largest_fall)],
    ["Sharpe ratio for one year", plain(metrics.sharpe), plain(benchmark.sharpe)],
    ["Sharpe ratio for one year, 95% range", range(metrics.sharpe_range, plain), range(benchmark.sharpe_range, plain)],
    ["Winning trades", share(trades.win_rate), "–"],
    ["Winning trades, 95% range", range(trades.win_rate_range, share), "–"],
    ["Average trade", trades.average === null ? "missing" : money(trades.average), "–"],
    ["Average trade, 95% range", range(trades.average_range, money), "–"],
    ["Won for each lost dollar", plain(trades.profit_factor), "–"],
    ["Most losses in a row", String(trades.longest_losing_streak), "–"],
  ];
  return (
    <Table caption={fast ? "The numbers without costs" : "The numbers after costs"} showCaption rows={rows} id={([name]) => name} empty=""
      columns={[{ head: "Number", cell: ([name]) => name }, { head: "Strategy", right: true, cell: ([, one]) => one }, { head: "Buy and hold", right: true, cell: ([, , other]) => other }]} />
  );
}

/** Says plainly when nothing was shown. */
export function Edge({ range: found }: { range: readonly number[] | null }) {
  if (found && Math.min(...found) > 0) return <p>The range of the Sharpe ratio is above zero. That can still be luck, so make the check against all pass marks.</p>;
  return <Note kind="warn"><strong>No edge was shown.</strong> {found ? "The range of the Sharpe ratio includes zero, so luck alone can explain this result." : "There are too few numbers to say anything."}</Note>;
}

export const Notes = ({ notes }: { notes: readonly string[] }) => (notes.length === 0 ? null : <ul className="notes">{notes.map((text) => <li key={text}>{text}</li>)}</ul>);

/** Which prices were used, so that the same result can be made again. */
export const Origin = ({ data, code }: { data: Record<string, string>; code?: string }) => (
  <details><summary>Data and version</summary><dl className="raw">{code ? <div><dt>Program</dt><dd><code>{code.slice(0, 12)}</code></dd></div> : null}{Object.entries(data).map(([name, value]) => <div key={name}><dt>{name}</dt><dd><code>{value}</code></dd></div>)}</dl></details>
);

/** How far it is. It can be stopped, and it still counts as an attempt. */
export function Job({ state, progress, problem, stop }: { state: JobState; progress: number; problem: string; stop: () => Promise<unknown> }) {
  const mayStop = useMay("research");
  const action = useAction(stop);
  if (state === "done") return null;
  if (!isOpen(state)) return <Note kind="bad"><strong>{JOBS[state]}.</strong> {problem}</Note>;
  return (
    <Panel>
      <label className="progress">{state === "waiting" ? "Waits for its turn" : `Runs, ${percent(progress, 0)} done`}<progress value={progress} max={1} /></label>
      {mayStop ? <Button busy={action.busy} onClick={() => { void action.run(); }}>Stop it</Button> : null}
      {action.error ? <ProblemNote error={action.error} /> : null}
    </Panel>
  );
}
