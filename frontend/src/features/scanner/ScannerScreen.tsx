import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { number } from "../../shared/format";
import { Check, Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { ADJUSTED, TIMEFRAMES } from "../../shared/PriceChoice";
import { Table } from "../../shared/Table";
import { Button, Loading, Note, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { instrumentsOf, symbolsIn, useSymbols } from "../../shared/useSymbols";
import { useMay, usePrices } from "../auth/session";
import { ConditionEditor, OperandEditor, PaletteContext } from "../strategies/ConditionEditor";
import { type Condition, newCondition, type Operand } from "../strategies/document";
import { usePalette } from "../strategies/blocks";

type Scan = Schemas["ScanView"];
type Result = Schemas["quantdesk__scanner__api__ResultView"];
type Answer = Schemas["AnswerView"];

export default function ScannerScreen() {
  const scans = useData(["prices", "scans"], () => ok(api.GET("/api/v1/scans")));
  const maySearch = useMay("research");
  const [result, setResult] = useState<{ scan: Scan; found: Result } | null>(null);
  const [open, setOpen] = useState<Scan | null>(null);
  const [saved, setSaved] = useState<Scan | null>(null);
  const { time } = useDisplay();
  const run = useAction(async (scan: Scan) => {
    setResult(null);
    const found = await ok(api.POST("/api/v1/scans/{scan_id}/run", { params: { path: { scan_id: scan.id } } }));
    setResult({ scan, found });
  });
  return (
    <Screen title="Scanner" about="Finds the symbols that meet your conditions now. A result is for research. It is no advice and starts no order.">
      <Panel title="Saved scans">
        <Loaded from={scans}>{(rows) => (
          <Table caption="Saved scans" rows={rows} id={(row) => row.id} empty="There is no saved scan yet."
            columns={[
              { head: "Name", cell: (row) => (maySearch ? <Button look="link" onClick={() => { setSaved(null); setOpen(row); }}>{row.name}</Button> : row.name) },
              { head: "Version", cell: (row) => row.version, right: true },
              { head: "Symbols", cell: (row) => row.instrument_ids.length, right: true },
              { head: "Bars", cell: (row) => TIMEFRAMES.find(([value]) => value === row.timeframe)?.[1] },
              { head: "Prices from", cell: (row) => row.source },
              { head: "Saved", cell: (row) => time(row.created_at) },
              ...(maySearch ? [{ head: "Run", cell: (row: Scan) => <Button busy={run.busy} aria-label={`Run ${row.name}`} onClick={() => { void run.run(row); }}>Run</Button> }] : []),
            ]} />
        )}</Loaded>
        {saved ? <Note kind="good">Saved as {saved.name}, version {saved.version}. You can run it now.</Note> : null}
        {run.busy ? <Loading /> : null}
        {run.error ? <ProblemNote error={run.error} /> : null}
      </Panel>
      {result ? <Answers key={result.found.as_of} {...result} /> : null}
      {maySearch ? <ScanEditor key={open?.id ?? "new"} start={open} saved={(scan) => { setSaved(scan); setOpen(scan); }} /> : null}
    </Screen>
  );
}

/** What was asked, both numbers and what became of it. Nothing is hidden behind a score. */
function Checks({ answer }: { answer: Answer }) {
  const show = (value: number | null) => (value === null ? "missing" : number(value, 4));
  return (
    <ul className="checks">
      {answer.checks.map((check) => (
        <li key={check.text}>{check.met === null ? "?" : check.met ? "✓" : "✕"} {check.text} <span className="small">({show(check.left)} and {show(check.right)})</span></li>
      ))}
    </ul>
  );
}

function Answers({ scan, found }: { scan: Scan; found: Result }) {
  const { time } = useDisplay();
  const symbol = useSymbols([...found.matches, ...found.others].map((item) => item.instrument_id).concat(found.unfinished));
  const columns = [
    { head: "Symbol", cell: (row: Answer) => <strong>{symbol(row.instrument_id)}</strong> },
    ...(scan.rank_by === null ? [] : [{ head: "Order", right: true, cell: (row: Answer) => (row.rank_value === null ? "missing" : number(row.rank_value, 4)) }]),
    { head: "Checks", cell: (row: Answer) => <Checks answer={row} /> },
    { head: "Newest bar began", cell: (row: Answer) => <>{row.bar_time ? time(row.bar_time) : "unknown"}{row.delayed ? <strong> · delayed</strong> : null}</> },
  ];
  const known = found.others.filter((item) => item.met === false), unknown = found.others.filter((item) => item.met !== false);
  return (
    <Panel title={`Result of ${scan.name}`} side={<p className="small">As of {time(found.as_of)} · {number(found.seconds, 1)} seconds · for research only</p>}>
      <Table caption="Symbols that meet the conditions" showCaption columns={columns} rows={found.matches} id={(row) => row.instrument_id} empty="No symbol meets the conditions." />
      {unknown.length > 0 ? (
        <>
          <Note kind="warn">For {unknown.length} {unknown.length === 1 ? "symbol" : "symbols"} there is no answer, because data is missing. That is not the same as “no”.</Note>
          <Table caption="Symbols without an answer" showCaption rows={unknown} id={(row) => row.instrument_id} empty=""
            columns={[columns[0] as (typeof columns)[0], { head: "Why", cell: (row) => row.reason }]} />
        </>
      ) : null}
      {found.unfinished.length > 0 ? <Note kind="warn">The time was over before these were checked: {found.unfinished.map(symbol).join(", ")}.</Note> : null}
      {known.length > 0 ? (
        <details><summary>{known.length} that do not meet them</summary><Table caption="Symbols that do not meet the conditions" columns={columns} rows={known} id={(row) => row.instrument_id} empty="" /></details>
      ) : null}
    </Panel>
  );
}

function ScanEditor({ start, saved }: { start: Scan | null; saved: (scan: Scan) => void }) {
  const queries = useQueryClient();
  const { from, palette } = usePalette({ held: false });
  const symbolOf = useSymbols(start?.instrument_ids ?? []);
  const [name, setName] = useState(start?.name ?? "");
  const [typed, setTyped] = useState<string | null>(null);
  const symbols = typed ?? (start?.instrument_ids ?? []).map(symbolOf).join(", ");
  const [condition, setCondition] = useState<Condition>(() => (start ? (start.condition as Condition) : newCondition()));
  const [rank, setRank] = useState<Operand | undefined>(() => (start?.rank_by === null || !start ? undefined : (start.rank_by as Operand)));
  const [highest, setHighest] = useState(start?.highest_first ?? true);
  const usual = usePrices();
  const [data, setData] = useState({ timeframe: start?.timeframe ?? "1d", source: start?.source ?? usual.source, prices: start?.prices ?? usual.prices });
  const save = useAction(async () => {
    const instrument_ids = typed === null && start ? start.instrument_ids : await instrumentsOf(symbolsIn(symbols));
    const body = { name, condition, rank_by: (rank ?? null) as Schemas["ScanBody"]["rank_by"], highest_first: highest, instrument_ids, definitions: [], values: {}, ...data } as Schemas["ScanBody"];
    const scan = await ok(api.POST("/api/v1/scans", { body }));
    await queries.invalidateQueries({ queryKey: ["prices", "scans"] });
    saved(scan);
  });
  return (
    <Panel title={start ? `Change ${start.name}` : "New scan"}>
      <Loaded from={from}>{() => (
        <PaletteContext value={palette}>
          <div className="row">
            <TextField label="Name of the scan" hint="The same name makes a new version." value={name} onChange={setName} maxLength={100} />
            <TextField label="Symbols" hint={`Separate them with commas, such as ${usual.symbols}.`} value={symbols} onChange={setTyped} autoComplete="off" />
            <Select label="Bars" value={data.timeframe} choices={TIMEFRAMES} onChange={(timeframe) => { setData({ ...data, timeframe: timeframe as Scan["timeframe"] }); }} />
            <TextField label="Source of the prices" hint="Such as sample, alpaca, ibkr or file." value={data.source} onChange={(source) => { setData({ ...data, source }); }} />
            <Select label="Adjusted for" value={data.prices} choices={ADJUSTED} onChange={(prices) => { setData({ ...data, prices }); }} />
          </div>
          <ConditionEditor label="Find symbols where" value={condition} onChange={setCondition} />
          <Check label="Put the results in order by a value" checked={rank !== undefined} onChange={(on) => { setRank(on ? { price: "volume" } : undefined); }} />
          {rank === undefined ? null : (
            <div className="row">
              <OperandEditor label="Order by" value={rank} onChange={setRank} />
              <Select label="First" value={String(highest)} choices={[["true", "the highest"], ["false", "the lowest"]]} onChange={(next) => { setHighest(next === "true"); }} />
            </div>
          )}
          {save.error ? <ProblemNote error={save.error} /> : null}
          <Button look="main" busy={save.busy} disabled={save.busy || name.trim() === ""} onClick={() => { void save.run(); }}>Save the scan</Button>
        </PaletteContext>
      )}</Loaded>
    </Panel>
  );
}
