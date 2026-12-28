import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/archivo/wdth.css";
import "./shared/theme.css";
import "./app/app.css";
import { App } from "./app/App";
import { LiveUpdates } from "./shared/live";

const root = document.getElementById("root");
if (!root) throw new Error("The page has no root element.");

// The live connection says when something changed, so nothing is asked again without a reason.
const queries = new QueryClient({
  defaultOptions: { queries: { retry: false, staleTime: 30_000, refetchOnWindowFocus: false, refetchOnReconnect: false, networkMode: "always" }, mutations: { networkMode: "always" } },
});

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queries}>
      <App live={new LiveUpdates(queries)} />
    </QueryClientProvider>
  </StrictMode>,
);
