import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { NumberField } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { go, Link, useSearch } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useKey } from "../../shared/useKey";
import { instrumentsOf, symbolsIn } from "../../shared/useSymbols";
import { useMay, usePrices } from "../auth/session";
import { Notes, Origin, plain, range, Result, share } from "./parts";

type Plan = Schemas["PlanView"];
type Line = Schemas["PlanLineView"];
const WAYS: Record<Line["method"], string> = { equal: "Equal parts", inverse_volatility: "Less for wild prices", minimum_variance: "Smallest movement", risk_parity: "Equal risk", hrp: "Groups that move together (HRP)" };

export default function PlansScreen() {
  const id = useSearch().get("plan") ?? "";
  const mayPlan = useMay("research");
  const { time } = useDisplay();
  const plans = useData(["research", "plans"], () => ok(api.GET("/api/v1/portfolio-plans")));
  const open = useData(["research", "plans", id], () => ok(api.GET("/api/v1/portfolio-plans/{plan_id}", { params: { path: { plan_id: id } } })), { enabled: id !== "" });
  return (
    <Screen title="Portfolio plans" about="Compares ways to divide money between symbols, inside your risk limits. A plan is only a proposal. Nothing is bought or sold.">
      {id ? <Loaded from={open}>{(plan) => <Found plan={plan} />}</Loaded> : null}
      {mayPlan ? <NewPlan /> : null}
      <Panel title="Saved plans">
        <Loaded from={plans}>{(rows) => (
          <Table caption="Saved plans" rows={rows} id={(row) => row.id} empty="There is no plan yet."
            columns={[{ head: "Made", cell: (row) => <Link to={`/plans?plan=${row.id}`}>{time(row.asked_at)}</Link> }, { head: "Of", cell: (row) => Object.keys(row.lines[0]?.weights ?? {}).join(", ") }, { head: "Days", cell: (row) => `${row.start} to ${row.end}` }]} />
        )}</Loaded>
      </Panel>
    </Screen>
  );
}

function Found({ plan }: { plan: Plan }) {
  const names = Object.keys(plan.lines[0]?.weights ?? {});
  const equal = plan.lines[0];
  return (
    <Result title={`Plan for ${names.join(", ")}`} facts={{ costs: equal?.costs ?? null, share: true, costParts: "Of equal parts, as a part of the money. The table has the others.", trades: equal?.changes ?? null, tradeWord: "Times it chose again", tradeParts: "Of equal parts", trials: plan.lines.length }}>
      <p>{plan.start} to {plan.end}. At most {share(plan.each)} for each one and {share(plan.total)} together, from your risk limits. The rest stays as cash.</p>
      <Table caption="How each way would have done, after costs" showCaption rows={plan.lines} id={(row) => row.method} empty=""
        columns={[
          { head: "Way", cell: (row) => WAYS[row.method] }, { head: "Return", right: true, cell: (row) => share(row.total_return) }, { head: "Volatility for one year", right: true, cell: (row) => share(row.yearly_volatility) },
          { head: "Largest fall", right: true, cell: (row) => share(row.largest_fall) }, { head: "Sharpe ratio", right: true, cell: (row) => plain(row.sharpe) }, { head: "95% range", right: true, cell: (row) => range(row.sharpe_range, plain) },
          { head: "Costs", right: true, cell: (row) => share(row.costs) }, { head: "Traded", right: true, cell: (row) => share(row.turnover) }, { head: "Times it chose", right: true, cell: (row) => row.changes },
        ]} />
      <Table caption="Parts of the money now" showCaption rows={plan.lines} id={(row) => row.method} empty=""
        columns={[{ head: "Way", cell: (row) => WAYS[row.method] }, ...names.map((name) => ({ head: name, right: true, cell: (row: Line) => share(row.weights[name]) })), { head: "Cash", right: true, cell: (row) => share(row.cash) }]} />
      <Table caption="Parts of the risk" showCaption rows={plan.lines} id={(row) => row.method} empty=""
        columns={[{ head: "Way", cell: (row) => WAYS[row.method] }, ...names.map((name) => ({ head: name, right: true, cell: (row: Line) => share(row.risk_shares[name]) }))]} />
      <Notes notes={plan.notes} />
      <Origin data={plan.data} />
    </Result>
  );
}

const DAY = 86_400_000;
const day = (back: number) => new Date(Date.now() - back * DAY).toISOString().slice(0, 10);

function NewPlan() {
  const [symbols, setSymbols] = useState("");
  const { source } = usePrices();
  const [data, setData] = useState({ start: day(730), end: day(1), source });
  const [total, setTotal] = useState<number | null>(null);
  const [rate, setRate] = useState<number | null>(0.0005);
  const key = useKey();
  const make = useAction(async () => {
    const ids = await instrumentsOf(symbolsIn(symbols));
    const body: Schemas["PlanBody"] = { items: ids.map((id) => ({ kind: "instrument" as const, id })), ...data, prices: "split", total, cost_rate: rate ?? 0, methods: Object.keys(WAYS) as Line["method"][] };
    const plan = await ok(api.POST("/api/v1/portfolio-plans", { params: { header: { "Idempotency-Key": key.of(body) } }, body }));
    key.done();
    go(`/plans?plan=${plan.id}`);
  });
  return (
    <Panel title="New plan">
      <div className="row">
        <TextField label="Symbols" hint="At least two, with commas between them." value={symbols} onChange={setSymbols} autoComplete="off" />
        <TextField type="date" label="First day" value={data.start} onChange={(start) => { setData({ ...data, start }); }} />
        <TextField type="date" label="Last day" value={data.end} max={day(1)} onChange={(end) => { setData({ ...data, end }); }} />
        <TextField label="Source of the prices" value={data.source} onChange={(source) => { setData({ ...data, source }); }} />
        <NumberField label="Most money to use" hint="0.5 is one half. Empty uses your risk limits, and it can only be less than they allow." required={false} min={0} max={1} value={total} onChange={setTotal} />
        <NumberField label="Costs of a trade" hint="0.0005 is 0.05%." min={0} max={0.1} value={rate} onChange={setRate} />
      </div>
      {make.error ? <ProblemNote error={make.error} /> : null}
      <Button look="main" busy={make.busy} disabled={make.busy || symbolsIn(symbols).length < 2 || rate === null} onClick={() => { void make.run(); }}>Compare</Button>
    </Panel>
  );
}
