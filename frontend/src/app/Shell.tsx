import { useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";
import { type Session, usePerson, usePrices } from "../features/auth/session";
import { api, ok } from "../shared/api";
import { clock } from "../shared/format";
import { type LiveUpdates, useConnection } from "../shared/live";
import { fit, Link, usePath } from "../shared/router";
import { Button, ProblemNote, useAction } from "../shared/ui";
import { EmergencyButton, EmergencyNote } from "./Emergency";
import { MarketHours } from "./MarketHours";
import { ModeMark } from "./ModeMark";
import { SCREENS } from "./screens";

export function Shell({ mode, live, children }: { mode: Session["mode"]; live: LiveUpdates; children: ReactNode }) {
  const connection = useConnection(live);
  return (
    <div className="shell" data-mode={mode} data-connection={connection.state}>
      <a className="skip" href="#content">Skip to the content</a>
      <ModeMark mode={mode} />
      <TopBar live={live} />
      <main id="content" tabIndex={-1}>
        <LostConnection live={live} />
        <EmergencyNote />
        {usePrices().source === "sample" ? <p className="made-up"><strong>Made-up prices.</strong> A computer invents them for DEMO1 to DEMO5. They say nothing about a real market.</p> : null}
        <div className="content">{children}</div>
      </main>
      <EmergencyButton />
    </div>
  );
}

function TopBar({ live }: { live: LiveUpdates }) {
  const path = usePath();
  const [open, setOpen] = useState<string | null>(null);
  const isOpen = open === path; // another screen closes the menu
  const groups = Map.groupBy(useMenu(), (screen) => screen.group);
  return (
    <header className="bar">
      <div className="brand">
        <Link to="/" className="name">QuantDesk</Link>
        <Button className="menu" aria-expanded={isOpen} aria-controls="screens" onClick={() => { setOpen(isOpen ? null : path); }}>Menu</Button>
      </div>
      <ConnectionMark live={live} />
      <MarketHours />
      <nav id="screens" aria-label="Screens" className={isOpen ? "open" : ""}>
        {[...groups].map(([group, screens]) => (
          <div key={group}>
            <h2>{group}</h2>
            <ul>
              {screens.map((screen) => (
                <li key={screen.path}><Link to={screen.path} aria-current={fit(screen.path, path) ? "page" : undefined}>{screen.title}</Link></li>
              ))}
            </ul>
          </div>
        ))}
      </nav>
      <Me />
    </header>
  );
}

function useMenu() {
  const { permissions } = usePerson();
  return SCREENS.filter((screen) => !screen.hidden && permissions.includes(screen.needs));
}

function Me() {
  const person = usePerson();
  const queries = useQueryClient();
  const leave = useAction(async () => {
    await ok(api.POST("/api/v1/auth/logout"));
    queries.clear();
    location.assign("/"); // a new page keeps nothing in memory
  });
  return (
    <div className="me">
      <p><span className="who">{person.name}</span> <span className="small">{person.role}</span></p>
      <Button look="link" busy={leave.busy} onClick={() => { void leave.run(); }}>Sign out</Button>
      {leave.error ? <ProblemNote error={leave.error} /> : null}
    </div>
  );
}

const CONNECTION = { connecting: "Connecting…", open: "Connected", lost: "Not connected" } as const;

function ConnectionMark({ live }: { live: LiveUpdates }) {
  const { state } = useConnection(live);
  return <p role="status" aria-label="Connection" className={`connection ${state}`}>{CONNECTION[state]}</p>;
}

function LostConnection({ live }: { live: LiveUpdates }) {
  const { state, heard } = useConnection(live);
  useEffect(() => {
    document.documentElement.toggleAttribute("data-lost", state === "lost");
  }, [state]);
  if (state !== "lost") return null;
  return (
    <div role="alert" className="lost">
      <p><strong>Connection lost.</strong> What you see may be old.{heard ? ` Last news at ${clock(heard)}.` : ""} Trying again by itself.</p>
      <Button onClick={live.retry}>Try now</Button>
    </div>
  );
}
