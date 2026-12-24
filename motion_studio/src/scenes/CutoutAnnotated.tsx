import React from "react";
import {
  AbsoluteFill,
  Img,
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

export interface CutoutAnnotation {
  id: string;
  label: string;
  detail?: string;
  /** Target dot coordinates in 0..100 percent of the 1920x1080 frame */
  targetX: number;
  targetY: number;
  /** Optional intermediate elbow waypoint in 0..100 percent (to avoid crossing the subject) */
  elbowX?: number;
  elbowY?: number;
  /** Label anchor coordinates in 0..100 percent of the 1920x1080 frame */
  labelX: number;
  labelY: number;
  align?: "left" | "right";
  dotColor?: string;
  enterSec: number;
  blurSec?: number | null;
}

export interface CutoutAnnotatedProps {
  themeId?: string;
  heading: string;
  cutoutSrc?: string;
  featherEdges?: boolean;
  /** Set false when composed inside a parent shell that already renders <StageBackground/> */
  standaloneBg?: boolean;
  badgeText?: string;
  sourceLabel?: string;
  annotations?: CutoutAnnotation[];
  restoreAllAtSec?: number | null;
}

/**
 * Calibrated for 1000x1000 chip_cutout_raw.jpg placed at left=460, top=40:
 * - Left HBM stack top face: ~(835, 420) -> (43.5%, 38.9%)
 * - Central Die top face center: ~(955, 516) -> (49.7%, 47.8%)
 * - Right silicon interposer micro-bumps side edge: ~(1212, 578) -> (63.1%, 53.5%)
 * - Copper micro-channel grooves (front cutout zone): ~(928, 636) -> (48.3%, 58.9%)
 */
const DEFAULT_ANNOTATIONS: CutoutAnnotation[] = [
  {
    id: "hbm",
    label: "HBM 高带宽存储栈",
    detail: "多层垂直堆叠 · 缩短传输路径",
    targetX: 43.2,
    targetY: 38.2,
    elbowX: 33.0,
    elbowY: 28.5,
    labelX: 25.0,
    labelY: 28.5,
    align: "right",
    dotColor: "#7BB3D4",
    enterSec: 0.6,
    blurSec: 2.6,
  },
  {
    id: "die",
    label: "核心算力芯片（Die）",
    detail: "紧邻存储布置 · 剖面顶面区域",
    targetX: 49.4,
    targetY: 47.0,
    elbowX: 39.5,
    elbowY: 60.5,
    labelX: 25.0,
    labelY: 60.5,
    align: "right",
    dotColor: "#B08CFF",
    enterSec: 2.3,
    blurSec: 4.5,
  },
  {
    id: "interposer",
    label: "硅中介层与微凸点",
    detail: "侧面可见高密度互联微凸点层",
    targetX: 62.6,
    targetY: 54.6,
    elbowX: 70.0,
    elbowY: 39.5,
    labelX: 76.2,
    labelY: 39.5,
    align: "left",
    dotColor: "#7BB3D4",
    enterSec: 4.2,
    blurSec: 6.2,
  },
  {
    id: "coldplate",
    label: "铜质微流道冷板",
    detail: "前侧暴露阵列沟槽强化散热",
    targetX: 44.6,
    targetY: 61.2,
    elbowX: 64.0,
    elbowY: 70.0,
    labelX: 76.2,
    labelY: 70.0,
    align: "left",
    dotColor: "#E09E72",
    enterSec: 5.8,
    blurSec: null,
  },
];

export const CutoutAnnotated: React.FC<CutoutAnnotatedProps> = ({
  themeId = DEFAULT_THEME_ID,
  heading,
  cutoutSrc,
  featherEdges = true,
  standaloneBg = true,
  badgeText = "示意图",
  sourceLabel = "",
  annotations = DEFAULT_ANNOTATIONS,
  restoreAllAtSec = 7.0,
}) => {
  const theme = THEMES[themeId] ?? THEMES[DEFAULT_THEME_ID];
  const frame = useCurrentFrame();
  const { fps, width, height, durationInFrames } = useVideoConfig();

  const headingOpacity = interpolate(frame, [0, 14], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  const subjectSpring = spring({
    frame,
    fps,
    config: { damping: 22, stiffness: 120, mass: 0.9 },
  });

  // Subtle visible slow push-in + breathing float so subject never feels frozen
  const slowPush = interpolate(frame, [0, durationInFrames], [1.0, 1.042], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });
  const floatY = Math.sin(frame / 26) * 4.5;

  const restoreFrame =
    restoreAllAtSec !== null && restoreAllAtSec !== undefined
      ? Math.round(restoreAllAtSec * fps)
      : null;

  return (
    <AbsoluteFill style={{ fontFamily: FONT_STACK, color: theme.ink }}>
      {standaloneBg && <StageBackground />}

      {/* Top-left heading & minimal illustrative badge (top-right stays 100% clear) */}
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
        <span
          style={{
            fontSize: 40,
            fontWeight: 700,
            letterSpacing: "-0.01em",
            lineHeight: 1.15,
            color: "#F4F2FA",
          }}
        >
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
              letterSpacing: "0.06em",
              backgroundColor: "rgba(38, 34, 53, 0.65)",
            }}
          >
            {badgeText}
          </span>
        )}
      </div>

      {/* Soft grounded contact shadow underneath the floating isometric package */}
      <div
        style={{
          position: "absolute",
          left: "50%",
          top: "71.5%",
          width: 650,
          height: 118,
          transform: "translate(-50%, -50%)",
          background:
            "radial-gradient(ellipse at center, rgba(4, 3, 10, 0.72) 0%, rgba(4, 3, 10, 0.0) 72%)",
          filter: "blur(12px)",
          pointerEvents: "none",
          zIndex: 2,
          opacity: subjectSpring,
        }}
      />

      {/* Centered cutout subject */}
      <div
        style={{
          position: "absolute",
          left: 460,
          top: 40,
          width: 1000,
          height: 1000,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          transform: `translateY(${(1 - subjectSpring) * 14 + floatY}px) scale(${(0.95 + 0.05 * subjectSpring) * slowPush})`,
          opacity: interpolate(frame, [0, 18], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
            easing: EDITORIAL_EASE,
          }),
          zIndex: 3,
        }}
      >
        {cutoutSrc && (
          <Img
            src={cutoutSrc}
            style={{
              width: "100%",
              height: "100%",
              objectFit: "contain",
              ...(featherEdges
                ? {
                    WebkitMaskImage:
                      "radial-gradient(circle at 50% 52%, #000 50%, transparent 74%)",
                    maskImage:
                      "radial-gradient(circle at 50% 52%, #000 50%, transparent 74%)",
                  }
                : {}),
            }}
          />
        )}
      </div>

      {/* Hairline SVG leader lines with crisp high-contrast target dots */}
      <svg
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        style={{ position: "absolute", inset: 0, pointerEvents: "none", zIndex: 6 }}
      >
        {annotations.map((ann) => {
          const enterFrame = Math.round(ann.enterSec * fps);
          const blurFrame =
            ann.blurSec !== null && ann.blurSec !== undefined
              ? Math.round(ann.blurSec * fps)
              : null;
          // Raised resting opacity (0.52) so unfocused items remain legible on mobile
          const opacity = computeFocusOpacity(
            frame,
            enterFrame,
            blurFrame,
            restoreFrame,
            0.52,
            16
          );
          const drawProgress = interpolate(
            frame,
            [enterFrame, enterFrame + 20],
            [0, 1],
            {
              extrapolateLeft: "clamp",
              extrapolateRight: "clamp",
              easing: EDITORIAL_EASE,
            }
          );

          const tx = (ann.targetX / 100) * width;
          const ty = (ann.targetY / 100) * height;
          const lx = (ann.labelX / 100) * width;
          const ly = (ann.labelY / 100) * height;
          const ex = ann.elbowX !== undefined ? (ann.elbowX / 100) * width : tx + (lx - tx) * 0.56;
          const ey = ann.elbowY !== undefined ? (ann.elbowY / 100) * height : ly;
          const d = `M ${tx} ${ty} L ${ex} ${ey} L ${lx} ${ly}`;
          const dotCol = ann.dotColor || "#B08CFF";

          return (
            <g key={ann.id} opacity={opacity}>
              <path
                d={d}
                fill="none"
                stroke={dotCol === "#B08CFF" ? "#B08CFF" : "rgba(224,218,238,0.85)"}
                strokeWidth={dotCol === "#B08CFF" ? 2.2 : 1.7}
                pathLength={1}
                strokeDasharray={1}
                strokeDashoffset={1 - drawProgress}
              />
              {/* Outer halo ring for strong contrast on bright/metallic chip faces */}
              <circle
                cx={tx}
                cy={ty}
                r={12}
                fill="rgba(18, 16, 26, 0.35)"
                stroke={dotCol}
                strokeWidth={1.2}
                opacity={0.75}
              />
              <circle
                cx={tx}
                cy={ty}
                r={5.8}
                fill={dotCol}
                stroke="#14121D"
                strokeWidth={2.2}
              />
            </g>
          );
        })}
      </svg>

      {/* Unboxed margin HTML labels */}
      {annotations.map((ann) => {
        const enterFrame = Math.round(ann.enterSec * fps);
        const blurFrame =
          ann.blurSec !== null && ann.blurSec !== undefined
            ? Math.round(ann.blurSec * fps)
            : null;
        const opacity = computeFocusOpacity(
          frame,
          enterFrame,
          blurFrame,
          restoreFrame,
          0.52,
          16
        );
        const slide = interpolate(frame, [enterFrame, enterFrame + 18], [10, 0], {
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
          easing: EDITORIAL_EASE,
        });
        const isRightAlign = ann.align === "right";
        const lx = (ann.labelX / 100) * width;
        const ly = (ann.labelY / 100) * height;

        return (
          <div
            key={`${ann.id}-label`}
            style={{
              position: "absolute",
              left: isRightAlign ? undefined : lx + 16,
              right: isRightAlign ? width - lx + 16 : undefined,
              top: ly - 22,
              textAlign: isRightAlign ? "right" : "left",
              maxWidth: 340,
              opacity,
              transform: `translateY(${slide}px)`,
              zIndex: 10,
            }}
          >
            <div
              style={{
                fontSize: 28,
                fontWeight: 700,
                color: "#F4F2FA",
                lineHeight: 1.25,
                textShadow: "0 2px 12px rgba(10, 8, 16, 0.75)",
              }}
            >
              {ann.label}
            </div>
            {ann.detail && (
              <div
                style={{
                  marginTop: 6,
                  fontSize: 21,
                  fontWeight: 400,
                  color: "#ADA7C2",
                  fontVariantNumeric: "tabular-nums",
                  lineHeight: 1.35,
                  textShadow: "0 2px 12px rgba(10, 8, 16, 0.75)",
                }}
              >
                {ann.detail}
              </div>
            )}
          </div>
        );
      })}

      {/* Source strip kept clear of persistent speaker pill */}
      {sourceLabel && (
        <div
          style={{
            position: "absolute",
            right: 88,
            bottom: 42,
            fontSize: 18,
            color: "#9E98B3",
            letterSpacing: "0.02em",
            zIndex: 10,
          }}
        >
          {sourceLabel}
        </div>
      )}
    </AbsoluteFill>
  );
};
