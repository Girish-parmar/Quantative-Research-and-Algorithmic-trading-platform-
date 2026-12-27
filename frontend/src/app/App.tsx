import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";
import { PersonContext, PricesContext, type Session, useSession } from "../features/auth/session";
import { SignIn } from "../features/auth/SignIn";
import type { LiveUpdates } from "../shared/live";
import { Loading, ProblemNote } from "../shared/ui";
import { ConfirmCode } from "./ConfirmCode";
import { ModeMark } from "./ModeMark";
import { CurrentScreen } from "./CurrentScreen";
import { Shell } from "./Shell";

/** Before login there is one quiet sheet. After login the shell surrounds every screen. */
export function App({ live }: { live: LiveUpdates }) {
  const session = useSession();
  const person = session.data?.person ?? null;
  const ended = useEnded(person !== null, session.isSuccess);

  useEffect(() => {
    if (!person?.user_id) return;
    live.start();
    return () => { live.stop(); };
  }, [live, person?.user_id]);

  if (!session.data) {
    return (
      <Sheet>
        {session.error ? <ProblemNote error={session.error} retry={() => { void session.refetch(); }} /> : <Loading />}
      </Sheet>
    );
  }
  if (!person) return <Sheet mode={session.data.mode}><SignIn ended={ended} /></Sheet>;
  return (
    <PersonContext value={person}>
      <PricesContext value={session.data.prices}>
        <Shell mode={session.data.mode} live={live}><CurrentScreen /></Shell>
        <ConfirmCode />
      </PricesContext>
    </PersonContext>
  );
}

/** True after a login that ended by itself. What was loaded for that person is removed. */
function useEnded(here: boolean, known: boolean): boolean {
  const queries = useQueryClient();
  const [was, setWas] = useState(false);
  if (here && !was) setWas(true);
  const ended = known && was && !here;
  useEffect(() => {
    if (ended) queries.removeQueries({ predicate: (query) => query.queryKey[0] !== "session" });
  }, [ended, queries]);
  return ended;
}

function Sheet({ mode, children }: { mode?: Session["mode"]; children: ReactNode }) {
  return (
    <main className="sheet">
      <h1>QuantDesk</h1>
      {mode ? <ModeMark mode={mode} /> : null}
      {children}
    </main>
  );
}
