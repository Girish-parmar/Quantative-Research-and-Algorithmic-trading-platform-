import { useQueries } from "@tanstack/react-query";
import { api, ok } from "../../shared/api";

const path = (version_id: string) => ({ params: { path: { version_id } } });

/** Names of strategy versions that are known only by their ID. */
export function useVersionNames(ids: readonly string[]): (id: string | null) => string {
  const found = useQueries({
    queries: [...new Set(ids)].map((id) => ({ queryKey: ["strategies", "version", id], queryFn: () => ok(api.GET("/api/v1/strategies/versions/{version_id}", path(id))) })),
    combine: (all) => new Map(all.flatMap(({ data }) => (data ? [[data.id, `${data.name}, version ${String(data.number)}`] as const] : []))),
  });
  return (id) => (id === null ? "By hand" : (found.get(id) ?? `${id.slice(0, 8)}…`));
}

/** How many attempts were made with these strategies. Nothing means that it is not known yet. */
export const useAttempts = (ids: readonly string[]): number | null =>
  useQueries({
    queries: [...new Set(ids)].map((id) => ({ queryKey: ["research", "trials", id], queryFn: () => ok(api.GET("/api/v1/validations/trials/{version_id}", path(id))) })),
    // Two versions of one strategy share their attempts, so each attempt counts once.
    combine: (all) => (all.every(({ data }) => data) ? new Set(all.flatMap(({ data }) => (data ?? []).map((trial) => trial.id))).size : null),
  });
