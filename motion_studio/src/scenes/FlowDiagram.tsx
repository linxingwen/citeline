import React from "react";
import { interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { EditorialStage } from "../components/EditorialStage";
import {
  borderColorForState,
  computeActiveWeight,
  computeFocusOpacity,
  DEFAULT_THEME_ID,
  EDITORIAL_EASE,
  THEMES,
  ThemeId,
} from "../tokens";

export interface FlowBox {
  id: string;
  cx: number;
  cy: number;
  w: number;
  h: number;
  tag: string;
  title: string;
  sub: string;
  color: string;
  enterFrame: number;
  blurFrame: number | null;
  isBottom?: boolean;
}

const BOXES: FlowBox[] = [
  {
    id: "old",
    cx: 340,
    cy: 470,
    w: 350,
    h: 210,
    tag: "旧环节",
    title: "生产 / 进口",
    sub: "税源集中产地",
    color: "#6DA8D6",
    enterFrame: 16,
    blurFrame: 78,
  },
  {
    id: "new",
    cx: 960,
    cy: 470,
    w: 350,
    h: 210,
    tag: "新环节",
    title: "批发 / 零售",
    sub: "税源迁至消费地",
    color: "#52B79A",
    enterFrame: 76,
    blurFrame: 138,
  },
  {
    id: "gate",
    cx: 1580,
    cy: 470,
    w: 350,
    h: 210,
    tag: "归属闸门",
    title: "暂归中央",
    sub: "待数据稳定再下划",
    color: "#D9665E",
    enterFrame: 136,
    blurFrame: 198,
  },
  {
    id: "impact",
    cx: 960,
    cy: 796,
    w: 490,
    h: 122,
    tag: "对地方短期增量",
    title: "≈ 0（过渡期）",
    sub: "",
    color: "#E0AE4E",
    enterFrame: 196,
    blurFrame: null,
  },
];

export interface FlowDiagramProps {
  themeId?: ThemeId;
  sourceNote?: string;
  boxes?: FlowBox[];
  edgeLabels?: [string, string];
  durationInFrames?: number;
  fps?: number;
}

export const FlowDiagram: React.FC<FlowDiagramProps> = ({
  themeId = DEFAULT_THEME_ID,
  sourceNote = "机制流向",
  boxes = BOXES,
  edgeLabels = ["", ""],
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const theme = THEMES[themeId] ?? THEMES[DEFAULT_THEME_ID];
  const isDark = theme.id === "editorial_slate";
  const restoreStart = Math.max(60, durationInFrames - 63);

  const endAll = interpolate(frame, [restoreStart, restoreStart + 18], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  // Smooth SVG path stroke-dashoffset lengths
  const a1Prog = interpolate(frame, [52, 78], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });
  const a2Prog = interpolate(frame, [112, 138], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });
  const a3Prog = interpolate(frame, [172, 198], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  const a1Op = computeFocusOpacity(frame, 52, 138, restoreStart, 0.45, 18);
  const a2Op = computeFocusOpacity(frame, 112, 198, restoreStart, 0.45, 18);
  const a3Op = computeFocusOpacity(frame, 172, null, restoreStart, 0.45, 18);

  const l1 = 248;
  const l2 = 248;
  const l3 = 221 + 365; // L-shaped path down then left

  return (
    <EditorialStage
      theme={theme}
      progress={frame / (durationInFrames - 1)}
      sourceNote={sourceNote}
    >
      {/* Vector arrows with continuous stroke-dashoffset + opacity fade */}
      <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
        <defs>
          <marker id="arrBlue" markerWidth="12" markerHeight="12" refX="8" refY="6" orient="auto">
            <path d="M0,1 L10,6 L0,11 Z" fill="#6DA8D6" />
          </marker>
          <marker id="arrRed" markerWidth="12" markerHeight="12" refX="8" refY="6" orient="auto">
            <path d="M0,1 L10,6 L0,11 Z" fill="#D9665E" />
          </marker>
          <marker id="arrAmber" markerWidth="12" markerHeight="12" refX="8" refY="6" orient="auto">
            <path d="M0,1 L10,6 L0,11 Z" fill="#E0AE4E" />
          </marker>
        </defs>

        {/* Arrow 1: Old -> New */}
        <path
          d="M 526 470 L 774 470"
          fill="none"
          stroke="#6DA8D6"
          strokeWidth={4}
          strokeDasharray={l1}
          strokeDashoffset={l1 * (1 - a1Prog)}
          markerEnd={a1Prog > 0.85 ? "url(#arrBlue)" : undefined}
          opacity={a1Op}
        />

        {/* Arrow 2: New -> Gate */}
        <path
          d="M 1146 470 L 1394 470"
          fill="none"
          stroke="#D9665E"
          strokeWidth={4}
          strokeDasharray={l2}
          strokeDashoffset={l2 * (1 - a2Prog)}
          markerEnd={a2Prog > 0.85 ? "url(#arrRed)" : undefined}
          opacity={a2Op}
        />

        {/* Arrow 3: Gate down -> Impact */}
        <path
          d="M 1580 578 L 1580 796 L 1216 796"
          fill="none"
          stroke="#E0AE4E"
          strokeWidth={4}
          strokeLinejoin="round"
          strokeDasharray={l3}
          strokeDashoffset={l3 * (1 - a3Prog)}
          markerEnd={a3Prog > 0.85 ? "url(#arrAmber)" : undefined}
          opacity={a3Op}
        />
      </svg>

      {/* Edge labels */}
      {edgeLabels[0] ? (
        <div
          style={{
            position: "absolute",
            left: 590,
            width: 120,
            top: 430,
            textAlign: "center",
            fontSize: 21,
            fontWeight: 700,
            color: "#6DA8D6",
            opacity: a1Op * Math.min(1, Math.max(0, (a1Prog - 0.35) / 0.5)),
          }}
        >
          {edgeLabels[0]}
        </div>
      ) : null}
      {edgeLabels[1] ? (
        <div
          style={{
            position: "absolute",
            left: 1210,
            width: 120,
            top: 430,
            textAlign: "center",
            fontSize: 21,
            fontWeight: 700,
            color: "#D9665E",
            opacity: a2Op * Math.min(1, Math.max(0, (a2Prog - 0.35) / 0.5)),
          }}
        >
          {edgeLabels[1]}
        </div>
      ) : null}

      {/* Nodes: EVERY property smoothly interpolated (zero hard switches) */}
      {(boxes.length ? boxes : BOXES).map((b) => {
        const op = computeFocusOpacity(frame, b.enterFrame, b.blurFrame, restoreStart, 0.42, 18);
        const actW = computeActiveWeight(frame, b.enterFrame, b.blurFrame, 16);
        const borderWeight = Math.max(actW, endAll);
        const enterSpring = spring({
          frame: Math.max(0, frame - b.enterFrame),
          fps,
          config: { damping: 18, stiffness: 150, mass: 0.75 },
        });
        const yOff = (1 - enterSpring) * 20;
        const scale = 0.985 + 0.015 * actW;
        const isBottom = Boolean(b.isBottom) || b.id === "impact" || b.cy > 650;

        return (
          <div
            key={b.id}
            style={{
              position: "absolute",
              left: b.cx - b.w / 2,
              top: b.cy - b.h / 2,
              width: b.w,
              height: b.h,
              opacity: op,
              transform: `translateY(${yOff}px) scale(${scale})`,
              backgroundColor: theme.surface,
              borderRadius: 14,
              border: `2.5px solid ${borderColorForState(isDark, b.color, borderWeight)}`,
              boxShadow: `0 ${12 + 12 * actW}px ${26 + 22 * actW}px rgba(0, 0, 0, ${0.22 + 0.18 * actW})`,
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              boxSizing: "border-box",
              padding: "16px 24px",
            }}
          >
            {/* Top accent bar smoothly fades with focus */}
            {!isBottom && (
              <div
                style={{
                  position: "absolute",
                  top: 0,
                  left: 36,
                  right: 36,
                  height: 6,
                  borderBottomLeftRadius: 4,
                  borderBottomRightRadius: 4,
                  backgroundColor: b.color,
                  opacity: 0.45 + 0.55 * borderWeight,
                }}
              />
            )}

            <div
              style={{
                fontSize: isBottom ? 22 : 21,
                fontWeight: 700,
                color: b.color,
                letterSpacing: "0.04em",
              }}
            >
              {b.tag}
            </div>
            <div
              style={{
                fontSize: isBottom ? 38 : 38,
                fontWeight: 700,
                color: isBottom ? b.color : theme.ink,
                marginTop: 10,
              }}
            >
              {b.title}
            </div>
            {b.sub ? (
              <div style={{ fontSize: 22, color: theme.inkMuted, marginTop: 10 }}>{b.sub}</div>
            ) : null}
          </div>
        );
      })}
    </EditorialStage>
  );
};
