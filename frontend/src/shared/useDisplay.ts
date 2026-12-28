import { api, ok } from "./api";
import { MARKET, shortTime, time } from "./format";
import { useData } from "./useData";

export type Setting = { key: string; value: string | boolean; scope: "user" | "system"; kind: string; choices: string[]; description: string };

export const useSettings = () => useData(["settings"], async () => (await ok(api.GET("/api/v1/settings"))) as Setting[]);

/** Times as this person wants to see them. The zone is always written beside the time. */
export function useDisplay() {
  const settings = useSettings().data;
  const zone = String(settings?.find((item) => item.key === "display.time_zone")?.value ?? MARKET);
  return {
    zone,
    short: (value: string, withClock = false) => shortTime(zone, value, withClock),
    time: (value: string | Date | null | undefined) => (value ? time(zone, value) : "–"),
  };
}
