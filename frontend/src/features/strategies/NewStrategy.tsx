import { useState } from "react";
import { go } from "../../shared/router";
import { Note, Screen } from "../../shared/ui";
import { useMay } from "../auth/session";
import { Builder } from "./Builder";
import { newDocument } from "./document";

export default function NewStrategy() {
  const mayBuild = useMay("research");
  const [start] = useState(newDocument);
  return (
    <Screen title="New strategy" about="Say when to enter, how much, when to adjust and when to exit. Saving starts nothing.">
      {mayBuild ? <Builder start={start} mayChange saved={(version) => { go(`/strategies/${version.id}`, { saved: true }); }} /> : <Note kind="warn">Your role may only look at strategies.</Note>}
    </Screen>
  );
}
