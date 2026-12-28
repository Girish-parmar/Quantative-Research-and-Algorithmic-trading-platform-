import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { sum } from "../../shared/exact";
import { money, number, price } from "../../shared/format";
import { NumberField } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { age } from "../../shared/prices";
import { go } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useKey } from "../../shared/useKey";
import { instrumentsOf, symbolsIn, useSymbols } from "../../shared/useSymbols";
import { useMay } from "../auth/session";
import { useTotals, type Value, WithAccount } from "./accounts";
import { amount, Performance, Trades } from "./Performance";
import { TotalsPanel } from "./TotalsPanel";
import { ValueChart } from "./ValueChart";
import { useVersionNames } from "./versions";

export default function PortfolioScreen() {
  const mayTrade = useMay("trade");
  return (
    <Screen title="Portfolio" about="What each account holds, and every line that changed it.">
      <WithAccount>{(account) => <OneAccount key={account.id} id={account.id} />}</WithAccount>
      {mayTrade ? <OpenAccount /> : null}
    </Screen>
  );
}

function OneAccount({ id }: { id: string }) {
  const totals = useTotals(id);
  const mayTrade = useMay("trade");
  const mayCorrect = useMay("manage_brokers");
  return (
    <>
      <Loaded from={totals}>{(found) => (
        <>
          <Summary value={found.value} />
          <Held value={found.value} />
          <TotalsPanel totals={found} />
        </>
      )}</Loaded>
      <Panel><ValueChart id={id} /></Panel>
      <Performance id={id} />
      <Trades id={id} />
      <Ledger id={id} />
      {mayTrade ? <Deposit id={id} /> : null}
      {mayCorrect ? <Correction id={id} /> : null}
    </>
  );
}

export function Summary({ value, children }: { value: Value; children?: ReactNode }) {
  const { time } = useDisplay();
  const without = value.held.filter((item) => item.price === null).map((item) => item.symbol);
  return (
    <Panel title="Account" side={<p className="small">As of {time(value.as_of)}</p>}>
      <dl className="facts">
        <div><dt>Value</dt><dd>{value.equity === null ? "Not known" : money(value.equity)}</dd><dd className="small">{value.equity === null ? `No price for ${without.join(", ")}` : "Cash and holdings"}</dd></div>
        <div><dt>Cash</dt><dd>{money(value.cash)}</dd><dd className="small">{money(value.deposits)} paid in</dd></div>
        <div><dt>Open profit</dt><dd>{value.open_profit === null ? "Not known" : amount(value.open_profit)}</dd><dd className="small">Of what is held now</dd></div>
        <div><dt>Closed profit</dt><dd>{amount(value.closed_profit)}</dd><dd className="small">Before {money(value.fees)} fees</dd></div>
      </dl>
      {value.fills_without_fees > 0 ? <Note kind="warn">The broker has not told the fees of {value.fills_without_fees} {value.fills_without_fees === 1 ? "trade" : "trades"} yet.</Note> : null}
      {children}
    </Panel>
  );
}

function Held({ value }: { value: Value }) {
  const nameOf = useVersionNames(value.held.flatMap((item) => item.strategy_version_id ?? []));
  // A share only has a delta. This table is for what an option adds.
  const moving = value.greeks.filter((item) => item.gamma === null || Number(item.gamma) !== 0);
  const symbol = useSymbols(moving.map((item) => item.underlying_id));
  const greek = (part: string | null) => (part === null ? "missing" : number(part, 2));
  return (
    <Panel title="Holdings">
      <Table caption="Holdings" rows={value.held} id={(row) => `${row.instrument_id} ${row.strategy_version_id ?? ""}`} empty="Nothing is held."
        columns={[
          { head: "Symbol", cell: (row) => <strong>{row.symbol}</strong> }, { head: "Strategy", cell: (row) => nameOf(row.strategy_version_id) }, { head: "Quantity", right: true, cell: (row) => number(row.quantity, 8) },
          { head: "Average price", right: true, cell: (row) => price(row.average_price) }, { head: "Price", right: true, cell: (row) => (row.price === null ? "missing" : <>{price(row.price)}<br /><span className="small">{age(row.priced_at)}</span></>) },
          { head: "Value", right: true, cell: (row) => amount(row.value) }, { head: "Open profit", right: true, cell: (row) => amount(row.open_profit) },
        ]} />
      {moving.length > 0 ? (
        <Table caption="How the options move" showCaption rows={moving} id={(row) => row.underlying_id} empty=""
          columns={[
            { head: "Underlying", cell: (row) => symbol(row.underlying_id) }, { head: "Delta (shares)", right: true, cell: (row) => greek(row.delta) }, { head: "Gamma", right: true, cell: (row) => greek(row.gamma) },
            { head: "Theta (one day)", right: true, cell: (row) => greek(row.theta) }, { head: "Vega (one point)", right: true, cell: (row) => greek(row.vega) },
          ]} />
      ) : null}
    </Panel>
  );
}

type Line = Schemas["LedgerView"];
const KINDS: Record<Line["kind"], string> = {
  deposit: "Paid in or out", fill: "Trade", fee: "Fees", dividend: "Dividend", interest: "Interest", split: "Split", cash_for_fraction: "Cash for a part of a share",
  assignment: "Assignment", exercise: "Exercise", expiry: "Expiry", correction: "Correction",
};
const cashOf = (line: Line) => sum(line.entries.filter((entry) => entry.book === "cash").map((entry) => entry.amount));

function Ledger({ id }: { id: string }) {
  const { time } = useDisplay();
  const [newest, setNewest] = useState(50);
  const lines = useData(["portfolio", "ledger", id, newest], () => ok(api.GET("/api/v1/portfolio/{account_id}/ledger", { params: { path: { account_id: id }, query: { newest } } })), { placeholderData: (old) => old });
  const symbol = useSymbols((lines.data ?? []).flatMap((line) => line.instrument_id ?? []));
  return (
    <Panel title="Ledger">
      <p>A line is never changed or deleted. A mistake gets a correction as its own line.</p>
      <Loaded from={lines}>{(rows) => (
        <>
          <Table caption="Ledger" rows={[...rows].reverse()} id={(row) => String(row.number)} empty="There is no line yet."
            columns={[
              { head: "Number", right: true, cell: (row) => row.number }, { head: "Time", cell: (row) => time(row.at) }, { head: "Kind", cell: (row) => KINDS[row.kind] }, { head: "Symbol", cell: (row) => (row.instrument_id ? symbol(row.instrument_id) : "–") },
              { head: "Quantity", right: true, cell: (row) => (row.quantity === null ? "–" : number(row.quantity, 8)) }, { head: "Price", right: true, cell: (row) => (row.price === null ? "–" : price(row.price)) },
              { head: "Cash", right: true, cell: (row) => amount(cashOf(row)) }, { head: "Reference", cell: (row) => <>{row.reason ? <>{row.reason}<br /></> : null}<span className="small">{row.reference}</span></> },
            ]} />
          {rows.length === newest && newest < 1000 ? <Button onClick={() => { setNewest(1000); }}>Show up to 1,000 lines</Button> : null}
        </>
      )}</Loaded>
    </Panel>
  );
}

function OpenAccount() {
  const queries = useQueryClient();
  const [name, setName] = useState("");
  const open = useAction(async () => {
    const made = await ok(api.POST("/api/v1/portfolio", { body: { name } }));
    setName("");
    await queries.invalidateQueries({ queryKey: ["portfolio", "accounts"] });
    go(`/portfolio?account=${made.id}`);
  });
  return (
    <Panel title="Open a paper account">
      <p>It holds no real money. Live accounts cannot be opened here.</p>
      <TextField label="Name of the account" value={name} onChange={setName} maxLength={100} />
      {open.error ? <ProblemNote error={open.error} /> : null}
      <Button busy={open.busy} disabled={open.busy || name.trim() === ""} onClick={() => { void open.run(); }}>Open it</Button>
    </Panel>
  );
}

function Deposit({ id }: { id: string }) {
  const queries = useQueryClient();
  const [value, setValue] = useState<number | null>(null);
  const key = useKey();
  const pay = useAction(async () => {
    const wish = String(value);
    await ok(api.POST("/api/v1/portfolio/{account_id}/deposits", { params: { path: { account_id: id } }, body: { amount: wish, reference: key.of([id, wish]) } }));
    key.done();
    setValue(null);
    await queries.invalidateQueries({ queryKey: ["portfolio"] });
  });
  return (
    <Panel title="Pay in paper money">
      <NumberField label="Amount" unit="In dollars. A minus takes money out." value={value} onChange={setValue} required={false} />
      {pay.error ? <ProblemNote error={pay.error} /> : null}
      <Button busy={pay.busy} disabled={pay.busy || !value} onClick={() => { void pay.run(); }}>Pay in</Button>
    </Panel>
  );
}

/** Only for a difference that was seen at the broker. It stays visible for ever. */
function Correction({ id }: { id: string }) {
  const queries = useQueryClient();
  const [wish, setWish] = useState<{ symbol: string; quantity: number | null; amount: number | null; reason: string }>({ symbol: "", quantity: null, amount: null, reason: "" });
  const key = useKey();
  const fix = useAction(async () => {
    const [instrument_id = null] = wish.symbol.trim() ? await instrumentsOf(symbolsIn(wish.symbol)) : [];
    await ok(api.POST("/api/v1/portfolio/{account_id}/corrections", {
      params: { path: { account_id: id } }, body: { reference: key.of([id, wish]), reason: wish.reason, instrument_id, quantity: String(wish.quantity ?? 0), amount: String(wish.amount ?? 0) },
    }));
    key.done();
    setWish({ symbol: "", quantity: null, amount: null, reason: "" });
    await queries.invalidateQueries({ queryKey: ["portfolio"] });
  });
  return (
    <Panel title="Correct the ledger">
      <p>Use this only when the broker shows something else. Write what you saw.</p>
      <div className="row">
        <TextField label="Symbol" hint="Empty for money only." value={wish.symbol} onChange={(symbol) => { setWish({ ...wish, symbol }); }} autoComplete="off" />
        <NumberField label="Change of the quantity" required={false} value={wish.quantity} onChange={(quantity) => { setWish({ ...wish, quantity }); }} />
        <NumberField label="Change of the money" unit="In dollars." required={false} value={wish.amount} onChange={(next) => { setWish({ ...wish, amount: next }); }} />
        <TextField label="Reason" value={wish.reason} onChange={(reason) => { setWish({ ...wish, reason }); }} maxLength={500} />
      </div>
      {fix.error ? <ProblemNote error={fix.error} /> : null}
      <Button busy={fix.busy} disabled={fix.busy || wish.reason.trim() === "" || (!wish.quantity && !wish.amount)} onClick={() => { void fix.run(); }}>Add the correction</Button>
    </Panel>
  );
}
