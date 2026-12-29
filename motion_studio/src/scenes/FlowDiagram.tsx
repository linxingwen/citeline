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

  const effBoxes = boxes.length ? boxes : BOXES;
  const b0 = effBoxes[0];
  const b1 = effBoxes[1];
  const b2 = effBoxes[2];
  const b3 = effBoxes[3];

  // Derive every arrow strictly from its source & target node enterFrame so arrows NEVER float in empty space.
  const a1Start = b0 && b1 ? Math.max(b0.enterFrame + 12, b1.enterFrame - 16) : 52;
  const a1End = b0 && b1 ? Math.max(a1Start + 1, b1.enterFrame) : 78;
  const a2Start = b1 && b2 ? Math.max(b1.enterFrame + 12, b2.enterFrame - 16) : 112;
  const a2End = b1 && b2 ? Math.max(a2Start + 1, b2.enterFrame) : 138;
  const a3Start = b2 && b3 ? Math.max(b2.enterFrame + 12, b3.enterFrame - 16) : 172;
  const a3End = b2 && b3 ? Math.max(a3Start + 1, b3.enterFrame) : 198;

  const a1Prog = interpolate(frame, [a1Start, a1End], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });
  const a2Prog = interpolate(frame, [a2Start, a2End], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });
  const a3Prog = interpolate(frame, [a3Start, a3End], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  const a1Op = b0 && b1 && frame >= a1Start ? computeFocusOpacity(frame, a1Start, b2 ? b2.enterFrame : null, restoreStart, 0.45, 14) : 0;
  const a2Op = b1 && b2 && frame >= a2Start ? computeFocusOpacity(frame, a2Start, b3 ? b3.enterFrame : null, restoreStart, 0.45, 14) : 0;
  const a3Op = b2 && b3 && frame >= a3Start ? computeFocusOpacity(frame, a3Start, null, restoreStart, 0.45, 14) : 0;
  const x1Start = b0 ? b0.cx + b0.w / 2 + 11 : 526;
  const x1End = b1 ? b1.cx - b1.w / 2 - 11 : 774;
  const y1 = b0 ? b0.cy : 470;
  const x2Start = b1 ? b1.cx + b1.w / 2 + 11 : 1146;
  const x2End = b2 ? b2.cx - b2.w / 2 - 11 : 1394;
  const y2 = b1 ? b1.cy : 470;
  const x3Start = b2 ? b2.cx : 1580;
  const y3Start = b2 ? b2.cy + b2.h / 2 + 3 : 578;
  const x3End = b3 ? b3.cx + b3.w / 2 + 11 : 1216;
  const y3End = b3 ? b3.cy : 796;
  const l1 = Math.max(1, Math.abs(x1End - x1Start));
  const l2 = Math.max(1, Math.abs(x2End - x2Start));
  const l3 = Math.max(1, Math.abs(y3End - y3Start) + Math.abs(x3Start - x3End));

  return (
    <EditorialStage
      theme={theme}
      progress={frame / Math.max(1, durationInFrames - 1)}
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

        {/* Arrow 1: Node 0 -> Node 1 */}
        {b0 && b1 ? (
          <path
            d={`M ${x1Start} ${y1} L ${x1End} ${b1.cy}`}
            fill="none"
            stroke="#6DA8D6"
            strokeWidth={4}
            strokeDasharray={l1}
            strokeDashoffset={l1 * (1 - a1Prog)}
            markerEnd={a1Prog > 0.85 ? "url(#arrBlue)" : undefined}
            opacity={a1Op}
          />
        ) : null}

        {/* Arrow 2: Node 1 -> Node 2 */}
        {b1 && b2 ? (
          <path
            d={`M ${x2Start} ${y2} L ${x2End} ${b2.cy}`}
            fill="none"
            stroke="#D9665E"
            strokeWidth={4}
            strokeDasharray={l2}
            strokeDashoffset={l2 * (1 - a2Prog)}
            markerEnd={a2Prog > 0.85 ? "url(#arrRed)" : undefined}
            opacity={a2Op}
          />
        ) : null}

        {/* Arrow 3: Node 2 down -> Node 3 */}
        {b2 && b3 ? (
          <path
            d={`M ${x3Start} ${y3Start} L ${x3Start} ${y3End} L ${x3End} ${y3End}`}
            fill="none"
            stroke="#E0AE4E"
            strokeWidth={4}
            strokeLinejoin="round"
            strokeDasharray={l3}
            strokeDashoffset={l3 * (1 - a3Prog)}
            markerEnd={a3Prog > 0.85 ? "url(#arrAmber)" : undefined}
            opacity={a3Op}
          />
        ) : null}
      </svg>

      {/* Edge labels */}
      {edgeLabels[0] && b0 && b1 ? (
        <div
          style={{
            position: "absolute",
            left: (x1Start + x1End) / 2 - 60,
            width: 120,
            top: (y1 + b1.cy) / 2 - 40,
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
      {edgeLabels[1] && b1 && b2 ? (
        <div
          style={{
            position: "absolute",
            left: (x2Start + x2End) / 2 - 60,
            width: 120,
            top: (y2 + b2.cy) / 2 - 40,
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
      {effBoxes.map((b) => {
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
                fontSize: 38,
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
