import { useState } from "react";
import { api, ok, type Schemas } from "../../shared/api";
import { number } from "../../shared/format";
import { Loaded } from "../../shared/Loaded";
import { go, Link } from "../../shared/router";
import { Table } from "../../shared/Table";
import { Button, Note, Panel, ProblemNote, Screen, useAction } from "../../shared/ui";
import { useData } from "../../shared/useData";
import { useDisplay } from "../../shared/useDisplay";
import { useKey } from "../../shared/useKey";
import { useMay } from "../auth/session";
import { factsOf, Job, Notes, Numbers, Origin, plain, range, Result, share, valuesText } from "./parts";
import { Proof } from "./Proof";

type Check = Schemas["quantdesk__validation__api__CheckView"];
type Verdict = Schemas["VerdictView"];

/** Three decimals, or as many as it takes to see that two numbers are not the same. */
const digitsOf = ({ value, mark }: Verdict["gates"][number]) => [3, 4, 5, 6, 7].find((digits) => plain(value, digits) !== plain(mark, digits)) ?? 8;

export default function CheckScreen({ ids: { id = "" } }: { ids: Record<string, string> }) {
  const path = { params: { path: { check_id: id } } };
  const report = useData(["research", "check", id], () => ok(api.GET("/api/v1/validations/{check_id}", path)));
  return (
    <Loaded from={report}>{({ check, verdict }) => (
      <Screen title={check.purpose === "final" ? "Final test" : "Check against all pass marks"} about={`${check.start} to ${check.end}, with ${valuesText(check.values)}.`}
        actions={<Link to={`/research?version=${check.version_id}`}>All tests of this strategy</Link>}>
        <Job {...check} stop={() => ok(api.POST("/api/v1/validations/{check_id}/stop", path))} />
        {verdict ? <Report check={check} verdict={verdict} /> : null}
      </Screen>
    )}</Loaded>
  );
}

function Report({ check, verdict }: { check: Check; verdict: Verdict }) {
  const final = check.purpose === "final";
  const failed = verdict.gates.filter((gate) => !gate.passed).length;
  const { overfitting, outcomes } = verdict;
  const ranges = (found: { low: number; middle: number; high: number }, show: (value: number) => string) => range([found.low, found.high], show);
  return (
    <>
      <Result title="Verdict" facts={factsOf(verdict, verdict.trials)}>
        {verdict.passed
          ? <Note kind="good"><strong>All {verdict.gates.length} marks were passed.</strong> {final ? "Paper trading is the next step. It is not a promise." : "The next step is the final test, once, on prices that were never used."}</Note>
          : <Note kind="bad"><strong>No edge was shown.</strong> {failed} of {verdict.gates.length} marks were not passed.</Note>}
        <Table caption="Pass marks" showCaption rows={verdict.gates} id={(gate) => gate.name} empty=""
          columns={[
            { head: "Mark", cell: (gate) => gate.text }, { head: "Found", right: true, cell: (gate) => plain(gate.value, digitsOf(gate)) },
            { head: "Needed", right: true, cell: (gate) => plain(gate.mark, digitsOf(gate)) }, { head: "Passed", cell: (gate) => (gate.passed ? "✓ Yes" : <strong className="loss">✕ No</strong>) },
          ]} />
        {final && verdict.passed ? <Proof versionId={check.version_id} evidenceId={check.id} to="validated" /> : null}
        {!final && verdict.passed ? <AskFinal check={check} /> : null}
        <Numbers metrics={verdict.metrics} benchmark={verdict.benchmark} trades={verdict.trades} />
        <Notes notes={verdict.notes} />
        <Origin data={verdict.data} />
      </Result>
      {!final && (verdict.other_costs.length > 0 || verdict.beside.length > 0) ? (
        <Panel title="How steady it is">
          <Table caption="With other costs" showCaption rows={verdict.other_costs} id={(row) => row.multiple} empty="Not tried."
            columns={[{ head: "Costs", cell: (row) => `${number(row.multiple)} times` }, { head: "Return", right: true, cell: (row) => share(row.total_return) }, { head: "Sharpe ratio for one year", right: true, cell: (row) => plain(row.sharpe) }]} />
          <Table caption="With settings one step beside it" showCaption rows={verdict.beside} id={(row) => valuesText(row.values)} empty="No parameter is a number, so there is nothing beside it."
            columns={[{ head: "Values", cell: (row) => valuesText(row.values) }, { head: "Return", right: true, cell: (row) => row.problem || share(row.total_return) }]} />
        </Panel>
      ) : null}
      {outcomes || overfitting ? (
        <Panel title="How much luck can do">
          {outcomes ? (
            <Table caption="The same kind of days in another order: 90 of 100 draws lie in this range" showCaption id={([name]) => name} empty=""
              rows={[["Return", ranges(outcomes.total_return, share)], ["Sharpe ratio for one day", ranges(outcomes.sharpe, plain)], ["Largest fall", ranges(outcomes.largest_fall, share)], ["Draws that end with a loss", share(outcomes.loses)]] as const}
              columns={[{ head: "Number", cell: ([name]) => name }, { head: "Range", right: true, cell: ([, text]) => text }]} />
          ) : null}
          {overfitting ? <p>In {share(overfitting.probability)} of the splits the best of {overfitting.trials} settings later earned nothing and was in the worse half.</p> : null}
        </Panel>
      ) : null}
    </>
  );
}

/** One time for each strategy, so it asks once more. */
function AskFinal({ check }: { check: Check }) {
  const mayTest = useMay("research");
  const { time } = useDisplay();
  const [sure, setSure] = useState(false);
  const key = useKey();
  const period = useData(["research", "period", check.version_id], () => ok(api.GET("/api/v1/validations/final-period/{version_id}", { params: { path: { version_id: check.version_id } } })));
  const ask = useAction(async () => {
    const made = await ok(api.POST("/api/v1/validations/{check_id}/final", { params: { path: { check_id: check.id }, header: { "Idempotency-Key": key.of(check.id) } } }));
    go(`/research/checks/${made.id}`);
  });
  if (!mayTest) return null;
  return (
    <Loaded from={period}>{(found) => {
      if (found?.is_used) {
        const link = found.used_by ? <Link to={`/research/checks/${found.used_by}`}>See it</Link> : null;
        return <Note>The one final test of this strategy was made{found.used_at ? ` on ${time(found.used_at)}` : ""}. {link}</Note>;
      }
      if (!sure) return <Button look="main" onClick={() => { setSure(true); }}>Make the final test…</Button>;
      return (
        <Note kind="warn">
          <p><strong>This can be done only once for this strategy.</strong> It uses the prices{found ? ` from ${found.first_day} to ${found.last_day}` : ""}. Afterwards no more tests are possible with this strategy, whatever the result is.</p>
          <div className="actions">
            <Button look="main" busy={ask.busy} onClick={() => { void ask.run(); }}>Make the one final test</Button>
            <Button disabled={ask.busy} onClick={() => { setSure(false); }}>Not yet</Button>
          </div>
          {ask.error ? <ProblemNote error={ask.error} /> : null}
        </Note>
      );
    }}</Loaded>
  );
}
