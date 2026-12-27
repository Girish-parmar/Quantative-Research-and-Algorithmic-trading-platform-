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
  { path: "/", title: "Dashboard", group: "Trading", needs: "view", part: lazy(() => import("../features/dashboard/DashboardScreen")) },
  { path: "/portfolio", title: "Portfolio", group: "Trading", needs: "view", part: lazy(() => import("../features/portfolio/PortfolioScreen")) },
  { path: "/orders", title: "Orders", group: "Trading", needs: "view", part: lazy(() => import("../features/orders/OrdersScreen")) },
  { path: "/orders/:id", title: "Order", group: "Trading", needs: "view", hidden: true, part: lazy(() => import("../features/orders/OrderScreen")) },
  { path: "/risk", title: "Risk", group: "Trading", needs: "view", part: lazy(() => import("../features/risk/RiskScreen")) },
  { path: "/emergency", title: "Emergency", group: "Trading", needs: "view", part: lazy(() => import("../features/emergency/EmergencyScreen")) },
  { path: "/scanner", title: "Scanner", group: "Research", needs: "view", part: lazy(() => import("../features/scanner/ScannerScreen")) },
  { path: "/analytics", title: "Analytics", group: "Research", needs: "view", part: lazy(() => import("../features/analytics/AnalyticsScreen")) },
  { path: "/research", title: "Tests", group: "Research", needs: "view", part: lazy(() => import("../features/research/ResearchScreen")) },
  { path: "/research/backtests/:id", title: "Backtest", group: "Research", needs: "view", hidden: true, part: lazy(() => import("../features/research/BacktestScreen")) },
  { path: "/research/searches/:id", title: "Search", group: "Research", needs: "view", hidden: true, part: lazy(() => import("../features/research/SearchScreen")) },
  { path: "/research/checks/:id", title: "Check", group: "Research", needs: "view", hidden: true, part: lazy(() => import("../features/research/CheckScreen")) },
  { path: "/models", title: "Models", group: "Research", needs: "view", part: lazy(() => import("../features/research/ModelsScreen")) },
  { path: "/models/runs/:id", title: "Learning run", group: "Research", needs: "view", hidden: true, part: lazy(() => import("../features/research/ModelRunScreen")) },
  { path: "/plans", title: "Portfolio plans", group: "Research", needs: "view", part: lazy(() => import("../features/research/PlansScreen")) },
  { path: "/strategies", title: "Strategies", group: "Building", needs: "view", part: lazy(() => import("../features/strategies/StrategiesScreen")) },
  { path: "/strategies/new", title: "New strategy", group: "Building", needs: "view", hidden: true, part: lazy(() => import("../features/strategies/NewStrategy")) },
  { path: "/strategies/:id", title: "Strategy", group: "Building", needs: "view", hidden: true, part: lazy(() => import("../features/strategies/StrategyScreen")) },
  { path: "/parameters", title: "Parameters", group: "Building", needs: "view", part: lazy(() => import("../features/parameters/ParametersScreen")) },
  { path: "/indicators", title: "Indicators", group: "Building", needs: "view", part: lazy(() => import("../features/indicators/IndicatorsScreen")) },
  { path: "/data", title: "Data", group: "System", needs: "view", part: lazy(() => import("../features/data/DataScreen")) },
  { path: "/brokers", title: "Brokers", group: "System", needs: "view", part: lazy(() => import("../features/brokers/BrokersScreen")) },
  { path: "/notifications", title: "Notifications", group: "System", needs: "view", part: lazy(() => import("../features/notifications/NotificationsScreen")) },
  { path: "/operations", title: "Operations", group: "System", needs: "manage_system", part: lazy(() => import("../features/operations/OperationsScreen")) },
  { path: "/settings", title: "Settings", group: "System", needs: "view", part: lazy(() => import("../features/settings/SettingsScreen")) },
];
