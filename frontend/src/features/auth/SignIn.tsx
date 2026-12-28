import { useQueryClient } from "@tanstack/react-query";
import { type SubmitEvent, useState } from "react";
import { api, ok } from "../../shared/api";
import { Button, Note, ProblemNote, TextField, useAction } from "../../shared/ui";
import { Invitation } from "./Invitation";

const CODE = { inputMode: "numeric", autoComplete: "one-time-code", pattern: "[0-9]{6}", maxLength: 6, required: true } as const;

export function SignIn({ ended }: { ended: boolean }) {
  const [step, setStep] = useState<"sign in" | "invitation" | "ready">("sign in");
  if (step === "invitation") return <Invitation done={(ready) => { setStep(ready ? "ready" : "sign in"); }} />;
  return (
    <>
      {step === "ready" ? <Note kind="good">Your login is ready. You can sign in now.</Note> : null}
      {ended && step !== "ready" ? <Note kind="warn">Your session has ended. Sign in again.</Note> : null}
      <SignInForm />
      <Button look="link" onClick={() => { setStep("invitation"); }}>I have an invitation</Button>
    </>
  );
}

function SignInForm() {
  const queries = useQueryClient();
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const enter = useAction(async () => {
    try {
      await ok(api.POST("/api/v1/auth/login", { body: { name, password, code } }));
    } finally {
      setCode(""); // each code works once
    }
    await queries.invalidateQueries({ queryKey: ["session"] });
  });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    void enter.run();
  };
  return (
    <form onSubmit={submit} aria-label="Sign in">
      <TextField label="Name" value={name} onChange={setName} autoComplete="username" required autoFocus />
      <TextField label="Password" type="password" value={password} onChange={setPassword} autoComplete="current-password" required />
      <TextField label="Code from the phone" hint="Six digits. Each code works once." value={code} onChange={setCode} {...CODE} />
      {enter.error ? <ProblemNote error={enter.error} /> : null}
      <Button type="submit" look="main" busy={enter.busy}>Sign in</Button>
    </form>
  );
}
