import type { UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Loading, ProblemNote } from "./ui";

/** Shows what was loaded. If loading again fails, the old answer stays, under a warning. */
export function Loaded<T>({ from, children }: { from: UseQueryResult<T>; children: (data: T) => ReactNode }) {
  const retry = () => { void from.refetch(); };
  return (
    <>
      {from.error ? <ProblemNote error={from.error} retry={retry} /> : null}
      {from.data === undefined ? (from.error ? null : <Loading />) : children(from.data)}
    </>
  );
}
