import { useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { money, number, price } from "../../shared/format";
import { Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { Mode } from "../../shared/Mode";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, TextField, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useKey } from "../../shared/useKey";
import { useMay } from "../auth/session";
import { WithAccount } from "../portfolio/accounts";

type Broker = Schemas["BrokerName"];
type Field = { name: string; label: string; hint: string; secret?: boolean };
/** What each broker needs. Nothing of it is ever sent back by the server. */
const BROKERS: Record<Broker, { title: string; about: string; fields: readonly Field[] }> = {
  simulated: { title: "Simulated broker", about: "Runs on this computer. It needs no account anywhere.", fields: [{ name: "cash", label: "Cash to begin with", hint: "In dollars, such as 100000." }] },
  alpaca: {
    title: "Alpaca, paper account", about: "Make the keys on the website of Alpaca, in its paper account. Keys of a live account are refused.",
    fields: [{ name: "key", label: "Key ID", hint: "Begins with PK.", secret: true }, { name: "secret", label: "Secret key", hint: "Alpaca shows it only once.", secret: true }],
  },
  ibkr: { title: "Interactive Brokers, paper account", about: "IB Gateway must run and be logged in to the paper account.", fields: [{ name: "account", label: "Paper account number", hint: "Begins with DU." }] },
};
const NAMES = Object.entries(BROKERS).map(([name, { title }]) => [name, title] as const);

export default function BrokersScreen() {
  return (
    <Screen title="Brokers" about="Only paper accounts can be connected. Live accounts are refused.">
      <WithAccount>{(account) => <One key={account.id} id={account.id} />}</WithAccount>
    </Screen>
  );
}

function One({ id }: { id: string }) {
  const mayManage = useMay("manage_brokers");
  const connections = useData(["brokers", "list"], () => ok(api.GET("/api/v1/brokers")));
  return (
    <Loaded from={connections}>{(all) => {
      const now = all.find((item) => item.account_id === id);
      return (
        <>
          {now ? <Connection id={id} now={now} mayManage={mayManage} /> : <Panel title="Connection"><Note>This account has no broker, so it cannot trade.</Note></Panel>}
          {mayManage ? <Connect key={now?.connected_at} id={id} replaces={now !== undefined} /> : <Note>Only the owner can connect a broker.</Note>}
        </>
      );
    }}</Loaded>
  );
}

function Connection({ id, now, mayManage }: { id: string; now: Schemas["ConnectionView"]; mayManage: boolean }) {
  const { time } = useDisplay();
  const status = useData(["brokers", "status", id, now.connected_at], () => ok(api.GET("/api/v1/brokers/{account_id}/status", { params: { path: { account_id: id } } })), { refetchInterval: 30_000 });
  return (
    <>
      <Panel title="Connection" side={<Mode mode={now.mode} />}>
        <p><strong>{BROKERS[now.broker].title}</strong>, connected {time(now.connected_at)}. The login is saved encrypted and is never shown again.</p>
        {now.locked ? <Note kind="bad"><strong>Locked by an emergency.</strong> The login was deleted. Connect it again when it is safe.</Note> : null}
        <Loaded from={status}>{({ problem, account }) => (
          <>
            {problem ? <Note kind="bad"><strong>The broker does not answer.</strong> {problem}</Note> : now.locked ? null : <Note kind="good">The broker answers.</Note>}
            {account ? (
              <dl className="facts">
                <div><dt>Value</dt><dd>{money(account.equity)}</dd><dd className="small">As the broker says</dd></div>
                <div><dt>Cash</dt><dd>{money(account.cash)}</dd><dd className="small">{account.currency}</dd></div>
                <div><dt>Trading</dt><dd>{account.trading_blocked ? "Blocked" : "Allowed"}</dd><dd className="small">{account.reason || "By the broker"}</dd></div>
              </dl>
            ) : null}
          </>
        )}</Loaded>
        {status.data?.account ? <Money id={id} cash={status.data.account.cash} isEmpty={status.data.positions.length === 0} /> : null}
        {mayManage ? <Disconnect id={id} /> : null}
      </Panel>
      {status.data?.account ? <Held status={status.data} /> : null}
      <Panel title="What this broker can do">
        <Table caption="What this broker can do" rows={Object.entries(now.capabilities)} id={([name]) => name} empty="It said nothing."
          columns={[{ head: "Ability", cell: ([name]) => words(name) }, { head: "Answer", text: true, cell: ([, value]) => said(value) }]} />
      </Panel>
    </>
  );
}

const words = (name: string) => name.charAt(0).toUpperCase() + name.slice(1).replaceAll("_", " ");
const said = (value: unknown): string => (typeof value === "boolean" ? (value ? "Yes" : "No") : Array.isArray(value) ? value.map(said).join(", ") || "None" : typeof value === "string" || typeof value === "number" ? String(value) : "Not known");

function Held({ status }: { status: Schemas["StatusView"] }) {
  const { time } = useDisplay();
  return (
    <Panel title="At the broker">
      <Table caption="Positions at the broker" showCaption rows={status.positions} id={(row) => row.symbol} empty="Nothing is held there."
        columns={[
          { head: "Symbol", cell: (row) => <strong>{row.symbol}</strong> }, { head: "Quantity", right: true, cell: (row) => number(row.quantity, 8) },
          { head: "Average price", right: true, cell: (row) => (row.average_price === null ? "Not known" : price(row.average_price)) }, { head: "Price", right: true, cell: (row) => (row.price === null ? "Not known" : price(row.price)) },
        ]} />
      <Table caption="Open orders at the broker" showCaption rows={status.open_orders} id={(row) => row.client_order_id} empty="No order is open there."
        columns={[{ head: "Our number", cell: (row) => <code>{row.client_order_id}</code> }, { head: "Limit", right: true, cell: (row) => (row.limit_price === null ? "None" : price(row.limit_price)) }, { head: "Changed", cell: (row) => time(row.updated_at) }]} />
    </Panel>
  );
}

/** What was typed leaves this form as soon as it was sent, also when the broker refuses it. */
function Connect({ id, replaces }: { id: string; replaces: boolean }) {
  const queries = useQueryClient();
  const [broker, setBroker] = useState<Broker>("simulated");
  const [login, setLogin] = useState<Record<string, string>>({});
  const { about, fields } = BROKERS[broker];
  const connect = useAction(async () => {
    const body = { broker, login: Object.fromEntries(fields.map(({ name }) => [name, (login[name] ?? "").trim()])) };
    setLogin({});
    await ok(api.PUT("/api/v1/brokers/{account_id}", { params: { path: { account_id: id } }, body }));
    await queries.invalidateQueries({ queryKey: ["brokers"] });
  });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    void connect.run();
  };
  return (
    <Panel title={replaces ? "Replace the connection" : "Connect a broker"}>
      <form onSubmit={submit} autoComplete="off">
        <Select label="Broker" value={broker} choices={NAMES} onChange={(name) => { setBroker(name as Broker); setLogin({}); }} />
        <p>{about}</p>
        <div className="row">
          {fields.map(({ name, label, hint, secret }) => (
            <TextField key={name} label={label} hint={hint} type={secret ? "password" : "text"} autoComplete={secret ? "new-password" : "off"} spellCheck={false} maxLength={200} required
              value={login[name] ?? ""} onChange={(value) => { setLogin({ ...login, [name]: value }); }} />
          ))}
        </div>
        {connect.error ? <ProblemNote error={connect.error} /> : null}
        <Button type="submit" look="main" busy={connect.busy}>{replaces ? "Replace it" : "Connect"}</Button>
      </form>
    </Panel>
  );
}

/** Strategies use the money in the books of this application, not what the broker says. A new account has none there. */
function Money({ id, cash, isEmpty }: { id: string; cash: string; isEmpty: boolean }) {
  const queries = useQueryClient();
  const key = useKey();
  const mayTrade = useMay("trade");
  const books = useData(["portfolio", "value", id], () => ok(api.GET("/api/v1/portfolio/{account_id}", { params: { path: { account_id: id } } })));
  const take = useAction(async () => {
    await ok(api.POST("/api/v1/portfolio/{account_id}/deposits", { params: { path: { account_id: id } }, body: { amount: cash, reference: key.of([id, "first money"]) } }));
    key.done();
    await queries.invalidateQueries({ queryKey: ["portfolio"] });
  });
  if (!books.data || Number(books.data.deposits) !== 0 || books.data.held.length > 0 || !isEmpty || Number(cash) <= 0) return null;
  return (
    <Note kind="warn">
      <p><strong>The books of this account are still empty, so no strategy can buy anything.</strong> The broker has {money(cash)}. Write it into the books as money that was paid in.</p>
      {take.error ? <ProblemNote error={take.error} /> : null}
      {mayTrade ? <Button look="main" busy={take.busy} onClick={() => { void take.run(); }}>Write {money(cash)} into the books</Button> : null}
    </Note>
  );
}

function Disconnect({ id }: { id: string }) {
  const queries = useQueryClient();
  const [sure, setSure] = useState(false);
  const leave = useAction(async () => {
    await ok(api.DELETE("/api/v1/brokers/{account_id}", { params: { path: { account_id: id } } }));
    await queries.invalidateQueries({ queryKey: ["brokers", "list"] });
  });
  if (!sure) return <Button onClick={() => { setSure(true); }}>Disconnect…</Button>;
  return (
    <>
      <Note kind="warn"><strong>Really disconnect?</strong> The login is deleted. Positions stay at the broker, and this application no longer protects them.</Note>
      {leave.error ? <ProblemNote error={leave.error} /> : null}
      <div className="actions">
        <Button look="danger" busy={leave.busy} onClick={() => { void leave.run(); }}>Disconnect now</Button>
        <Button disabled={leave.busy} onClick={() => { setSure(false); }}>Keep it</Button>
      </div>
    </>
  );
}
