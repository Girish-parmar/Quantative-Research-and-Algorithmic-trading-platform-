import { type ComponentType, lazy } from "react";
import type { Permission } from "../features/auth/session";

export type ScreenProps = { ids: Record<string, string> };
export type ScreenEntry = {
  path: string;
  title: string;
  group: string;
  needs: Permission;
  /** Screens that are opened from another one are not in the menu. */
  hidden?: boolean;
  part: ComponentType<ScreenProps>;
};

/** Every screen, in the order of the menu. Each one is loaded when it is opened. */
export const SCREENS: readonly ScreenEntry[] = [
  { path: "/", title: "Start", group: "Trading", needs: "view", part: lazy(() => import("./Start")) },
];
