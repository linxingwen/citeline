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
export const ResearchVisualsDemo: React.FC = () => {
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
            themeId="brand_purple"
            heading="2.5D/3D 先进封装结构拆解"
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
            themeId="brand_purple"
            heading="专项资金与基层激励传导机制"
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
            heading="医疗责任与成本分担口径对照"
            badgeText="口径示例"
            sourceLabel="信源：引线观察 · 样式演示口径"
          />
        </StageShot>
      </Sequence>

      <SpeakerBadge label="大维 · 主讲" />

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
