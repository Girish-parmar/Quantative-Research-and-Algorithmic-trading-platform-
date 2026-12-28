import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, ok } from "../../shared/api";
import { number, price } from "../../shared/format";
import { Loaded } from "../../shared/Loaded";
import { Mode } from "../../shared/Mode";
import { Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useSymbols } from "../../shared/useSymbols";
import { useMay } from "../auth/session";
import { WithAccount } from "../portfolio/accounts";
import { useVersionNames } from "../portfolio/versions";
import { type Order, PURPOSES, SIDES, STATES } from "./words";

export default function OrdersScreen() {
  return (
    <Screen title="Orders" about="Every order comes from a strategy and was looked at by risk. No order can be made here.">
      <WithAccount>{(account) => <Orders key={account.id} id={account.id} />}</WithAccount>
    </Screen>
  );
}

function Orders({ id }: { id: string }) {
  const { time } = useDisplay();
  const orders = useData(["orders", "list", id], () => ok(api.GET("/api/v1/orders", { params: { query: { account_id: id, limit: 200 } } })));
  const symbol = useSymbols((orders.data ?? []).flatMap((order) => order.legs.map((leg) => leg.instrument_id)));
  const nameOf = useVersionNames((orders.data ?? []).map((order) => order.strategy_version_id));
  const columns = [
    { head: "Made", cell: (row: Order) => <Link to={`/orders/${row.client_order_id}`}>{time(row.created_at)}</Link> }, { head: "Money", cell: (row: Order) => <Mode mode={row.mode} /> },
    { head: "Order", cell: (row: Order) => <Legs order={row} symbol={symbol} /> }, { head: "Strategy", cell: (row: Order) => <>{nameOf(row.strategy_version_id)}<br /><span className="small">{PURPOSES[row.purpose] ?? row.purpose}</span></> },
    { head: "State", text: true, cell: (row: Order) => <><strong>{STATES[row.state]}</strong>{row.cancel_asked && row.is_open ? <><br /><span className="small">Cancel was asked</span></> : null}{row.reason ? <><br /><span className="small">{row.reason}</span></> : null}</> },
  ];
  return (
    <Loaded from={orders}>{(all) => {
      const waiting = all.filter((order) => order.state === "waiting_for_owner");
      const open = all.filter((order) => order.is_open && order.state !== "waiting_for_owner");
      return (
        <>
          {waiting.map((order) => <Question key={order.client_order_id} order={order} symbol={symbol} strategy={nameOf(order.strategy_version_id)} />)}
          <Panel title="Open orders">
            <Table caption="Open orders" rows={open} id={(row) => row.client_order_id} empty="No order is open." columns={[...columns, { head: "Stop it", cell: (row) => <Cancel order={row} /> }]} />
          </Panel>
          <Check id={id} />
          <Panel title="Ended orders">
            <Table caption="Ended orders" rows={all.filter((order) => !order.is_open)} id={(row) => row.client_order_id} empty="No order has ended yet." columns={columns} />
            {all.length === 200 ? <p className="small">The newest 200 orders are shown.</p> : null}
          </Panel>
        </>
      );
    }}</Loaded>
  );
}

export const Legs = ({ order, symbol }: { order: Order; symbol: (id: string) => string }) => (
  <>
    {order.legs.map((leg) => <span key={leg.instrument_id} className="leg"><strong>{SIDES[leg.side]} {number(leg.quantity, 8)} {symbol(leg.instrument_id)}</strong> <span className="small">{number(leg.filled, 8)} filled</span></span>)}
    <span className="small">{order.limit_price === null ? "No limit price" : `Limit ${price(order.limit_price)}`}</span>
  </>
);

/** One order that waits for the owner. The words, the frame and the button say whether the money is real. */
function Question({ order, symbol, strategy }: { order: Order; symbol: (id: string) => string; strategy: string }) {
  const { time } = useDisplay();
  const queries = useQueryClient();
  const mayApprove = useMay("manage_brokers");
  const mayTrade = useMay("trade");
  const live = order.mode === "live";
  const late = usePast(order.approve_until);
  const path = { params: { path: { client_order_id: order.client_order_id } } };
  const answer = useAction(async (yes: boolean) => {
    await ok(yes ? api.POST("/api/v1/orders/{client_order_id}/approve", path) : api.POST("/api/v1/orders/{client_order_id}/decline", path));
    await queries.invalidateQueries({ queryKey: ["orders"] });
  });
  return (
    <Panel title={live ? "Send this LIVE order?" : "Send this paper order?"} className={`ask ${order.mode}`} side={<Mode mode={order.mode} />}>
      <p className="wish"><Legs order={order} symbol={symbol} /></p>
      <p>From {strategy}, {(PURPOSES[order.purpose] ?? order.purpose).toLowerCase()}. <Link to={`/orders/${order.client_order_id}`}>See everything about it</Link></p>
      {order.is_approved ? <Note kind="good"><strong>Approved.</strong> Risk looks at it once more with new prices, and then it is sent.</Note> : (
        <>
          {late ? <Note kind="warn"><strong>Too late to approve it.</strong> It ends by itself.</Note> : <p>Answer before {time(order.approve_until)}. After that it ends by itself.</p>}
          <div className="actions">
            {late ? null : mayApprove ? <Button look={live ? "danger" : "main"} busy={answer.busy} onClick={() => { void answer.run(true); }}>{live ? "Send it with REAL money" : "Send the paper order"}</Button> : <Note>Only the owner can approve it.</Note>}
            {mayTrade ? <Button disabled={answer.busy} onClick={() => { void answer.run(false); }}>Decline it</Button> : null}
          </div>
        </>
      )}
      {answer.error ? <ProblemNote error={answer.error} /> : null}
    </Panel>
  );
}

/** True as soon as this moment is over. */
function usePast(moment: string | null): boolean {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => { setNow(Date.now()); }, 1_000);
    return () => { clearInterval(timer); };
  }, []);
  return moment !== null && now >= Date.parse(moment);
}

export function Cancel({ order }: { order: Order }) {
  const queries = useQueryClient();
  const mayTrade = useMay("trade");
  const cancel = useAction(async () => {
    await ok(api.POST("/api/v1/orders/{client_order_id}/cancel", { params: { path: { client_order_id: order.client_order_id } } }));
    await queries.invalidateQueries({ queryKey: ["orders"] });
  });
  if (!mayTrade || !order.is_open) return "–";
  return (
    <>
      <Button busy={cancel.busy} disabled={cancel.busy || order.cancel_asked} onClick={() => { void cancel.run(); }}>Cancel</Button>
      {cancel.error ? <ProblemNote error={cancel.error} /> : null}
    </>
  );
}

function Check({ id }: { id: string }) {
  const { time } = useDisplay();
  const check = useData(["orders", "check", id], () => ok(api.GET("/api/v1/orders/checks/{account_id}", { params: { path: { account_id: id } } })));
  return (
    <Panel title="Our records and the broker">
      <Loaded from={check}>{(found) => {
        if (found.at === null) return <Note kind="warn">They were not compared yet. Until then nothing new begins.</Note>;
        if (found.agrees) return <Note kind="good">They agreed at {time(found.at)}.</Note>;
        return (
          <>
            <Note kind="bad"><strong>They did not agree at {time(found.at)}.</strong> Nothing new begins until they agree again.</Note>
            <Table caption="Differences" rows={found.findings} id={(row) => `${row.problem} ${row.subject}`} empty=""
              columns={[{ head: "What", cell: (row) => row.text }, { head: "Of", cell: (row) => row.subject || "–" }, { head: "Ours", right: true, cell: (row) => (row.ours === null ? "–" : number(row.ours, 8)) }, { head: "Broker", right: true, cell: (row) => (row.theirs === null ? "–" : number(row.theirs, 8)) }]} />
          </>
        );
      }}</Loaded>
    </Panel>
  );
}
