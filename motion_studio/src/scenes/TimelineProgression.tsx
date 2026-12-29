import React from "react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { EditorialStage } from "../components/EditorialStage";
import {
  computeActiveWeight,
  computeFocusOpacity,
  DEFAULT_THEME_ID,
  EDITORIAL_EASE,
  mixHex,
  THEMES,
  ThemeId,
} from "../tokens";

export interface TimelineNode {
  year: string;
  title: string;
  tag: string;
  x: number;
  above: boolean;
  enterFrame: number;
  blurFrame: number | null;
}

const NODES: TimelineNode[] = [
  { year: "2019", title: "国务院发文", tag: "提出后移方向", x: 280, above: true, enterFrame: 16, blurFrame: 76 },
  { year: "2021", title: "土地峰值", tag: "87,051 亿元", x: 730, above: false, enterFrame: 74, blurFrame: 136 },
  { year: "2024", title: "三中全会", tag: "稳步推进", x: 1180, above: true, enterFrame: 134, blurFrame: 196 },
  { year: "2026.12", title: "首批 5 品目", tag: "暂归中央收入", x: 1630, above: false, enterFrame: 194, blurFrame: null },
];

const AXIS_Y = 540;
const AXIS_LEFT = 220;
const AXIS_RIGHT = 1700;

export interface TimelineProgressionProps {
  themeId?: ThemeId;
  sourceNote?: string;
  nodes?: TimelineNode[];
  durationInFrames?: number;
  fps?: number;
}

export const TimelineProgression: React.FC<TimelineProgressionProps> = ({
  themeId = DEFAULT_THEME_ID,
  sourceNote = "政策脉络｜消费税征收环节后移",
  nodes = NODES,
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const theme = THEMES[themeId] ?? THEMES[DEFAULT_THEME_ID];
  const restoreStart = Math.max(60, durationInFrames - 52);

  // Smooth continuous progress spine driven directly by frame (zero stutter)
  const activeNodes = nodes.length >= 2 ? nodes : NODES;
  const spineProgress = interpolate(
    frame,
    activeNodes.map((n) => n.enterFrame),
    activeNodes.map((n) => (n.x - AXIS_LEFT) / (AXIS_RIGHT - AXIS_LEFT)),
    {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
      easing: EDITORIAL_EASE,
    }
  );
  const spineX = AXIS_LEFT + (AXIS_RIGHT - AXIS_LEFT) * spineProgress;

  const endAll = interpolate(frame, [restoreStart, restoreStart + 18], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  return (
    <div
      style={{
        position: "relative",
        width: 1920,
        height: 1080,
        overflow: "hidden",
        backgroundColor: "#16182C",
        backgroundImage:
          "linear-gradient(to right, #1E213B 1px, transparent 1px), linear-gradient(to bottom, #1E213B 1px, transparent 1px)",
        backgroundSize: "48px 48px",
        fontFamily: '"Microsoft YaHei", "PingFang SC", "Noto Sans SC", sans-serif',
      }}
    >
      <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
        {/* Base axis track */}
        <line
          x1={AXIS_LEFT}
          y1={AXIS_Y}
          x2={AXIS_RIGHT}
          y2={AXIS_Y}
          stroke={theme.border}
          strokeWidth={4}
          strokeLinecap="round"
        />

        {/* Smooth animated crimson spine */}
        {frame >= activeNodes[0].enterFrame && (
          <line
            x1={activeNodes[0].x}
            y1={AXIS_Y}
            x2={spineX}
            y2={AXIS_Y}
            stroke={theme.accent}
            strokeWidth={6}
            strokeLinecap="round"
          />
        )}

        {/* Nodes rendered with pure continuous interpolation */}
        {activeNodes.map((n) => {
          const op = computeFocusOpacity(frame, n.enterFrame, n.blurFrame, restoreStart, 0.42, 18);
          const actW = computeActiveWeight(frame, n.enterFrame, n.blurFrame, 16);
          const colorMix = Math.max(actW, endAll);
          const nodeCol = mixHex(theme.inkMuted, theme.accent, colorMix);

          const pop = spring({
            frame: Math.max(0, frame - n.enterFrame),
            fps,
            config: { damping: 16, stiffness: 160, mass: 0.7 },
          });
          const stemLen = 74 * pop;
          const haloR = 29 * actW;

          return (
            <g key={n.year} opacity={op}>
              {/* Vertical connector stem */}
              <line
                x1={n.x}
                y1={n.above ? AXIS_Y - 14 : AXIS_Y + 14}
                x2={n.x}
                y2={n.above ? AXIS_Y - 14 - stemLen : AXIS_Y + 14 + stemLen}
                stroke={nodeCol}
                strokeWidth={3}
                strokeLinecap="round"
              />

              {/* Soft active halo */}
              {actW > 0.02 && (
                <circle cx={n.x} cy={AXIS_Y} r={haloR} fill={theme.accent} opacity={0.14 * actW} />
              )}

              {/* Crisp center dot */}
              <circle
                cx={n.x}
                cy={AXIS_Y}
                r={12 + 4 * actW}
                fill={colorMix > 0.5 ? nodeCol : theme.surface}
                stroke={nodeCol}
                strokeWidth={4}
              />
            </g>
          );
        })}
      </svg>

      {/* Crisp HTML typography aligned to exact SVG coordinates (superior CJK antialiasing) */}
      {activeNodes.map((n) => {
        const op = computeFocusOpacity(frame, n.enterFrame, n.blurFrame, restoreStart, 0.42, 18);
        const actW = computeActiveWeight(frame, n.enterFrame, n.blurFrame, 16);
        const yearCol = mixHex(theme.inkSecondary, theme.accent, Math.max(actW, endAll));
        const shift = interpolate(frame, [n.enterFrame, n.enterFrame + 20], [n.above ? 18 : -18, 0], {
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
          easing: EDITORIAL_EASE,
        });

        return (
          <div
            key={`lbl-${n.year}`}
            style={{
              position: "absolute",
              left: n.x - 180,
              width: 360,
              top: n.above ? AXIS_Y - 242 : AXIS_Y + 106,
              textAlign: "center",
              opacity: op,
              transform: `translateY(${shift}px)`,
            }}
          >
            <div style={{ fontSize: 48, fontWeight: 700, color: yearCol, lineHeight: 1.15 }}>
              {n.year}
            </div>
            <div style={{ fontSize: 32, fontWeight: 700, color: theme.ink, marginTop: 10 }}>
              {n.title}
            </div>
            <div style={{ fontSize: 23, color: theme.inkMuted, marginTop: 6 }}>{n.tag}</div>
          </div>
        );
      })}
      {sourceNote ? (
        <div
          style={{
            position: "absolute",
            left: 152,
            right: 152,
            top: 858,
            height: 26,
            fontSize: 18,
            color: "#A6A8C6",
          }}
        >
          {sourceNote}
        </div>
      ) : null}
    </div>
  );
};
