import { usePerson } from "../features/auth/session";
import { api, ok } from "../shared/api";
import { Loaded } from "../shared/Loaded";
import { Link } from "../shared/router";
import { Panel, Screen } from "../shared/ui";
import { useData } from "../shared/useData";
import { SCREENS } from "./screens";

export default function Start() {
  const { permissions } = usePerson();
  const me = useData(["people", "me"], () => ok(api.GET("/api/v1/users/me")));
  const others = SCREENS.filter((screen) => screen.path !== "/" && !screen.hidden && permissions.includes(screen.needs));
  return (
    <Screen title="Start">
      <Panel title="You">
        <Loaded from={me}>{(person) => <p>Signed in as {person.display_name || person.name} ({person.role}).</p>}</Loaded>
      </Panel>
      {others.length > 0 ? (
        <Panel title="Screens">
          <ul className="links">{others.map((screen) => <li key={screen.path}><Link to={screen.path}>{screen.title}</Link></li>)}</ul>
        </Panel>
      ) : null}
    </Screen>
  );
}
