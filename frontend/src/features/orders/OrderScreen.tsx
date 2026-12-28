import { api, ok } from "../../shared/api";
import { Loaded } from "../../shared/Loaded";
import { Mode } from "../../shared/Mode";
import { Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Panel, Screen } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useSymbols } from "../../shared/useSymbols";
import { useVersionNames } from "../portfolio/versions";
import { Rules } from "../risk/Rules";
import { Cancel, Legs } from "./OrdersScreen";
import { PURPOSES, STATES } from "./words";

/** Everything that happened to one order, and what risk said about it. */
export default function OrderScreen({ ids: { id = "" } }: { ids: Record<string, string> }) {
  const { time } = useDisplay();
  const story = useData(["orders", "story", id], () => ok(api.GET("/api/v1/orders/{client_order_id}", { params: { path: { client_order_id: id } } })));
  const account = story.data?.order.account_id;
  const decisions = useData(["risk", "decisions", account ?? ""], () => ok(api.GET("/api/v1/risk/decisions", { params: { query: { ...(account ? { account_id: account } : {}), limit: 500 } } })), { enabled: account !== undefined });
  const symbol = useSymbols(story.data?.order.legs.map((leg) => leg.instrument_id) ?? []);
  const nameOf = useVersionNames(story.data ? [story.data.order.strategy_version_id] : []);
  return (
    <Loaded from={story}>{({ order, events }) => (
      <Screen title="Order" about={`${PURPOSES[order.purpose] ?? order.purpose} of ${nameOf(order.strategy_version_id)}, made ${time(order.created_at)}.`} actions={<Link to={`/orders?account=${order.account_id}`}>All orders</Link>}>
        <Panel title={STATES[order.state]} className={`ask ${order.mode}`} side={<Mode mode={order.mode} />}>
          <p className="wish"><Legs order={order} symbol={symbol} /></p>
          {order.reason ? <p>{order.reason}</p> : null}
          <p className="small">Our number: {order.client_order_id}. Trace ID: {order.trace_id}</p>
          {order.is_open ? <Cancel order={order} /> : null}
        </Panel>
        <Panel title="What happened">
          <Table caption="What happened" rows={events} id={(row) => `${row.at} ${row.state} ${row.text}`} empty="Nothing yet."
            columns={[{ head: "Time", cell: (row) => time(row.at) }, { head: "State", cell: (row) => <strong>{STATES[row.state]}</strong> }, { head: "Told by", cell: (row) => (row.from_broker ? "The broker" : "This application") }, { head: "Note", text: true, cell: (row) => row.text || "–" }]} />
        </Panel>
        <Loaded from={decisions}>{(all) => <>{all.filter((item) => item.trace_id === order.trace_id && item.purpose === order.purpose).map((item) => <Rules key={item.id} decision={item} />)}</>}</Loaded>
      </Screen>
    )}</Loaded>
  );
}
