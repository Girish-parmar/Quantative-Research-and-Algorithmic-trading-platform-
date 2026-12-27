import { api, ok, type Schemas } from "../../shared/api";
import { money, number } from "../../shared/format";
import { LineChart } from "../../shared/LineChart";
import { Loaded } from "../../shared/Loaded";
import { Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Note, Panel, Screen } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { Edge, factsOf, Job, Notes, Numbers, Origin, Result, valuesText } from "./parts";
import { Proof } from "./Proof";

type Backtest = Schemas["BacktestView"];
type Found = Schemas["quantdesk__backtest__api__ResultView"];

const NEWEST = 200;

export default function BacktestScreen({ ids: { id = "" } }: { ids: Record<string, string> }) {
  const path = { params: { path: { backtest_id: id } } };
  const report = useData(["research", "backtest", id], () => ok(api.GET("/api/v1/backtests/{backtest_id}", path)));
  return (
    <Loaded from={report}>{({ backtest, result }) => {
      const { setup } = backtest;
      const fast = setup.kind === "fast";
      return (
        <Screen title={fast ? "First look" : "Backtest"} about={`${setup.start} to ${setup.end}, with ${valuesText(setup.values)}. The past says nothing certain about the future.`}
          actions={<Link to={`/research?version=${setup.version_id}`}>All tests of this strategy</Link>}>
          <Job {...backtest} stop={() => ok(api.POST("/api/v1/backtests/{backtest_id}/stop", path))} />
          {result ? <Report backtest={backtest} found={result} fast={fast} /> : null}
        </Screen>
      );
    }}</Loaded>
  );
}

function Report({ backtest, found, fast }: { backtest: Backtest; found: Found; fast: boolean }) {
  const { time } = useDisplay();
  const { setup } = backtest;
  const proof = !fast && Number(setup.cost_multiple) >= 1 && found.trades.trades > 0;
  return (
    <>
      <Result title="Result" facts={factsOf(found, backtest.trials, !fast)}>
        {fast ? <Note kind="warn"><strong>This is only a first look.</strong> It counts no costs, stops or orders. It cannot be used as proof.</Note> : <Edge range={found.metrics.sharpe_range} />}
        {proof ? <Proof versionId={setup.version_id} evidenceId={backtest.id} to="tested" /> : null}
        <LineChart title="Value of the account" placeName="Day" places={found.days.map((day) => day.day)} show={(value) => number(value, 0)}
          lines={[{ name: "Strategy", values: found.days.map((day) => day.equity) }, { name: "Buy and hold", values: found.days.map((day) => day.benchmark) }]}
          about={{ source: "backtest on saved prices", dataTime: found.days.at(-1)?.day ?? null, delay: "Past prices, not live", missing: 0 }}
          note={`In dollars, ${fast ? "before" : "after"} costs. Buy and hold buys the same symbols in equal parts.`} />
        <Numbers metrics={found.metrics} benchmark={found.benchmark} trades={found.trades} fast={fast} />
        <Notes notes={found.notes} />
        <Origin data={found.data} code={backtest.code_version} />
      </Result>
      {Object.keys(found.refused).length > 0 ? (
        <Panel title="Refused orders">
          <Table caption="Refused orders" rows={Object.entries(found.refused)} id={([why]) => why} empty="" columns={[{ head: "Reason", cell: ([why]) => why }, { head: "Orders", right: true, cell: ([, count]) => count }]} />
        </Panel>
      ) : null}
      <Panel title="Trades" side={fast ? null : <p className="small">{found.orders} orders</p>}>
        {found.lines.length > NEWEST ? <p>The newest {NEWEST} of {number(found.lines.length, 0)} trades.</p> : null}
        <Table caption="Trades" rows={found.lines.slice(-NEWEST)} id={(_, index) => String(index)} empty="There was no trade."
          columns={[
            { head: "Symbol", cell: (row) => <strong>{row.symbol}</strong> }, { head: "Side", cell: (row) => (row.side === "buy" ? "Long" : "Short") },
            { head: "Opened", cell: (row) => time(row.opened_at) }, { head: "Closed", cell: (row) => (row.closed_at ? time(row.closed_at) : "still open") },
            { head: "Paid", right: true, cell: (row) => money(row.paid) }, { head: "Fees", right: true, cell: (row) => fast ? "not counted" : money(row.fees) },
            { head: fast ? "Result without costs" : "Result after costs", right: true, cell: (row) => (row.result === null ? "open" : <Amount value={row.result} />) },
          ]} />
      </Panel>
    </>
  );
}

const Amount = ({ value }: { value: string }) => <span className={Number(value) < 0 ? "loss" : ""}>{Number(value) > 0 ? "+" : ""}{money(value)}</span>;
