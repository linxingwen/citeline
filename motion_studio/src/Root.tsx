import React from "react";
import { CalculateMetadataFunction, Composition } from "remotion";
import { DocScrollHighlight } from "./scenes/DocScrollHighlight";
import { ProgressiveLedger } from "./scenes/ProgressiveLedger";
import { MicroBillLedger } from "./compositions/MicroBillLedger";
import { TimelineProgression } from "./scenes/TimelineProgression";
import { FlowDiagram } from "./scenes/FlowDiagram";
import { CutoutAnnotated } from "./scenes/CutoutAnnotated";
import { LayeredSvgScene } from "./scenes/LayeredSvgScene";
import { SubtractiveBarChart } from "./scenes/SubtractiveBarChart";
import { ResearchVisualsDemo } from "./scenes/ResearchVisualsDemo";
import { ShowcaseFull } from "./scenes/ShowcaseFull";

interface DynamicTimingProps {
  durationInFrames?: number;
  fps?: number;
  width?: number;
  height?: number;
  [key: string]: unknown;
}

function makeDynamicMeta<T extends Record<string, unknown>>(
  defaultDuration: number,
  defaultFps = 30,
  defaultWidth = 1920,
  defaultHeight = 1080
): CalculateMetadataFunction<T> {
  return ({ props }) => {
    const p = props as DynamicTimingProps | undefined;
    return {
      durationInFrames:
        typeof p?.durationInFrames === "number" && p.durationInFrames > 0
          ? Math.round(p.durationInFrames)
          : defaultDuration,
      fps:
        typeof p?.fps === "number" && p.fps > 0
          ? Math.round(p.fps)
          : defaultFps,
      width:
        typeof p?.width === "number" && p.width > 0
          ? Math.round(p.width)
          : defaultWidth,
      height:
        typeof p?.height === "number" && p.height > 0
          ? Math.round(p.height)
          : defaultHeight,
    };
  };
}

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
        calculateMetadata={makeDynamicMeta(855, 30)}
      />
      <Composition
        id="ShowcaseSlateCrimson"
        component={SlateShowcase}
        durationInFrames={855}
        fps={30}
        width={1920}
        height={1080}
        calculateMetadata={makeDynamicMeta(855, 30)}
      />
      <Composition
        id="DocScrollHighlight"
        component={DocScrollHighlight}
        durationInFrames={330}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          themeId: "brand_purple",
          sourceNote: "来源：财政部税政司官方网站 · 2026-12-14",
        }}
        calculateMetadata={makeDynamicMeta(330, 30)}
      />
      <Composition
        id="ProgressiveLedger"
        component={ProgressiveLedger}
        durationInFrames={300}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          themeId: "brand_purple",
          sourceNote: "数据来源：财政部 2021–2025 年财政收支情况 · 华泰证券测算",
        }}
        calculateMetadata={makeDynamicMeta(300, 30)}
      />
      <Composition
        id="MicroBillLedger"
        component={MicroBillLedger as unknown as React.ComponentType<Record<string, unknown>>}
        durationInFrames={270}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          themeId: "brand_purple",
          kicker: "MICRO LEDGER · 微观拆账",
          heading: "单户月度隐性账单拆解",
          sourceNote: "来源：引线观察 · 微观账单演示口径",
        }}
        calculateMetadata={makeDynamicMeta(270, 30)}
      />
      <Composition
        id="TimelineProgression"
        component={TimelineProgression}
        durationInFrames={300}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          themeId: "brand_purple",
          sourceNote: "政策脉络｜消费税征收环节后移",
        }}
        calculateMetadata={makeDynamicMeta(300, 30)}
      />
      <Composition
        id="FlowDiagram"
        component={FlowDiagram}
        durationInFrames={315}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          themeId: "brand_purple",
          sourceNote: "机制流向｜消费税后移与收入归属",
        }}
        calculateMetadata={makeDynamicMeta(315, 30)}
      />
      <Composition
        id="CutoutAnnotated"
        component={CutoutAnnotated as unknown as React.ComponentType<Record<string, unknown>>}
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
        calculateMetadata={makeDynamicMeta(300, 30)}
      />
      <Composition
        id="ResearchVisualsDemo"
        component={ResearchVisualsDemo}
        durationInFrames={540}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          themeId: "brand_purple",
          speakerLabel: "大维 · 主讲",
          cutoutHeading: "2.5D/3D 先进封装结构拆解",
          svgHeading: "专项资金与基层激励传导机制",
          chartHeading: "医疗责任与成本分担口径对照",
        }}
        calculateMetadata={makeDynamicMeta(540, 30)}
      />
      <Composition
        id="SubtractiveBarChart"
        component={SubtractiveBarChart as unknown as React.ComponentType<Record<string, unknown>>}
        durationInFrames={180}
        fps={30}
        width={1920}
        height={1080}
        defaultProps={{
          heading: "医疗责任与成本分担口径对照",
          badgeText: "口径示例",
          sourceLabel: "信源：引线观察 · 样式演示口径",
        }}
        calculateMetadata={makeDynamicMeta(180, 30)}
      />
      <Composition
        id="LayeredSvgScene"
        component={LayeredSvgScene as unknown as React.ComponentType<Record<string, unknown>>}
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
        calculateMetadata={makeDynamicMeta(285, 30)}
      />
    </>
  );
};
