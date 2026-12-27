import { useState } from "react";
import { go } from "../../shared/router";
import { Button, Note, Panel, Screen } from "../../shared/ui";
import { useMay, usePrices } from "../auth/session";
import { Builder } from "./Builder";
import { exampleDocument, newDocument } from "./document";

export default function NewStrategy() {
  const mayBuild = useMay("research");
  const prices = usePrices();
  const [start, setStart] = useState(() => newDocument(prices));
  return (
    <Screen title="New strategy" about="Say when to enter, how much, when to adjust and when to exit. Saving starts nothing.">
      {mayBuild && prices.source === "sample" && start.name === "" ? (
        <Panel title="For a first try">
          <p>The example buys DEMO5 when it is above its average of the last days, and sells when it is below. It passes the checks, because a pattern was planted in DEMO5. <strong>Real markets do not have it.</strong></p>
          <Button onClick={() => { setStart(exampleDocument()); }}>Fill in the example</Button>
        </Panel>
      ) : null}
      {mayBuild ? <Builder key={start.name} start={start} isNew mayChange saved={(version) => { go(`/strategies/${version.id}`, { saved: true }); }} /> : <Note kind="warn">Your role may only look at strategies.</Note>}
    </Screen>
  );
}
