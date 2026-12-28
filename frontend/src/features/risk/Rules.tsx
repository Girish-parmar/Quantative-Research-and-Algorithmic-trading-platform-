import type { Schemas } from "../../shared/api";
import { Table } from "../../shared/Table";
import { Panel } from "../../shared/ui";
import { useDisplay } from "../../shared/useDisplay";
import { OUTCOMES, RULES } from "./words";

/** The answer of every rule about one order. */
export function Rules({ decision }: { decision: Schemas["DecisionView"] }) {
  const { time } = useDisplay();
  return (
    <Panel title={`Risk: ${OUTCOMES[decision.outcome].toLowerCase()}`} side={<p className="small">{time(decision.decided_at)}</p>}>
      {decision.reduces_risk ? <p>This order only reduces risk, so the limits for new positions do not count.</p> : null}
      <Table caption="The answer of every rule" rows={decision.rules} id={(row) => row.rule} empty="No rule was asked."
        columns={[
          { head: "Rule", cell: (row) => RULES[row.rule] ?? row.rule }, { head: "Answer", cell: (row) => <strong className={row.outcome === "refuse" ? "loss" : ""}>{OUTCOMES[row.outcome]}</strong> },
          { head: "Largest size", right: true, cell: (row) => row.units }, { head: "Reason", text: true, cell: (row) => row.reason || "–" },
        ]} />
    </Panel>
  );
}
