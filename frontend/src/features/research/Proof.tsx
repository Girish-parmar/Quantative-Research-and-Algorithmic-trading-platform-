import { useQueryClient } from "@tanstack/react-query";
import { api, ok } from "../../shared/api";
import { Loaded } from "../../shared/Loaded";
import { Link } from "../../shared/router";
import { Button, Note, ProblemNote, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useMay } from "../auth/session";
import { STATES } from "../strategies/states";

const STEP = {
  tested: { from: "draft", words: "Use this backtest as proof", reason: "A whole backtest with costs was finished." },
  validated: { from: "tested", words: "Use this final test as proof", reason: "The final test was passed." },
} as const;

/** The server looks at the test again. This button only names it. */
export function Proof({ versionId, evidenceId, to }: { versionId: string; evidenceId: string; to: keyof typeof STEP }) {
  const queries = useQueryClient();
  const mayTrade = useMay("trade");
  const path = { params: { path: { version_id: versionId } } };
  const version = useData(["strategies", "version", versionId], () => ok(api.GET("/api/v1/strategies/versions/{version_id}", path)));
  const move = useAction(async () => {
    await ok(api.POST("/api/v1/strategies/versions/{version_id}/states", { ...path, body: { state: to, reason: STEP[to].reason, evidence_id: evidenceId } }));
    await queries.invalidateQueries({ queryKey: ["strategies"] });
  });
  return (
    <Loaded from={version}>{(found) => (
      <div className="actions">
        <p>{STATES[found.state]}: <Link to={`/strategies/${found.id}`}>{found.name}, version {found.number}</Link></p>
        {mayTrade && found.state === STEP[to].from ? <Button look="main" busy={move.busy} onClick={() => { void move.run(); }}>{STEP[to].words}</Button> : null}
        {to === "validated" && found.state === "draft" ? <Note>First use a whole backtest of this version as proof.</Note> : null}
        {move.error ? <ProblemNote error={move.error} /> : null}
      </div>
    )}</Loaded>
  );
}
