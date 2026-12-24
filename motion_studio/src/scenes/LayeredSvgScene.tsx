import React from "react";
import {
  AbsoluteFill,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";
import {
  DEFAULT_THEME_ID,
  EDITORIAL_EASE,
  FONT_STACK,
  THEMES,
  computeFocusOpacity,
} from "../tokens";
import { StageBackground } from "../components/StageBackground";

export interface MechanismNode {
  id: string;
  stepTag: string;
  title: string;
  summary: string;
  metric?: string;
  accentHex: string;
  enterSec: number;
  blurSec?: number | null;
  /** Optional short label shown on the bottom tension ribbon synced with this node */
  ribbonLabel?: string;
}

export interface LayeredSvgSceneProps {
  themeId?: string;
  heading: string;
  badgeText?: string;
  sourceLabel?: string;
  standaloneBg?: boolean;
  nodes?: MechanismNode[];
  restoreAllAtSec?: number | null;
}

const DEFAULT_NODES: MechanismNode[] = [
  {
    id: "upstream",
    stepTag: "01 · 源头拨付",
    title: "上游政策与预算",
    summary: "中央或省级专项资金定额下达，考核指标集中于开工进度与资金拨付率",
    metric: "重建设 · 强督办",
    ribbonLabel: "高关注 · 强督办",
    accentHex: "#6B9EFF",
    enterSec: 0.25,
    blurSec: 1.75,
  },
  {
    id: "middle",
    stepTag: "02 · 制度扭曲点",
    title: "地方配套与考核",
    summary: "考核期看“完成率”，很少跟踪验收后的长期运营现金流与维保投入",
    metric: "配套压力 30%–50%",
    ribbonLabel: "指标切换 · 责任脱钩",
    accentHex: "#A47DFF",
    enterSec: 1.45,
    blurSec: 3.05,
  },
  {
    id: "outcome",
    stepTag: "03 · 终端后果",
    title: "基层运维承压",
    summary: "后期运营缺口逐步转嫁基层预算，容易出现闲置、低效或被迫外包",
    metric: "责任切换 · 长期失血",
    ribbonLabel: "低关注 · 运维承压",
    accentHex: "#5AD1B8",
    enterSec: 2.7,
    blurSec: null,
  },
];

/**
 * Balanced 3-node layered mechanism scene with in-card copy, top accent bars,
 * animated directional flow arrows (stroke-dashoffset pulse), and unified stage background.
 */
export const LayeredSvgScene: React.FC<LayeredSvgSceneProps> = ({
  themeId = DEFAULT_THEME_ID,
  heading,
  badgeText = "传导示意图",
  sourceLabel = "",
  standaloneBg = true,
  nodes = DEFAULT_NODES,
  restoreAllAtSec = 3.9,
}) => {
  const theme = THEMES[themeId] ?? THEMES[DEFAULT_THEME_ID];
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const headingOpacity = interpolate(frame, [0, 14], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  const restoreFrame =
    restoreAllAtSec !== null && restoreAllAtSec !== undefined
      ? Math.round(restoreAllAtSec * fps)
      : null;

  // Continuous directional pulse along SVG connectors
  const dashOffset = -frame * 1.1;

  return (
    <AbsoluteFill style={{ fontFamily: FONT_STACK, color: theme.ink }}>
      {standaloneBg && <StageBackground />}

      {/* Top-left heading (top-right stays 100% clear) */}
      <div
        style={{
          position: "absolute",
          top: 56,
          left: 88,
          display: "flex",
          alignItems: "center",
          gap: 18,
          opacity: headingOpacity,
          zIndex: 10,
        }}
      >
        <span style={{ fontSize: 40, fontWeight: 700, color: "#F4F2FA" }}>
          {heading}
        </span>
        {badgeText && (
          <span
            style={{
              fontSize: 19,
              fontWeight: 600,
              color: "#CEC8DE",
              border: "1px solid rgba(206, 200, 222, 0.30)",
              padding: "4px 12px",
              borderRadius: 4,
              backgroundColor: "rgba(38, 34, 53, 0.65)",
            }}
          >
            {badgeText}
          </span>
        )}
      </div>

      {/* Balanced 3-column flow grid with animated directional arrows */}
      <div
        style={{
          position: "absolute",
          top: 235,
          left: 88,
          right: 88,
          display: "grid",
          gridTemplateColumns: "1fr 78px 1fr 78px 1fr",
          alignItems: "center",
        }}
      >
        {nodes.map((node, idx) => {
          const enterFrame = Math.round(node.enterSec * fps);
          const blurFrame =
            node.blurSec !== null && node.blurSec !== undefined
              ? Math.round(node.blurSec * fps)
              : null;
          const opacity = computeFocusOpacity(
            frame,
            enterFrame,
            blurFrame,
            restoreFrame,
            0.52,
            14
          );
          const enterSpring = spring({
            frame: Math.max(0, frame - enterFrame),
            fps,
            config: { damping: 22, stiffness: 150, mass: 0.85 },
          });

          const isFocalActive =
            frame >= enterFrame && (blurFrame === null || frame < blurFrame);

          return (
            <React.Fragment key={node.id}>
              <div
                style={{
                  position: "relative",
                  height: 360,
                  borderRadius: 12,
                  backgroundColor: isFocalActive
                    ? "rgba(42, 37, 60, 0.88)"
                    : "rgba(30, 27, 42, 0.72)",
                  border: `1px solid ${
                    isFocalActive ? `${node.accentHex}88` : "rgba(215, 206, 235, 0.14)"
                  }`,
                  boxShadow: isFocalActive
                    ? `0 20px 44px rgba(8, 6, 16, 0.55), 0 0 28px ${node.accentHex}20`
                    : "0 12px 28px rgba(8, 6, 16, 0.35)",
                  overflow: "hidden",
                  opacity: opacity * enterSpring,
                  transform: `translateY(${(1 - enterSpring) * 18}px)`,
                  padding: "36px 34px 32px 34px",
                  display: "flex",
                  flexDirection: "column",
                  justifyContent: "space-between",
                }}
              >
                {/* Top 3px semantic accent bar */}
                <div
                  style={{
                    position: "absolute",
                    top: 0,
                    left: 0,
                    right: 0,
                    height: 3,
                    backgroundColor: node.accentHex,
                  }}
                />

                <div>
                  <div
                    style={{
                      fontSize: 18,
                      fontWeight: 600,
                      color: node.accentHex,
                      letterSpacing: "0.04em",
                    }}
                  >
                    {node.stepTag}
                  </div>
                  <div
                    style={{
                      marginTop: 14,
                      fontSize: 34,
                      fontWeight: 700,
                      color: "#F4F2FA",
                      lineHeight: 1.2,
                    }}
                  >
                    {node.title}
                  </div>
                  <div
                    style={{
                      marginTop: 20,
                      fontSize: 22,
                      color: "#C4BED6",
                      lineHeight: 1.55,
                    }}
                  >
                    {node.summary}
                  </div>
                </div>

                {node.metric && (
                  <div
                    style={{
                      fontSize: 21,
                      fontWeight: 600,
                      color: isFocalActive ? "#F4F2FA" : "#B7B1C9",
                      fontVariantNumeric: "tabular-nums",
                      borderTop: "1px solid rgba(215, 206, 235, 0.12)",
                      paddingTop: 16,
                    }}
                  >
                    {node.metric}
                  </div>
                )}
              </div>

              {/* Animated directional arrow connector: strictly appears AFTER preceding card settles */}
              {idx < nodes.length - 1 && (() => {
                const arrowEnter = Math.round(nodes[idx + 1].enterSec * fps) - 6;
                const drawP = interpolate(frame, [arrowEnter, arrowEnter + 14], [0, 1], {
                  extrapolateLeft: "clamp",
                  extrapolateRight: "clamp",
                  easing: EDITORIAL_EASE,
                });
                return (
                  <svg width="78" height="40" viewBox="0 0 78 40" style={{ opacity: drawP > 0.02 ? 1 : 0 }}>
                    <defs>
                      <marker
                        id={`arrow-${idx}`}
                        markerWidth="10"
                        markerHeight="10"
                        refX="7"
                        refY="4.5"
                        orient="auto"
                      >
                        <polygon
                          points="0,0 10,4.5 0,9"
                          fill={nodes[idx + 1].accentHex}
                        />
                      </marker>
                    </defs>
                    <line
                      x1="6"
                      y1="20"
                      x2={6 + 60 * drawP}
                      y2="20"
                      stroke={nodes[idx + 1].accentHex}
                      strokeWidth="2.8"
                      strokeDasharray="7 6"
                      strokeDashoffset={dashOffset}
                      markerEnd={drawP > 0.65 ? `url(#arrow-${idx})` : undefined}
                      opacity={0.95}
                    />
                  </svg>
                );
              })()}
            </React.Fragment>
          );
        })}
      </div>

      {/* Bottom tension summary ribbon synced 1:1 with each node's activeStep focus */}
      {nodes.some((n) => Boolean(n.ribbonLabel)) && (
        <div
          style={{
            position: "absolute",
            left: 88,
            right: 88,
            bottom: 148,
            display: "grid",
            gridTemplateColumns: "1fr 78px 1fr 78px 1fr",
          }}
        >
          {nodes.map((node, idx) => {
            const ef = Math.round(node.enterSec * fps);
            const bf = node.blurSec != null ? Math.round(node.blurSec * fps) : null;
            const op = computeFocusOpacity(frame, ef, bf, restoreFrame, 0.45, 14);
            const isHot = frame >= ef && (bf === null || frame < bf || (restoreFrame !== null && frame >= restoreFrame));
            return (
              <React.Fragment key={`${node.id}-ribbon`}>
                <div style={{ display: "flex", alignItems: "center", gap: 12, opacity: op }}>
                  <div style={{ flex: 1, height: 6, borderRadius: 3, backgroundColor: node.accentHex }} />
                  <span
                    style={{
                      fontSize: 19,
                      color: isHot ? "#F4F2FA" : "#B8B2CA",
                      whiteSpace: "nowrap",
                      fontWeight: isHot ? 700 : 500,
                    }}
                  >
                    {node.ribbonLabel || ""}
                  </span>
                </div>
                {idx < nodes.length - 1 && <div />}
              </React.Fragment>
            );
          })}
        </div>
      )}

      {sourceLabel && (
        <div
          style={{
            position: "absolute",
            right: 88,
            bottom: 42,
            fontSize: 18,
            color: "#9E98B3",
          }}
        >
          {sourceLabel}
        </div>
      )}
    </AbsoluteFill>
  );
};
