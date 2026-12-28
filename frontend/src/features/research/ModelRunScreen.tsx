import { api, ok, type Schemas } from "../../shared/api";
import { number } from "../../shared/format";
import { Loaded } from "../../shared/Loaded";
import { Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Note, Panel, Screen } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useSymbols } from "../../shared/useSymbols";
import { METHODS } from "./methods";
import { type Facts, Job, Notes, Origin, plain, Result, share } from "./parts";

type Run = Schemas["RunView"];
type Learned = Schemas["LearnedView"];

export default function ModelRunScreen({ ids: { id = "" } }: { ids: Record<string, string> }) {
  const path = { params: { path: { run_id: id } } };
  const found = useData(["research", "run", id], () => ok(api.GET("/api/v1/models/runs/{run_id}", path)));
  const symbol = useSymbols(found.data?.run.instrument_ids ?? []);
  return (
    <Loaded from={found}>{({ run, report }) => (
      <Screen title="Learning run" about={`${run.instrument_ids.map(symbol).join(", ")}, ${run.start} to ${run.end}. It saw ${run.features.join(", ")}.`} actions={<Link to="/models">All models</Link>}>
        <Job {...run} stop={() => ok(api.POST("/api/v1/models/runs/{run_id}/stop", path))} />
        {report ? <Report run={run} report={report} /> : null}
      </Screen>
    )}</Loaded>
  );
}

function Report({ run, report }: { run: Run; report: Learned }) {
  const { time } = useDisplay();
  const agent = report.trading.find((line) => line.passed) ?? report.trading.at(-1);
  const facts: Facts = {
    costs: null, trades: null, tradeParts: "A model only answers a question. A strategy that uses it must pass its own tests.", trials: report.attempts,
    strength: report.best ? "Better than the dummy" : "None", reasons: [`${number(report.rows, 0)} answers were compared`],
  };
  return (
    <>
      <Result title="Result" facts={facts}>
        {report.best ? <Note><strong>{METHODS[report.best]}</strong> was better than the dummy and was saved. This does not say that it earns money.</Note> : <Note kind="warn"><strong>No edge was shown.</strong> No model was better than the dummy, so none was saved.</Note>}
        <Table caption={`Will it rise in ${String(run.label.bars)} bars?`} showCaption rows={report.lines} id={(row) => row.method} empty="Only agents were asked."
          columns={[
            { head: "Method", cell: (row) => METHODS[row.method] }, { head: "Error (lower is better)", right: true, cell: (row) => plain(row.score.log_loss, 4) }, { head: "Right answers", right: true, cell: (row) => share(row.score.right) },
            { head: "Better than the dummy by", right: true, cell: (row) => (row.method === "dummy" ? "–" : plain(row.better, 4)) }, { head: `Sureness (${plain(report.needed)} is needed)`, right: true, cell: (row) => (row.method === "dummy" ? "–" : plain(row.sureness)) },
            { head: "Passed", cell: (row) => (row.method === "dummy" ? "–" : row.passed ? "✓ Yes" : "✕ No") },
          ]} />
        <p className="small">The price rose in {share(report.up_share)} of all cases. A model has to know more than that.</p>
        <Notes notes={report.notes} />
        <Origin data={report.data} />
      </Result>
      {agent ? (
        <Result title="Agents that trade" facts={{ costs: agent.costs, costParts: `Of ${agent.name}, as a part of its money`, share: true, trades: agent.trades, tradeParts: `Of ${agent.name}`, trials: report.attempts }}>
          <Table caption="Returns after costs" showCaption rows={report.trading} id={(row) => row.name} empty=""
            columns={[
              { head: "Who", cell: (row) => row.name }, { head: "Return", right: true, cell: (row) => share(row.total_return) }, { head: "Trades", right: true, cell: (row) => number(row.trades, 0) }, { head: "Costs", right: true, cell: (row) => share(row.costs) },
              { head: "Time in the market", right: true, cell: (row) => share(row.held) }, { head: "Better than random", right: true, cell: (row) => (row.better_than_random === undefined || row.better_than_random === null ? "–" : share(row.better_than_random)) },
              { head: "Passed", cell: (row) => (row.passed ? "✓ Yes" : "✕ No") },
            ]} />
        </Result>
      ) : null}
      <Panel title="Parts of the time">
        <Table caption="Parts of the time" rows={report.periods} id={(row) => row.first} empty=""
          columns={[{ head: "Learned until", cell: (row) => time(row.learned_until) }, { head: "Asked from", cell: (row) => time(row.first) }, { head: "Asked until", cell: (row) => time(row.last) }, { head: "Learned from", right: true, cell: (row) => number(row.train_rows, 0) }, { head: "Asked about", right: true, cell: (row) => number(row.test_rows, 0) }]} />
      </Panel>
    </>
  );
}
