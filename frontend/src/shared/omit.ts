/** A copy without some of its parts. */
export function omit<T extends object, K extends keyof T>(item: T, ...parts: K[]): Omit<T, K> {
  const copy = { ...item };
  for (const part of parts) Reflect.deleteProperty(copy, part);
  return copy;
}
