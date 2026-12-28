import { api, ok } from "../../shared/api";
import { Link } from "../../shared/router";
import { Panel } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useMay, usePrices } from "../auth/session";
import { useAccounts } from "../portfolio/accounts";

/** What is still missing before a strategy can trade on paper. It goes away when one does. */
export function FirstSteps() {
  const mayTrade = useMay("trade");
  const isSample = usePrices().source === "sample";
  const accounts = useAccounts().data;
  const id = accounts?.[0]?.id ?? "";
  const brokers = useData(["brokers", "list"], () => ok(api.GET("/api/v1/brokers"))).data;
  const strategies = useData(["strategies"], () => ok(api.GET("/api/v1/strategies"))).data;
  const params = { params: { path: { account_id: id } } };
  const value = useData(["portfolio", "value", id], () => ok(api.GET("/api/v1/portfolio/{account_id}", params)), { enabled: id !== "" }).data;
  const runs = useData(["strategies", "deployments", id], () => ok(api.GET("/api/v1/strategies/deployments", { params: { query: { account_id: id } } })), { enabled: id !== "" }).data;
  if (!mayTrade || !accounts || !brokers || !strategies || (id !== "" && (!value || !runs)) || runs?.length) return null;
  const states = new Set(strategies.map((item) => item.state));
  const steps: [boolean, string, string, string][] = [
    [id !== "", "/portfolio", "Open a paper account", "It holds no real money."],
    [brokers.some((item) => item.account_id === id), "/brokers", "Connect a broker", "The simulated broker needs no login."],
    [Number(value?.deposits ?? 0) !== 0, "/brokers", "Write the money of the broker into the books", "Strategies count with it."],
    [strategies.length > 0, "/strategies/new", "Build a strategy", isSample ? "There is an example that you can fill in." : "Say when to enter and when to exit."],
    [["validated", "paper", "awaiting_approval"].some((state) => states.has(state as never)), "/research", "Test it: a whole backtest, all pass marks, and the one final test", "Most ideas do not pass. That is the purpose."],
    [false, "/strategies", "Start it on paper", "Open the strategy that passed. It trades only while the market is open."],
  ];
  const next = steps.findIndex(([done]) => !done);
  return (
    <Panel title="First steps">
      <ol className="steps">
        {steps.map(([done, to, text, more], place) => (
          <li key={text} aria-current={place === next ? "step" : undefined}>
            <Link to={to}>{text}</Link> <strong>{done ? "✓ Done" : place === next ? "Next" : ""}</strong><br /><span className="small">{more}</span>
          </li>
        ))}
      </ol>
    </Panel>
  );
}
