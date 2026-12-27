import { useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { usePerson } from "../features/auth/session";
import { askCode, Problem } from "./api";
import { Loaded } from "./Loaded";
import { Button, Panel, useAction } from "./ui";

const TEN_MINUTES = 600_000;

/** False if the last code from the phone is old. Then asking is of no use. The server decides. */
export function useRecentCode(): boolean {
  const [opened] = useState(() => Date.now());
  return opened - Date.parse(usePerson().confirmed_at) < TEN_MINUTES;
}

/** Some things need a recent code also for reading. A button asks for it, so no box opens by itself. */
export function Guarded<T>({ title, from, children }: { title: string; from: UseQueryResult<T>; children: (data: T) => ReactNode }) {
  const queries = useQueryClient();
  const enter = useAction(async () => {
    if (await askCode()) await queries.invalidateQueries();
  });
  const refused = from.error instanceof Problem && from.error.code === "ACCESS_CONFIRM_NEEDED";
  if (refused || (from.isPending && from.fetchStatus === "idle")) {
    return <Panel title={title}><p>To see this, enter a new code from your phone.</p><Button look="main" busy={enter.busy} onClick={() => { void enter.run(); }}>Enter the code</Button></Panel>;
  }
  return <Loaded from={from}>{children}</Loaded>;
}
