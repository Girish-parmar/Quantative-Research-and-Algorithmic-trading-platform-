import { useEffect, useState } from "react";
import { api, ok } from "../shared/api";
import { MARKET } from "../shared/format";
import { useData } from "../shared/useData";

const DAY = 86_400_000;
const show = (at: number, options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("en-GB", { timeZone: MARKET, ...options }).format(at);
const clock = (at: number) => show(at, { hour: "2-digit", minute: "2-digit" });

/** Outside these hours no price moves and no order is sent. Without this line, that looks like a mistake. */
export function MarketHours() {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => { setNow(Date.now()); }, 10_000);
    return () => { clearInterval(timer); };
  }, []);
  const start = new Date(now).toISOString().slice(0, 10);
  const end = new Date(now + 10 * DAY).toISOString().slice(0, 10); // longer than any holiday
  const days = useData(["data", "calendar", start], () => ok(api.GET("/api/v1/events/calendar", { params: { query: { start, end } } })), { staleTime: DAY });
  const next = days.data?.find((day) => now < Date.parse(day.closes));
  if (!next) return null;
  const [opens, closes] = [Date.parse(next.opens), Date.parse(next.closes)];
  const first = show(opens, { weekday: "short", day: "numeric", month: "short" }).replace(/^(\w+),/, "$1");
  return <p className="hours small">{now < opens ? `Market closed. Opens ${first}, ${clock(opens)} in New York.` : `Market open until ${clock(closes)} in New York.`}</p>;
}
