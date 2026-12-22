import React from "react";
import { Composition } from "remotion";
import { DocScrollHighlight } from "./scenes/DocScrollHighlight";
import { ProgressiveLedger } from "./scenes/ProgressiveLedger";
import { TimelineProgression } from "./scenes/TimelineProgression";
import { FlowDiagram } from "./scenes/FlowDiagram";
import { ShowcaseFull } from "./scenes/ShowcaseFull";

const PurpleShowcase: React.FC = () => <ShowcaseFull themeId="brand_purple" />;
const SlateShowcase: React.FC = () => <ShowcaseFull themeId="editorial_slate" />;

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Composition
        id="ShowcasePurple"
        component={PurpleShowcase}
        durationInFrames={855}
        fps={30}
        width={1920}
        height={1080}
      />
      <Composition
        id="ShowcaseSlateCrimson"
        component={SlateShowcase}
        durationInFrames={855}
        fps={30}
        width={1920}
        height={1080}
      />
      <Composition
        id="DocScrollHighlight"
        component={DocScrollHighlight}
        durationInFrames={330}
        fps={30}
        width={1920}
        height={1080}
      />
      <Composition
        id="ProgressiveLedger"
        component={ProgressiveLedger}
        durationInFrames={300}
        fps={30}
        width={1920}
        height={1080}
      />
      <Composition
        id="TimelineProgression"
        component={TimelineProgression}
        durationInFrames={300}
        fps={30}
        width={1920}
        height={1080}
      />
      <Composition
        id="FlowDiagram"
        component={FlowDiagram}
        durationInFrames={315}
        fps={30}
        width={1920}
        height={1080}
      />
    </>
  );
};
