import React from "react";
import { Composition } from "remotion";
import { DocScrollHighlight } from "./scenes/DocScrollHighlight";
import { ProgressiveLedger } from "./scenes/ProgressiveLedger";
import { TimelineProgression } from "./scenes/TimelineProgression";
import { FlowDiagram } from "./scenes/FlowDiagram";
import { CutoutAnnotated } from "./scenes/CutoutAnnotated";
import { LayeredSvgScene } from "./scenes/LayeredSvgScene";
import { SubtractiveBarChart } from "./scenes/SubtractiveBarChart";
import { ResearchVisualsDemo } from "./scenes/ResearchVisualsDemo";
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
      <Composition
        id="CutoutAnnotated"
        component={CutoutAnnotated}
        durationInFrames={300}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          themeId: "brand_purple",
          heading: "先进封装结构拆解",
          badgeText: "示意图",
          sourceLabel: "公开半导体封装资料整理",
        }}
      />
      <Composition
        id="ResearchVisualsDemo"
        component={ResearchVisualsDemo}
        durationInFrames={540}
        fps={30}
        width={1920}
        height={1080}
      />
      <Composition
        id="SubtractiveBarChart"
        component={SubtractiveBarChart}
        durationInFrames={180}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          heading: "医疗责任与成本分担口径对照",
          badgeText: "口径示例",
          sourceLabel: "信源：引线观察 · 样式演示口径",
        }}
      />
      <Composition
        id="LayeredSvgScene"
        component={LayeredSvgScene}
        durationInFrames={285}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          themeId: "brand_purple",
          heading: "专项资金传导机制",
          badgeText: "分层示意图",
          sourceLabel: "财政预决算公开口径整理",
        }}
      />
    </>
  );
};
