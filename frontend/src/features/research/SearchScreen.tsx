import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { money, number } from "../../shared/format";
import { Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Note, Panel, Screen } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { words } from "../strategies/blocks";
import { Job, Notes, Origin, plain, Result, share, valuesText } from "./parts";

type Search = Schemas["SearchView"];
type Report = Schemas["quantdesk__optimize__api__ReportView"];
type Attempt = Schemas["Attempt"];

const WAYS: Record<Search["method"], string> = { grid: "every setting", random: "random settings", bayes: "settings near the good ones" };

export default function SearchScreen({ ids: { id = "" } }: { ids: Record<string, string> }) {
  const path = { params: { path: { search_id: id } } };
  const found = useData(["research", "search", id], () => ok(api.GET("/api/v1/optimizations/{search_id}", path)));
  return (
    <Loaded from={found}>{({ search, report }) => (
      <Screen title="Search for settings" about={`${search.start} to ${search.end}, ${WAYS[search.method]}. Every setting counts as an attempt.`}
        actions={<Link to={`/research?version=${search.version_id}`}>All tests of this strategy</Link>}>
        <Job {...search} stop={() => ok(api.POST("/api/v1/optimizations/{search_id}/stop", path))} />
        {report ? <Found search={search} report={report} /> : null}
      </Screen>
    )}</Loaded>
  );
}

function Found({ search, report }: { search: Search; report: Report }) {
  const best = report.best === null ? undefined : report.attempts[report.best];
  const fast = search.kind === "fast";
  const { steadiness, overfitting, deflated, walk } = report;
  const cost = (row: Attempt) => (fast ? "not counted" : money(row.costs));
  const rows = [...report.attempts].sort((one, other) => (other.score ?? -Infinity) - (one.score ?? -Infinity));
  return (
    <>
      <Result title="The best setting" facts={{ costs: fast || !best ? null : Number(best.costs), costParts: "Of the best setting", trades: best?.trades ?? null, tradeParts: "Of the best setting", trials: report.trials }}>
        {best ? (
          <>
            <p><strong>{valuesText(best.values)}</strong>: Sharpe ratio for one day {plain(best.score)}, return {share(best.total_return)}, largest fall {share(best.largest_fall)}.</p>
            {fast ? <Note kind="warn"><strong>This search was only a first look.</strong> It counted no costs, stops or orders.</Note> : null}
            <Note kind="warn">The best of {number(report.attempts.length, 0)} settings looks better than it is. {deflated === null ? "How sure it is cannot be said." : `The sureness that it is better than the luckiest attempt is ${share(deflated)}.`}</Note>
            <p><Link to={`/research?${new URLSearchParams({ version: search.version_id, values: JSON.stringify(best.values) }).toString()}`}>Test this setting</Link></p>
          </>
        ) : <Note kind="bad"><strong>No edge was shown.</strong> No setting had enough trades for a score.</Note>}
        <Table caption="All settings of this search" showCaption rows={rows} id={(row) => valuesText(row.values)} empty="Nothing was tried."
          columns={[
            { head: "Values", cell: (row) => (row === best ? <strong>{valuesText(row.values)} (best)</strong> : valuesText(row.values)) },
            { head: "Sharpe ratio for one day", right: true, cell: (row) => row.problem || plain(row.score) }, { head: "Return", right: true, cell: (row) => share(row.total_return) },
            { head: "Largest fall", right: true, cell: (row) => share(row.largest_fall) }, { head: "Costs", right: true, cell: cost }, { head: "Trades", right: true, cell: (row) => row.trades },
          ]} />
        <Notes notes={report.notes} />
        <Origin data={report.data} />
      </Result>
      <Panel title="Is the best one steady?">
        {steadiness ? <p>{steadiness.neighbours} {steadiness.neighbours === 1 ? "setting lies" : "settings lie"} one step beside it. {steadiness.better_than_zero === null ? "" : `${share(steadiness.better_than_zero)} of them earned something.`} The lowest Sharpe ratio for one day among them is {plain(steadiness.lowest)}.</p> : null}
        {overfitting ? <p>In {share(overfitting.probability)} of the splits the best setting later earned nothing and was in the worse half.</p> : <p>There are too few days or settings to say how often the best one was only luck.</p>}
        {walk ? (
          <>
            <Table caption="Chosen again and again, then used on the next days" showCaption rows={walk.steps} id={(row) => row.first_day} empty=""
              columns={[{ head: "Used from", cell: (row) => row.first_day }, { head: "Until", cell: (row) => row.last_day }, { head: "Values", cell: (row) => valuesText(row.values) }, { head: "Sharpe ratio for one day before", right: true, cell: (row) => plain(row.score_before) }, { head: "Return then", right: true, cell: (row) => share(row.total_return) }]} />
            <p>Together: return {share(walk.total_return)}, Sharpe ratio for one day {plain(walk.score)}, {fast ? "before" : "after"} costs.</p>
          </>
        ) : null}
      </Panel>
      {report.influence.length > 0 ? (
        <Panel title="What each parameter does">
          {report.influence.map((item) => (
            <Table key={item.name} caption={`${words(item.name)}: difference ${plain(item.spread)}`} showCaption rows={item.values.map((value, index) => ({ value, middle: item.middles[index] ?? null }))} id={(row) => String(row.value)} empty=""
              columns={[{ head: "Value", cell: (row) => String(row.value) }, { head: "Middle Sharpe ratio for one day", right: true, cell: (row) => plain(row.middle) }]} />
          ))}
        </Panel>
      ) : null}
      {search.names.length > 1 ? <Pair id={search.id} names={search.names} /> : null}
    </>
  );
}

/** Two parameters against each other. The number is always written, so the colour is only a help. */
function Pair({ id, names }: { id: string; names: readonly string[] }) {
  const [across, setAcross] = useState(names[0] ?? "");
  const [down, setDown] = useState(names[1] ?? "");
  const choices = names.map((name) => [name, words(name)] as const);
  const map = useData(["research", "search", id, "map", across, down], () => ok(api.GET("/api/v1/optimizations/{search_id}/heatmap", { params: { path: { search_id: id }, query: { across, down } } })), { enabled: across !== down });
  return (
    <Panel title="Two parameters together">
      <div className="row"><Select label="Across" value={across} choices={choices} onChange={setAcross} /><Select label="Down" value={down} choices={choices} onChange={setDown} /></div>
      {across === down ? <p>Choose two different parameters.</p> : (
        <Loaded from={map}>{(found) => {
          const known = found.cells.flat().filter((value) => value !== null);
          const low = Math.min(...known), high = Math.max(...known);
          const depth = (value: number) => (high === low ? 0 : Math.round(((value - low) / (high - low)) * 45));
          return (
            <Table caption={`Sharpe ratio for one day, ${words(down)} by ${words(across)}`} showCaption rows={found.cells.map((cells, index) => ({ name: String(found.down[index]), cells }))} id={(row) => row.name} empty=""
              columns={[
                { head: `${words(down)} ↓`, cell: (row) => <strong>{row.name}</strong> },
                ...found.across.map((value, index) => ({ head: String(value), right: true, cell: (row: { cells: readonly (number | null)[] }) => {
                  const cell = row.cells[index] ?? null;
                  return cell === null ? "not tried" : <span className="cell" style={{ background: `color-mix(in oklab, var(--s1) ${String(depth(cell))}%, var(--sheet))` }}>{plain(cell)}</span>;
                } })),
              ]} />
          );
        }}</Loaded>
      )}
    </Panel>
  );
}
