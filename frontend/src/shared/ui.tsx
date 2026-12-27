import { type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, useId, useRef, useState } from "react";
import { Problem } from "./api";

const asProblem = (error: unknown) =>
  error instanceof Problem ? error : new Problem("SCREEN", "This screen has a problem.", "Load the page again.");

/** Says what went wrong, what to do, and the ID to search for in the log. */
export function ProblemNote({ error, retry }: { error: unknown; retry?: (() => void) | undefined }) {
  const problem = asProblem(error);
  return (
    <div role="alert" className="note bad">
      <p><strong>{problem.message}</strong> {problem.action}</p>
      <p className="small">Code {problem.code}{problem.traceId ? <> · Trace <code>{problem.traceId}</code></> : null}</p>
      {retry ? <Button onClick={retry}>Try again</Button> : null}
    </div>
  );
}

export const Note = ({ kind = "plain", children }: { kind?: "plain" | "good" | "warn" | "bad"; children: ReactNode }) => (
  <div role={kind === "bad" ? "alert" : "status"} className={`note ${kind}`}>{children}</div>
);

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { look?: "plain" | "main" | "danger" | "link"; busy?: boolean };
export function Button({ look = "plain", busy = false, type = "button", disabled, className = "", ...rest }: ButtonProps) {
  return <button type={type} className={`button ${look} ${className}`} disabled={disabled ?? busy} aria-busy={busy} {...rest} />;
}

type FieldProps = { label: string; hint?: ReactNode; error?: string | undefined; children: (ids: { id: string; "aria-describedby": string; "aria-invalid": boolean }) => ReactNode };
/** A label above a field, with its explanation and its mistake next to it. */
export function Field({ label, hint, error, children }: FieldProps) {
  const id = useId();
  return (
    <div className={error ? "field wrong" : "field"}>
      <label htmlFor={id}>{label}</label>
      {children({ id, "aria-describedby": `${id}-help`, "aria-invalid": Boolean(error) })}
      <div id={`${id}-help`} className="help">
        {error ? <span className="mistake">{error}</span> : hint}
      </div>
    </div>
  );
}

type InputProps = Omit<InputHTMLAttributes<HTMLInputElement>, "onChange" | "value"> & { label: string; hint?: ReactNode; error?: string | undefined; value: string; onChange: (value: string) => void };
export function TextField({ label, hint, error, value, onChange, ...rest }: InputProps) {
  return (
    <Field label={label} hint={hint} error={error}>
      {(ids) => <input {...ids} {...rest} value={value} onChange={(event) => { onChange(event.target.value); }} />}
    </Field>
  );
}

export const Loading = () => <p className="loading" role="status">Loading…</p>;

/** A page has one title, a short explanation and its own buttons. */
export function Screen({ title, about, actions, children }: { title: string; about?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <>
      <header className="title">
        <div><h1>{title}</h1>{about ? <p>{about}</p> : null}</div>
        {actions ? <div className="actions">{actions}</div> : null}
      </header>
      {children}
    </>
  );
}

export function Panel({ title, side, children, className = "" }: { title?: string; side?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`panel ${className}`} aria-label={title}>
      {title ? <header><h2>{title}</h2>{side}</header> : null}
      {children}
    </section>
  );
}

/** Runs one action at a time. A second click while it runs does nothing. */
export function useAction<A extends unknown[]>(action: (...given: A) => Promise<unknown>) {
  const running = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const run = async (...given: A): Promise<boolean> => {
    if (running.current) return false;
    running.current = true;
    setBusy(true);
    setError(null);
    try {
      await action(...given);
      return true;
    } catch (caught) {
      setError(caught);
      return false;
    } finally {
      running.current = false;
      setBusy(false);
    }
  };
  return { run, busy, error, clear: () => { setError(null); } };
}
