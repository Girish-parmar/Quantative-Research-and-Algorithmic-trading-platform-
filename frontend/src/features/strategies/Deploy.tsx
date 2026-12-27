import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { NumberField, Select } from "../../shared/inputs";
import { Loaded } from "../../shared/Loaded";
import { Link } from "../../shared/router";
import { Button, Panel, ProblemNote, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useSets } from "../parameters/sets";

/** Paper trading only. The same key goes with every try, so a second click cannot start it twice. */
export function Deploy({ version }: { version: Schemas["VersionView"] }) {
  const queries = useQueryClient();
  const accounts = useData(["portfolio", "accounts"], () => ok(api.GET("/api/v1/portfolio")));
  const sets = useSets(version.id);
  const [accountId, setAccount] = useState("");
  const [setId, setSet] = useState("");
  const [capital, setCapital] = useState<number | null>(null);
  const [key] = useState(() => crypto.randomUUID());
  const start = useAction(async () => {
    const values = sets.data?.find((item) => item.id === setId)?.values ?? {};
    await ok(api.POST("/api/v1/strategies/deployments", {
      params: { header: { "Idempotency-Key": key } }, body: { version_id: version.id, account_id: accountId, capital: String(capital), values },
    }));
    await queries.invalidateQueries({ queryKey: ["strategies"] });
  });
  const known = accounts.data?.find((item) => item.id === accountId);
  const running = useData(["strategies", "deployments", accountId], () => ok(api.GET("/api/v1/strategies/deployments", { params: { query: { account_id: accountId } } })), { enabled: accountId !== "" });
  const here = running.data?.find((item) => item.version_id === version.id && item.stage !== "stopped");
  return (
    <Panel title="Start paper trading">
      <Loaded from={accounts}>{(all) => (all.length === 0 ? <p>There is no paper account yet. <Link to="/portfolio">Open one</Link>.</p> : (
        <>
          <div className="row">
            <Select label="Paper account" value={accountId} choices={all.map((item) => [item.id, item.name] as const)} onChange={setAccount} />
            <NumberField label="Money for this strategy" unit="In dollars." min={0} value={capital} onChange={setCapital} />
            <Select label="Values" hint="Only the values that passed the final test are accepted." value={setId}
              choices={[["", "The usual values"], ...(sets.data ?? []).map((item) => [item.id, `${item.name}, version ${String(item.version)}`] as const)]} onChange={setSet} />
          </div>
          {here ? <p role="status">It runs on {known?.name} ({here.stage}). <Link to={`/?account=${accountId}`}>See it on the dashboard</Link>.</p> : (
            <Button look="main" busy={start.busy} disabled={start.busy || !accountId || !capital} onClick={() => { void start.run(); }}>Start on paper</Button>
          )}
          {start.error ? <ProblemNote error={start.error} /> : null}
        </>
      ))}</Loaded>
    </Panel>
  );
}
