import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { number, percent } from "../../shared/format";
import { Select } from "../../shared/inputs";
import { LineChart } from "../../shared/LineChart";
import { Loaded } from "../../shared/Loaded";
import { ADJUSTED } from "../../shared/PriceChoice";
import { age } from "../../shared/prices";
import { RangeChart } from "../../shared/RangeChart";
import { go, useSearch } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, Screen, TextField } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { usePrices } from "../auth/session";
import { words } from "../strategies/blocks";
import { aboutOf, MeasureTable } from "./MeasureTable";
import { TrailChart } from "./TrailChart";

type Chosen = { symbol: string; source: string; prices: string; benchmark: string };
type Ask = { instrument_id: string; query: { source: string; adjustment: Schemas["Adjustment"] } };

export default function AnalyticsScreen() {
  const search = useSearch();
  const read = (name: string, usual: string) => search.get(name) ?? usual;
  const usual = usePrices();
  const chosen: Chosen = { symbol: read("symbol", ""), source: read("source", usual.source), prices: read("prices", usual.prices), benchmark: read("benchmark", "") };
  return (
    <Screen title="Analytics" about="Readings of one symbol. They are for research. None of them says what a price will do.">
      <Choose key={search.toString()} start={chosen} />
      {chosen.symbol ? <Readings key={search.toString()} chosen={chosen} /> : null}
    </Screen>
  );
}

function Choose({ start }: { start: Chosen }) {
  const [wish, setWish] = useState(start);
  const { symbols } = usePrices();
  const put = (part: Partial<Chosen>) => { setWish({ ...wish, ...part }); };
  const show = () => { go(`/analytics?${new URLSearchParams({ ...wish, symbol: wish.symbol.trim().toUpperCase(), benchmark: wish.benchmark.trim().toUpperCase() }).toString()}`); };
  return (
    <Panel>
      <form className="row" onSubmit={(event) => { event.preventDefault(); show(); }}>
        <TextField label="Symbol" hint={`Such as ${symbols.split(", ")[0] ?? ""}.`} value={wish.symbol} onChange={(symbol) => { put({ symbol }); }} autoComplete="off" />
        <TextField label="Source of the prices" hint="Such as sample, alpaca, ibkr or file." value={wish.source} onChange={(source) => { put({ source }); }} />
        <Select label="Adjusted for" value={wish.prices} choices={ADJUSTED} onChange={(prices) => { put({ prices }); }} />
        <TextField label="Benchmark" hint={`For the rotation, such as ${symbols.split(", ")[1] ?? ""}.`} value={wish.benchmark} onChange={(benchmark) => { put({ benchmark }); }} autoComplete="off" />
        <Button type="submit" look="main" disabled={wish.symbol.trim() === ""}>Show the readings</Button>
      </form>
    </Panel>
  );
}

const find = (symbol: string) => () => ok(api.GET("/api/v1/instruments", { params: { query: { symbol } } }));

function Readings({ chosen }: { chosen: Chosen }) {
  const share = useData(["data", "symbol", chosen.symbol], find(chosen.symbol));
  const benchmark = useData(["data", "symbol", chosen.benchmark], find(chosen.benchmark), { enabled: chosen.benchmark !== "" });
  return (
    <Loaded from={share}>{({ id }) => {
      const ask: Ask = { instrument_id: id, query: { source: chosen.source, adjustment: chosen.prices as Schemas["Adjustment"] } };
      return (
        <>
          <Volatility ask={ask} />
          <OpenInterest ask={ask} />
          <Seasons ask={ask} />
          {chosen.benchmark ? <Loaded from={benchmark}>{(other) => <Rotation ask={ask} benchmark={other.id} name={chosen.benchmark} />}</Loaded> : <Panel title="Rotation"><p>Type a benchmark above to compare with it.</p></Panel>}
        </>
      );
    }}</Loaded>
  );
}

const paths = ({ instrument_id, query }: Ask) => ({ params: { path: { instrument_id }, query } });

function Volatility({ ask }: { ask: Ask }) {
  const report = useData(["prices", "volatility", ask], () => ok(api.GET("/api/v1/analytics/volatility/{instrument_id}", paths(ask))));
  const history = useData(["prices", "volatility", "history", ask.instrument_id], () => ok(api.GET("/api/v1/analytics/volatility/{instrument_id}/history", { params: { path: { instrument_id: ask.instrument_id } } })));
  return (
    <Panel title="Volatility">
      <Loaded from={history}>{(days) => (
        <LineChart title="Implied volatility for 30 days" placeName="Day" places={days.map((day) => day.day)} show={percent}
          lines={[{ name: "Implied volatility", values: days.map((day) => day.value) }]} about={aboutDays(days, (day) => day.value === null)} note="A day without usable option prices stays empty." />
      )}</Loaded>
      <Loaded from={report}>{(found) => (
        <>
          <MeasureTable caption="Volatility readings" rows={[
            { measure: found.implied, percent: true }, { measure: found.change, percent: true }, { measure: found.historical, percent: true }, { measure: found.forecast, percent: true }, { measure: found.risk_premium, percent: true },
          ]} />
          <p>{found.place ? `Implied volatility was lower on ${percent(found.place.percentile, 0)} of the last ${String(found.place.count)} days. Lowest ${percent(found.place.lowest)}, median ${percent(found.place.median)}, highest ${percent(found.place.highest)}.` : "Its place in the past year is missing. At least 126 past values are needed."}</p>
          {found.forecast_tests > 0 ? (
            <Table caption="Errors of the forecasts" showCaption rows={Object.entries(found.forecast_errors)} id={([name]) => name} empty=""
              columns={[{ head: "Forecast", cell: ([name]) => words(name) }, { head: `Average error on ${String(found.forecast_tests)} unseen periods (lower is better)`, right: true, cell: ([, error]) => number(error, 4) }]} />
          ) : null}
        </>
      )}</Loaded>
    </Panel>
  );
}

/** The newest day that has numbers says how old the chart is. */
function aboutDays<T extends { source: string | null; available_at: string | null }>(days: readonly T[], isMissing: (day: T) => boolean) {
  const newest = days.findLast((day) => !isMissing(day));
  return { source: newest?.source ?? "none", dataTime: newest?.available_at ?? null, delay: age(newest?.available_at ?? null), missing: days.filter(isMissing).length };
}

const RATIOS = [["ratio_interest", "Open interest"], ["ratio_volume", "Volume"], ["ratio_modified", "Modified"]] as const;

function OpenInterest({ ask }: { ask: Ask }) {
  const report = useData(["prices", "options", ask], () => ok(api.GET("/api/v1/analytics/options/{instrument_id}", paths(ask))));
  const history = useData(["prices", "options", "history", ask.instrument_id], () => ok(api.GET("/api/v1/analytics/options/{instrument_id}/history", { params: { path: { instrument_id: ask.instrument_id } } })));
  return (
    <Panel title="Open interest of options">
      <Loaded from={history}>{(days) => (
        <LineChart title="Put/call ratios" placeName="Day" places={days.map((day) => day.day)} lines={RATIOS.map(([key, name]) => ({ name, values: days.map((day) => day[key]) }))}
          about={aboutDays(days, (day) => RATIOS.some(([key]) => day[key] === null))} note="Open interest is published on the next morning. It does not show who started a trade." />
      )}</Loaded>
      <Loaded from={report}>{(found) => (
        <>
          <MeasureTable caption="Open interest readings" rows={[
            { measure: found.calls }, { measure: found.puts }, { measure: found.ratio_interest }, { measure: found.ratio_volume }, { measure: found.ratio_modified }, { measure: found.trigger, title: "Unwinding" }, { measure: found.combined },
          ]} />
          {Object.keys(found.overlap).length > 0 ? (
            <Table caption="How closely the ratios move together" showCaption rows={Object.entries(found.overlap)} id={([name]) => name} empty=""
              columns={[{ head: "Pair", cell: ([name]) => name.replaceAll("ratio_", "") }, { head: "From −1 to 1", right: true, cell: ([, value]) => (value === null ? "missing" : number(value, 2)) }]} />
          ) : null}
          <p className="small">The ratios share the same open interest. They are not separate proof.</p>
        </>
      )}</Loaded>
    </Panel>
  );
}

const KINDS = ["Month", "Weekday", "Day around month end", "Expiry week"] as const;

function Seasons({ ask }: { ask: Ask }) {
  const [kind, setKind] = useState<string>("Month");
  const report = useData(["prices", "seasons", ask], () => ok(api.GET("/api/v1/analytics/options/{instrument_id}/seasonality", paths(ask))));
  return (
    <Panel title="Seasonality">
      <Loaded from={report}>{(found) => {
        const rows = found.patterns.filter((item) => item.kind === kind);
        return (
          <>
            <Select label="Look at" value={kind} choices={KINDS.map((item) => [item, item] as const)} onChange={setKind} />
            <RangeChart title={`Average return by ${kind.toLowerCase()}`} rowName={kind} show={percent} about={aboutOf(found.today, rows.filter((row) => row.whole.average === null).length)}
              rows={rows.map(({ label, whole }) => ({ name: label, value: whole.average, low: whole.low, high: whole.high, count: whole.count }))}
              note={found.first_day ? `Prices since ${found.first_day}. The line is the 95% range of the average. If it crosses zero, luck alone can explain it.` : "There are not enough prices."} />
            <Table caption="Both halves of the history" showCaption rows={rows} id={(row) => row.label} empty="There are no patterns."
              columns={[
                { head: kind, cell: (row) => row.label },
                { head: "Median", right: true, cell: (row) => shown(row.whole.median) }, { head: "Days or months that rose", right: true, cell: (row) => shown(row.whole.win_rate) },
                { head: "First half", right: true, cell: (row) => shown(row.first_half.average) }, { head: "Second half", right: true, cell: (row) => shown(row.second_half.average) },
                { head: "Chance of luck", right: true, cell: (row) => shown(row.chance) }, { head: "Verdict", cell: (row) => (row.passed ? "Held in both halves" : row.reason || "No clear pattern") },
              ]} />
            <p className="small">{rows[0]?.tested_together ?? 0} patterns were tested together. Some look good by luck alone, so the chance is corrected for that.</p>
            <MeasureTable caption="Season of the next trading day" rows={[{ measure: found.today, title: `Next trading day, ${found.next_day}` }]} />
          </>
        );
      }}</Loaded>
    </Panel>
  );
}

const shown = (value: number | null) => (value === null ? "missing" : percent(value));

function Rotation({ ask, benchmark, name }: { ask: Ask; benchmark: string; name: string }) {
  const { path, query } = paths(ask).params;
  const report = useData(["prices", "rotation", ask, benchmark], () => ok(api.GET("/api/v1/analytics/options/{instrument_id}/rotation", { params: { path, query: { ...query, benchmark_id: benchmark } } })));
  return (
    <Panel title="Rotation">
      <Loaded from={report}>{(found) => (
        <>
          <TrailChart title={`Strength against ${name}`} steps={found.trail} about={aboutOf(found.measure, 0)} note="An open version of the relative rotation graph. Commercial charts show other numbers." />
          <MeasureTable caption="Rotation reading" rows={[{ measure: found.measure }]} />
          {found.past ? (
            <Table caption="After earlier entries into this zone, before costs" showCaption id={([label]) => label} empty=""
              rows={[["This symbol", found.past.asset], ["Benchmark", found.past.benchmark], ["Difference", found.past.difference]] as const}
              columns={[
                { head: "", cell: ([label]) => label }, { head: "Average", right: true, cell: ([, item]) => shown(item.average) }, { head: "Median", right: true, cell: ([, item]) => shown(item.median) },
                { head: "Range from", right: true, cell: ([, item]) => shown(item.low) }, { head: "Range to", right: true, cell: ([, item]) => shown(item.high) }, { head: "Cases", right: true, cell: ([, item]) => item.count },
              ]} />
          ) : <Note>There are not enough earlier cases to compare with.</Note>}
        </>
      )}</Loaded>
    </Panel>
  );
}
