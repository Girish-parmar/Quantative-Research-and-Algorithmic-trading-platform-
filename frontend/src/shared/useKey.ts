import { useRef } from "react";

/**
 * The same wish always goes with the same key, so that sending it twice makes one thing.
 * After it worked, `done` allows the same wish again.
 */
export function useKey() {
  const kept = useRef({ wish: "", key: "" });
  return {
    of: (wish: unknown): string => {
      const text = JSON.stringify(wish);
      if (kept.current.wish !== text) kept.current = { wish: text, key: crypto.randomUUID() };
      return kept.current.key;
    },
    done: () => { kept.current = { wish: "", key: "" }; },
  };
}
