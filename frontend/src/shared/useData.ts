import { type UseQueryOptions, useQuery, type UseQueryResult } from "@tanstack/react-query";
import type { Topic } from "./live";

/** Loads something that belongs to a topic. It loads again when the server says that the topic changed. */
export function useData<T>(
  key: readonly [Topic | "session", ...unknown[]],
  load: () => Promise<T>,
  options: Omit<UseQueryOptions<T>, "queryKey" | "queryFn"> = {},
): UseQueryResult<T> {
  return useQuery({ queryKey: key, queryFn: load, ...options });
}
