import React from "react";
import { AbsoluteFill, Sequence, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import { StageBackground } from "../components/StageBackground";
import { SpeakerBadge, StageShot } from "../components/StageChrome";
import { CutoutAnnotated } from "./CutoutAnnotated";
import { LayeredSvgScene } from "./LayeredSvgScene";
import { SubtractiveBarChart } from "./SubtractiveBarChart";

/**
 * 18-second (540 frames @ 30fps) showcase built purely from reusable production components.
 * Zero ad-hoc styling or duplicate chrome: every scene shares <StageBackground/>,
 * <SpeakerBadge/>, and <StageShot/> Exit(8f)->Gap(2f)->Enter(14f) transitions.
 */
import { ThemeId } from "../tokens";

export interface ResearchVisualsDemoProps {
  themeId?: ThemeId;
  speakerLabel?: string;
  cutoutHeading?: string;
  svgHeading?: string;
  chartHeading?: string;
  durationInFrames?: number;
  fps?: number;
}

export const ResearchVisualsDemo: React.FC<ResearchVisualsDemoProps> = ({
  themeId = "brand_purple",
  speakerLabel = "大维 · 主讲",
  cutoutHeading = "2.5D/3D 先进封装结构拆解",
  svgHeading = "专项资金与基层激励传导机制",
  chartHeading = "医疗责任与成本分担口径对照",
}) => {
  const frame = useCurrentFrame();
  const { durationInFrames } = useVideoConfig();
  const pct = Math.min(100, (frame / Math.max(1, durationInFrames - 1)) * 100);

  return (
    <AbsoluteFill>
      <StageBackground />

      <Sequence from={0} durationInFrames={252}>
        <StageShot exitFrames={8} enterGapFrames={0}>
          <CutoutAnnotated
            standaloneBg={false}
            themeId={themeId}
            heading={cutoutHeading}
            cutoutSrc={staticFile("samples/chip_cutout_raw.jpg")}
            featherEdges={true}
            badgeText="示意图"
            sourceLabel="信源：引线观察 · 工程结构示意（非实拍）"
            restoreAllAtSec={6.8}
          />
        </StageShot>
      </Sequence>

      <Sequence from={254} durationInFrames={150}>
        <StageShot exitFrames={8} enterGapFrames={2}>
          <LayeredSvgScene
            standaloneBg={false}
            themeId={themeId}
            heading={svgHeading}
            badgeText="传导示意图"
            sourceLabel="信源：引线观察 · 机制分析示意"
            restoreAllAtSec={3.9}
          />
        </StageShot>
      </Sequence>

      <Sequence from={406} durationInFrames={134}>
        <StageShot exitFrames={0} enterGapFrames={2}>
          <SubtractiveBarChart
            standaloneBg={false}
            heading={chartHeading}
            badgeText="口径示例"
            sourceLabel="信源：引线观察 · 样式演示口径"
          />
        </StageShot>
      </Sequence>

      <SpeakerBadge label={speakerLabel} />

      {/* Subtle top edge progress indicator (avoids Bilibili bottom scrubber collision) */}
      <div
        style={{
          position: "absolute",
          left: 0,
          right: 0,
          top: 0,
          height: 3,
          backgroundColor: "rgba(215, 206, 235, 0.10)",
          zIndex: 50,
        }}
      >
        <div
          style={{
            height: "100%",
            width: `${pct}%`,
            background: "linear-gradient(90deg, #7C5CFA 0%, #B08CFF 100%)",
          }}
        />
      </div>
    </AbsoluteFill>
  );
};
