import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { number, percent } from "../../shared/format";
import { Check, NumberField, Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { go, Link, useSearch } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useKey } from "../../shared/useKey";
import { useMay } from "../auth/session";
import { parametersOf, usual, type Values } from "../parameters/sets";
import { ValuesEditor } from "../parameters/ValuesEditor";
import { words } from "../strategies/blocks";
import { VersionSelect } from "../strategies/VersionSelect";
import { isOpen, type JobState, JOBS } from "./parts";

export default function ResearchScreen() {
  const search = useSearch();
  const id = search.get("version") ?? "";
  const version = useData(["strategies", "version", id], () => ok(api.GET("/api/v1/strategies/versions/{version_id}", { params: { path: { version_id: id } } })), { enabled: id !== "" });
  return (
    <Screen title="Tests" about="Try a strategy on past prices, after costs. Most ideas do not work, and finding that out here is cheap.">
      <Panel><VersionSelect value={id} onChange={(next) => { go(`/research?version=${next}`, { replace: true }); }} /></Panel>
      {id ? (
        <Loaded from={version}>{(found) => (
          <>
            <Order key={`${found.id} ${search.get("values") ?? ""}`} version={found} given={search.get("values")} />
            <Tests versionId={found.id} />
            <Attempts versionId={found.id} />
          </>
        )}</Loaded>
      ) : null}
    </Screen>
  );
}

type Period = Schemas["PeriodView"] | null;
const usePeriod = (id: string) => useData(["research", "period", id], () => ok(api.GET("/api/v1/validations/final-period/{version_id}", { params: { path: { version_id: id } } })));

const DAY = 86_400_000;
const day = (time: number) => new Date(time).toISOString().slice(0, 10);

function Order({ version, given }: { version: Schemas["VersionView"]; given: string | null }) {
  const mayTest = useMay("research");
  const period = usePeriod(version.id);
  if (!mayTest) return null;
  return (
    <Loaded from={period}>{(found) => (found?.is_used ? (
      <Note>The one final test of this strategy was made. No more tests are possible with it. {found.used_by ? <Link to={`/research/checks/${found.used_by}`}>See the final test</Link> : null}</Note>
    ) : <Form version={version} period={found} given={given} />)}</Loaded>
  );
}

const WHAT = [["event", "Whole backtest"], ["fast", "First look without costs"], ["search", "Search for settings"], ["check", "Check all pass marks"]] as const;
const ABOUT: Record<string, string> = {
  event: "The whole trading loop: the same rules, sizes, risk limits and costs as in paper trading.",
  fast: "Quick, but without costs, stops or orders. It is never a proof.",
  search: "Tries many settings. Every one counts as an attempt, so the marks get harder.",
  check: "A backtest with your setting, with higher costs and with settings beside it. It must pass all marks before the final test.",
};
const WAYS = [["random", "Random settings"], ["grid", "Every setting"], ["bayes", "Settings near the good ones"]] as const;

const read = (given: string | null): Values => {
  try {
    return given ? (JSON.parse(given) as Values) : {};
  } catch {
    return {};
  }
};

function Form({ version, period, given }: { version: Schemas["VersionView"]; period: Period; given: string | null }) {
  const parameters = parametersOf(version.document);
  const names = Object.keys(parameters);
  const [today] = useState(() => day(Date.now() - 366 * DAY));
  const latest = period ? day(Date.parse(period.first_day) - DAY) : today;
  const [what, setWhat] = useState("event");
  const [start, setStart] = useState(() => day(Date.parse(latest) - 730 * DAY));
  const [end, setEnd] = useState(latest);
  const [cash, setCash] = useState<number | null>(100_000);
  const [values, setValues] = useState<Values>(() => ({ ...usual(parameters), ...read(given) }));
  const [searched, setSearched] = useState<readonly string[]>(names.slice(0, 2));
  const [method, setMethod] = useState<string>("random");
  const [count, setCount] = useState<number | null>(20);
  const [searchKind, setSearchKind] = useState<string>("event");
  const [costs, setCosts] = useState<{ multiple: number | null; spread: number | null; borrow: number | null; list: string }>({ multiple: 1, spread: 0.0005, borrow: 0.03, list: "alpaca" });
  const key = useKey();
  const ask = useAction(async () => {
    const base = { version_id: version.id, start, end, cash: String(cash), values, spread: String(costs.spread), borrow_rate: String(costs.borrow), price_list: costs.list as "alpaca" | "ibkr" };
    const params = { header: { "Idempotency-Key": key.of([what, base, searched, method, count, searchKind, costs.multiple]) } };
    const cost_multiple = String(costs.multiple);
    let place: string;
    if (what === "check") place = `checks/${(await ok(api.POST("/api/v1/validations", { params, body: base }))).id}`;
    else if (what === "search") {
      const rest = Object.fromEntries(Object.entries(values).filter(([name]) => !searched.includes(name)));
      const body = { ...base, values: rest, cost_multiple, kind: searchKind as "event" | "fast", names: [...searched], method: method as "random" | "grid" | "bayes", count: count ?? 0, seed: 1 };
      place = `searches/${(await ok(api.POST("/api/v1/optimizations", { params, body }))).id}`;
    } else place = `backtests/${(await ok(api.POST("/api/v1/backtests", { params, body: { ...base, cost_multiple, kind: what as "event" | "fast" } }))).id}`;
    key.done();
    go(`/research/${place}`);
  });
  const ready = start !== "" && end !== "" && cash !== null && costs.multiple !== null && costs.spread !== null && costs.borrow !== null && (what !== "search" || (count !== null && searched.length > 0));
  return (
    <Panel title="New test">
      <div className="row">
        <Select label="What" hint={ABOUT[what]} value={what} choices={names.length > 0 ? WHAT : WHAT.filter(([name]) => name !== "search")} onChange={setWhat} />
        <TextField type="date" label="First day" value={start} onChange={setStart} max={end} />
        <TextField type="date" label="Last day" hint={`At most ${latest}. The prices after it are kept for the one final test.`} value={end} onChange={setEnd} max={latest} />
        <NumberField label="Money" unit="In dollars." min={1} value={cash} onChange={setCash} />
      </div>
      {what === "search" ? (
        <>
          <fieldset className="plain"><legend>Parameters to search</legend>
            {names.map((name) => <Check key={name} label={words(name)} checked={searched.includes(name)} onChange={(on) => { setSearched(on ? [...searched, name] : searched.filter((item) => item !== name)); }} />)}
          </fieldset>
          <div className="row">
            <Select label="Way" value={method} choices={WAYS} onChange={setMethod} />
            <NumberField label="Settings to try" min={2} max={500} step={1} value={count} onChange={setCount} />
            <Select label="Each setting" value={searchKind} choices={[["event", "with the whole trading loop"], ["fast", "only a first look, without costs"]]} onChange={setSearchKind} />
          </div>
        </>
      ) : null}
      {names.length > 0 ? <ValuesEditor parameters={what === "search" ? Object.fromEntries(Object.entries(parameters).filter(([name]) => !searched.includes(name))) : parameters} value={values} onChange={setValues} /> : null}
      {what === "fast" ? null : (
        <details>
          <summary>Costs</summary>
          <div className="row">
            <Select label="Fees of" value={costs.list} choices={[["alpaca", "Alpaca"], ["ibkr", "Interactive Brokers"]]} onChange={(list) => { setCosts({ ...costs, list }); }} />
            <NumberField label="Spread" hint="Between buying and selling price. 0.0005 is 0.05%." min={0} max={0.1} value={costs.spread} onChange={(spread) => { setCosts({ ...costs, spread }); }} />
            <NumberField label="Borrowing for a year" hint="For short positions. 0.03 is 3%." min={0} max={5} value={costs.borrow} onChange={(borrow) => { setCosts({ ...costs, borrow }); }} />
            {what === "check" ? null : <NumberField label="All costs times" min={0} max={10} value={costs.multiple} onChange={(multiple) => { setCosts({ ...costs, multiple }); }} />}
          </div>
        </details>
      )}
      {ask.error ? <ProblemNote error={ask.error} /> : null}
      <Button look="main" busy={ask.busy} disabled={ask.busy || !ready} onClick={() => { void ask.run(); }}>Start the test</Button>
    </Panel>
  );
}

type Line = { id: string; to: string; what: string; days: string; asked: string; state: JobState; progress: number };

/** Only what was asked. The numbers are on the page of each test, together with costs, trades and attempts. */
function Tests({ versionId }: { versionId: string }) {
  const { time } = useDisplay();
  const params = { params: { query: { version_id: versionId } } };
  const all = useData(["research", "tests", versionId], async (): Promise<Line[]> => {
    const [backtests, searches, checks] = await Promise.all([ok(api.GET("/api/v1/backtests", params)), ok(api.GET("/api/v1/optimizations", params)), ok(api.GET("/api/v1/validations", params))]);
    const line = (kind: string, what: string, item: { id: string; start: string; end: string; asked_at: string; state: JobState; progress: number }): Line =>
      ({ id: item.id, to: `/research/${kind}/${item.id}`, what, days: `${item.start} to ${item.end}`, asked: item.asked_at, state: item.state, progress: item.progress });
    return [
      ...backtests.map((item) => line("backtests", item.setup.kind === "fast" ? "First look" : "Backtest", { ...item, start: item.setup.start, end: item.setup.end })),
      ...searches.map((item) => line("searches", `Search, ${String(item.count)} settings`, item)),
      ...checks.map((item) => line("checks", item.purpose === "final" ? "Final test" : "Check", item)),
    ].sort((one, other) => other.asked.localeCompare(one.asked));
  });
  return (
    <Panel title="Tests of this version">
      <Loaded from={all}>{(rows) => (
        <Table caption="Tests of this version" rows={rows} id={(row) => row.id} empty="There is no test yet."
          columns={[
            { head: "Test", cell: (row) => <Link to={row.to}>{row.what}</Link> }, { head: "Days", cell: (row) => row.days }, { head: "Asked", cell: (row) => time(row.asked) },
            { head: "State", cell: (row) => (isOpen(row.state) ? `${JOBS[row.state]}, ${percent(row.progress, 0)}` : JOBS[row.state]) },
          ]} />
      )}</Loaded>
    </Panel>
  );
}

const PLACE: Record<string, string> = { event: "Whole loop", fast: "First look" };

function Attempts({ versionId }: { versionId: string }) {
  const { time } = useDisplay();
  const trials = useData(["research", "trials", versionId], () => ok(api.GET("/api/v1/validations/trials/{version_id}", { params: { path: { version_id: versionId } } })));
  return (
    <Panel title="All attempts with this strategy">
      <Loaded from={trials}>{(rows) => (
        <>
          <p><strong>{number(rows.length, 0)}</strong> attempts in all versions. Each one makes a lucky result more likely, so none can be deleted.</p>
          {rows.length > 0 ? (
            <details><summary>Show them</summary>
              <Table caption="All attempts" rows={rows} id={(row) => row.id} empty=""
                columns={[{ head: "Begun", cell: (row) => time(row.begun_at) }, { head: "Values", cell: (row) => <code>{row.values}</code> }, { head: "Days", cell: (row) => `${row.start} to ${row.end}` }, { head: "Kind", cell: (row) => PLACE[row.kind] ?? row.kind }, { head: "State", cell: (row) => row.problem || row.state }]} />
            </details>
          ) : null}
        </>
      )}</Loaded>
    </Panel>
  );
}
