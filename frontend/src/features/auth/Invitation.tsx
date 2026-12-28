import { type SubmitEvent, useState } from "react";
import { encode } from "uqr";
import { api, ok, type Schemas } from "../../shared/api";
import { Button, ProblemNote, TextField, useAction } from "../../shared/ui";

const FEWEST = 12;

/** Drawn here, so the secret never goes to another website. */
function Picture({ text }: { text: string }) {
  const { data, size } = encode(text, { border: 2 });
  const path = data.flatMap((row, y) => row.flatMap((dark, x) => (dark ? [`M${String(x)} ${String(y)}h1v1h-1z`] : []))).join("");
  return (
    <svg role="img" aria-label="Code for the phone" className="qr" viewBox={`0 0 ${String(size)} ${String(size)}`}>
      <rect width={size} height={size} fill="#fff" />
      <path d={path} fill="#000" />
    </svg>
  );
}

export function Invitation({ done }: { done: (ready: boolean) => void }) {
  const [token, setToken] = useState("");
  const [started, setStarted] = useState<Schemas["InvitationStart"] | null>(null);
  const start = useAction(async () => { setStarted(await ok(api.POST("/api/v1/auth/invitation/start", { body: { token } }))); });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    void start.run();
  };
  if (started) return <Finish token={token} started={started} done={done} />;
  return (
    <form onSubmit={submit} aria-label="Invitation">
      <p>The owner gave you a token. It works once, within 24 hours.</p>
      <TextField label="Invitation token" value={token} onChange={setToken} autoComplete="off" spellCheck={false} required autoFocus />
      {start.error ? <ProblemNote error={start.error} /> : null}
      <Button type="submit" look="main" busy={start.busy}>Continue</Button>
      <Button look="link" onClick={() => { done(false); }}>Back to sign in</Button>
    </form>
  );
}

function Finish({ token, started, done }: { token: string; started: Schemas["InvitationStart"]; done: (ready: boolean) => void }) {
  const [password, setPassword] = useState("");
  const [repeated, setRepeated] = useState("");
  const [code, setCode] = useState("");
  const [different, setDifferent] = useState(false);
  const finish = useAction(async () => {
    await ok(api.POST("/api/v1/auth/invitation/finish", { body: { token, password, code } }));
    done(true);
  });
  const submit = (event: SubmitEvent) => {
    event.preventDefault();
    setDifferent(password !== repeated);
    if (password === repeated) void finish.run();
  };
  return (
    <form onSubmit={submit} aria-label="New login">
      <p>Hello {started.name}. Scan this with a code app on your phone. It is shown only now.</p>
      <Picture text={started.code_address} />
      <p className="small">Or type it: <code data-testid="code-secret">{started.code_secret.match(/.{1,4}/g)?.join(" ")}</code></p>
      <TextField label="New password" type="password" value={password} onChange={setPassword} autoComplete="new-password" minLength={FEWEST} hint={`At least ${String(FEWEST)} characters.`} required />
      <TextField label="Repeat the password" type="password" value={repeated} onChange={setRepeated} autoComplete="new-password" error={different ? "The two passwords are different." : undefined} required />
      <TextField label="Code from the phone" value={code} onChange={setCode} inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6} required />
      {finish.error ? <ProblemNote error={finish.error} /> : null}
      <Button type="submit" look="main" busy={finish.busy}>Finish</Button>
    </form>
  );
}
