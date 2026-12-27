import { type SubmitEvent, useEffect, useRef, useState } from "react";
import { api, ok, onConfirm } from "../shared/api";
import { Button, ProblemNote, TextField, useAction } from "../shared/ui";

/** Some changes need a new code from the phone. After it the same request is sent again by itself. */
export function ConfirmCode() {
  const box = useRef<HTMLDialogElement>(null);
  const answer = useRef<((sure: boolean) => void) | null>(null);
  const [code, setCode] = useState("");
  const finish = (sure: boolean) => {
    answer.current?.(sure);
    answer.current = null;
    setCode("");
    box.current?.close();
  };
  const confirm = useAction(async () => {
    try {
      await ok(api.POST("/api/v1/auth/confirm", { body: { code } }));
    } finally {
      setCode(""); // each code works once
    }
    finish(true);
  });
  useEffect(() => onConfirm(() => new Promise<boolean>((tell) => {
    answer.current = tell;
    box.current?.showModal();
  })), []);
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    void confirm.run();
  };
  return (
    <dialog ref={box} aria-labelledby="confirm-title" onCancel={(event) => { event.preventDefault(); confirm.clear(); finish(false); }}>
      <form onSubmit={submit}>
        <h2 id="confirm-title">Confirm it with your phone</h2>
        <p>This change needs a new code.</p>
        <TextField label="Code from the phone" hint="Six digits. Each code works once." value={code} onChange={setCode} inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} required />
        {confirm.error ? <ProblemNote error={confirm.error} /> : null}
        <div className="actions">
          <Button type="submit" look="main" busy={confirm.busy}>Confirm</Button>
          <Button disabled={confirm.busy} onClick={() => { confirm.clear(); finish(false); }}>Do not do it</Button>
        </div>
      </form>
    </dialog>
  );
}
