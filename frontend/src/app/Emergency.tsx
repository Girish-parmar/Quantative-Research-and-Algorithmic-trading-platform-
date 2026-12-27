import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { useMay } from "../features/auth/session";
import { LEVELS, useLevels } from "../features/emergency/levels";
import { useAccounts } from "../features/portfolio/accounts";
import { api, ok, type Schemas } from "../shared/api";
import { Link } from "../shared/router";
import { Button, Note, ProblemNote, TextField, useAction } from "../shared/ui";

type Level = Schemas["StopBody"]["level"] | Schemas["CloseBody"]["level"];

/** On every page, with one click to the choice and one click to stop. It needs no typing. */
export function EmergencyButton() {
  const box = useRef<HTMLDialogElement>(null);
  const queries = useQueryClient();
  const mayTrade = useMay("trade");
  const mayClose = useMay("manage_brokers");
  const [reason, setReason] = useState("");
  const [done, setDone] = useState<Schemas["StandingView"][] | null>(null);
  const names = useAccounts().data ?? [];
  const press = useAction(async (level: Level) => {
    setDone(null);
    const why = reason.trim() || "The emergency button was pressed.";
    setDone(await ok(level === "pause" || level === "cancel"
      ? api.POST("/api/v1/emergency/stop", { body: { level, reason: why } })
      : api.POST("/api/v1/emergency/close", { body: { level, reason: why } })));
    await queries.invalidateQueries({ queryKey: ["emergency"] });
  });
  const close = () => { box.current?.close(); };
  const choice = (level: Level, words: string, about: string, look: "danger" | "plain") => (
    <div className="choice"><Button look={look} busy={press.busy} onClick={() => { void press.run(level); }}>{words}</Button><p className="small">{about}</p></div>
  );
  return (
    <>
      <Button look="danger" className="emergency" onClick={() => { setDone(null); press.clear(); box.current?.showModal(); }}>Emergency</Button>
      <dialog ref={box} aria-labelledby="emergency-title" className="wide">
        <h2 id="emergency-title">Emergency</h2>
        <p>This counts for every connected account.</p>
        {mayTrade ? (
          <>
            {choice("pause", "Pause new trades", "Nothing new begins. Exits go on, and they protect you.", "danger")}
            {choice("cancel", "Pause, and cancel waiting entries", "Also cancels entries that are not filled yet.", "danger")}
          </>
        ) : <Note kind="warn">Your role cannot stop trading. Call the owner now.</Note>}
        {mayClose ? (
          <>
            {choice("flatten", "Close every position", "Sells and buys back everything with limit orders. It may cost money. It needs a code from the phone.", "plain")}
            {choice("lockout", "Close everything and disconnect the broker", "Afterwards the broker must be connected again.", "plain")}
          </>
        ) : null}
        {mayTrade ? <TextField label="Reason" hint="You can leave it empty." value={reason} onChange={setReason} maxLength={500} /> : null}
        <div aria-live="assertive">
          {done?.length === 0 ? <Note kind="warn">No account is connected to a broker, so there was nothing to stop.</Note> : null}
          {done?.map((item) => <Note key={item.account_id} kind="good"><strong>{names.find((account) => account.id === item.account_id)?.name ?? "Account"}: {LEVELS[item.level]}.</strong></Note>)}
          {press.error ? <ProblemNote error={press.error} /> : null}
        </div>
        <p className="small">If this page does not react, use the app of your broker. <Link to="/emergency" onClick={close}>See what to do by hand</Link></p>
        <Button onClick={close}>Back to the page</Button>
      </dialog>
    </>
  );
}

/** Shown on every page while an account is not in its normal state. */
export function EmergencyNote() {
  const levels = useLevels();
  const names = useAccounts().data ?? [];
  const raised = levels.data?.filter((item) => item.level !== "normal") ?? [];
  if (raised.length === 0) return null;
  return (
    <div role="status" aria-label="Emergency" className="raised">
      {raised.map((item) => <p key={item.account_id}><strong>{names.find((account) => account.id === item.account_id)?.name ?? "Account"}: {LEVELS[item.level]}.</strong> {item.reason}</p>)}
      <Link to="/emergency">See the emergency screen</Link>
    </div>
  );
}
