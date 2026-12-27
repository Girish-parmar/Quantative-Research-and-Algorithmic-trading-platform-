import { useQueryClient } from "@tanstack/react-query";
import { Component, type ReactNode, Suspense, useEffect } from "react";
import { usePerson } from "../features/auth/session";
import { fit, Link, usePath } from "../shared/router";
import { Button, Loading, Note, Screen } from "../shared/ui";
import { SCREENS } from "./screens";

export function CurrentScreen() {
  const path = usePath();
  const { permissions } = usePerson();
  const queries = useQueryClient();
  const found = SCREENS.flatMap((screen) => {
    const ids = fit(screen.path, path);
    return ids ? [{ screen, ids }] : [];
  })[0];
  useEffect(() => {
    document.title = found && path !== "/" ? `${found.screen.title} · QuantDesk` : "QuantDesk";
  }, [found, path]);
  if (!found) {
    return <Screen title="There is no such screen" about="The address may be old or mistyped."><p><Link to="/">Go to the start</Link></p></Screen>;
  }
  const { screen, ids } = found;
  if (!permissions.includes(screen.needs)) {
    return <Screen title={screen.title}><Note kind="warn">Your role does not allow this. Ask the owner.</Note></Screen>;
  }
  return (
    <Guard key={path} retry={() => { void queries.resetQueries(); }}>
      <Suspense fallback={<Loading />}><screen.part ids={ids} /></Suspense>
    </Guard>
  );
}

/** One broken screen does not take the menu or the warnings with it. */
class Guard extends Component<{ children: ReactNode; retry: () => void }, { broken: boolean }> {
  override state = { broken: false };

  static getDerivedStateFromError(): { broken: boolean } {
    return { broken: true };
  }

  override render(): ReactNode {
    if (!this.state.broken) return this.props.children;
    const retry = () => {
      this.props.retry();
      this.setState({ broken: false });
    };
    return (
      <Screen title="This screen has a problem" about="Nothing was changed by this. The other screens still work.">
        <p>If the application was just updated, load the page again.</p>
        <Button look="main" onClick={retry}>Try again</Button>
        <Button onClick={() => { location.reload(); }}>Load the page again</Button>
      </Screen>
    );
  }
}
