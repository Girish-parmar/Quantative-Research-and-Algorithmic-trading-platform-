import { type AnchorHTMLAttributes, type MouseEvent, useEffect, useSyncExternalStore } from "react";

/** Addresses without a library: the browser's own history and one list of watchers. */
const watchers = new Set<() => void>();
const tell = () => { for (const watcher of watchers) watcher(); };
addEventListener("popstate", tell);

let unsaved = 0;
const mayLeave = () => unsaved === 0 || confirm("Your changes are not saved. Leave this screen?");
addEventListener("beforeunload", (event) => { if (unsaved > 0) event.preventDefault(); });

/** While this is true, leaving the screen asks first. */
export function useUnsaved(changed: boolean): void {
  useEffect(() => {
    if (!changed) return;
    unsaved += 1;
    return () => { unsaved -= 1; };
  }, [changed]);
}

/** `saved` is for the step right after saving: nothing can be lost any more. */
export function go(path: string, { replace = false, saved = false } = {}): void {
  if (!saved && !mayLeave()) return;
  history[replace ? "replaceState" : "pushState"](null, "", path);
  scrollTo(0, 0);
  tell();
}

const watch = (watcher: () => void) => {
  watchers.add(watcher);
  return () => watchers.delete(watcher);
};
export const usePath = (): string => useSyncExternalStore(watch, () => location.pathname);
export const useSearch = (): URLSearchParams => new URLSearchParams(useSyncExternalStore(watch, () => location.search));

export function Link({ to, onClick, ...rest }: { to: string } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  const follow = (event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event);
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    go(to);
  };
  return <a href={to} onClick={follow} {...rest} />;
}

/** `/orders/:id` fits `/orders/7` and gives `{ id: "7" }`. */
export function fit(pattern: string, path: string): Record<string, string> | null {
  const [wanted, given] = [pattern.split("/"), path.replace(/(.)\/$/, "$1").split("/")];
  if (wanted.length !== given.length) return null;
  const found: Record<string, string> = {};
  for (const [index, part] of wanted.entries()) {
    const word = given[index] ?? "";
    if (part.startsWith(":")) found[part.slice(1)] = decodeURIComponent(word);
    else if (part !== word) return null;
  }
  return found;
}
