/** Money arrives as exact text. These sums stay exact, because computer numbers would round them. */
type Parts = { digits: bigint; places: number };

function parts(text: string): Parts {
  const found = /^(-?)(\d+)(?:\.(\d*))?(?:e([+-]?\d+))?$/i.exec(text.trim());
  if (!found) throw new Error(`This is not an exact number: ${text}`);
  const [, sign = "", whole = "0", rest = "", power = "0"] = found;
  const places = rest.length - Number(power);
  const digits = BigInt(`${sign}${whole}${rest}`);
  return places < 0 ? { digits: digits * 10n ** BigInt(-places), places: 0 } : { digits, places };
}

export function sum(values: readonly string[]): string {
  const all = values.map(parts), places = Math.max(0, ...all.map((item) => item.places));
  const total = all.reduce((so, item) => so + item.digits * 10n ** BigInt(places - item.places), 0n);
  const text = String(total < 0n ? -total : total).padStart(places + 1, "0");
  const whole = text.slice(0, text.length - places), rest = text.slice(text.length - places).replace(/0+$/, "");
  return `${total < 0n ? "-" : ""}${whole}${rest ? `.${rest}` : ""}`;
}

export const minus = (value: string): string => sum([value.startsWith("-") ? value.slice(1) : `-${value}`]);
export const same = (one: string, other: string): boolean => sum([one, minus(other)]) === "0";
