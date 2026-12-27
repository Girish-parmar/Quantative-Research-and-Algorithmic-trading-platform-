import { api, ok, type Schemas } from "../../shared/api";
import { useData } from "../../shared/useData";

export type Standing = Schemas["StandingView"];
export const LEVELS: Record<string, string> = {
  normal: "Normal", pause: "Paused", cancel: "Paused, waiting entries cancelled", flatten: "Everything is being closed", lockout: "Closed and disconnected",
};
export const useLevels = () => useData(["emergency", "levels"], () => ok(api.GET("/api/v1/emergency")));
