import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame, useVideoConfig } from "remotion";
import { StageBackground } from "../components/StageBackground";
import { EDITORIAL_EASE, FONT_STACK } from "../tokens";

export interface SubtractiveBarRow {
  label: string;
  sub: string;
  value: number;
  unit?: string;
  focal?: boolean;
  enterSec?: number;
}

export interface SubtractiveBarChartProps {
  heading: string;
  badgeText?: string;
  sourceLabel?: string;
  noteText?: string;
  themeId?: "commentary_dark" | "reference_paper";
  standaloneBg?: boolean;
  maxValue?: number;
  ticks?: number[];
  rows?: SubtractiveBarRow[];
  durationInFrames?: number;
  fps?: number;
}

function formatAnimatedBarValue(targetValue: number, progress: number): string {
  const animated = targetValue * progress;
  if (Number.isInteger(targetValue)) {
    return Math.round(animated).toString();
  }
  const frac = String(targetValue).split(".")[1] ?? "";
  const decimals = Math.min(2, Math.max(1, frac.length));
  return animated.toFixed(decimals);
}

const DEFAULT_ROWS: SubtractiveBarRow[] = [
  { label: "基层一线岗位", sub: "直接面对问责与执业风险", value: 82, unit: "分位", focal: true, enterSec: 0.08 },
  { label: "科室管理层", sub: "主要承担行政与绩效扣减", value: 46, unit: "分位", focal: false, enterSec: 0.35 },
  { label: "机构层面", sub: "以民事赔付与声誉损失为主", value: 28, unit: "分位", focal: false, enterSec: 0.62 },
  { label: "保险与共担机制", sub: "制度缓冲尚未覆盖尾部风险", value: 14, unit: "分位", focal: false, enterSec: 0.88 },
];

/**
 * Production subtractive HTML/SVG animated horizontal bar chart:
 * - Supports both `commentary_dark` (default) and `reference_paper` editorial light themes
 * - Full-width reference track + vertical dashed guide ticks
 * - End-anchored live-counting value label (zero 800px scan gap)
 * - Subtle diagonal highlight sheen sweep on the focal bar during hold
 * - Renders both `sourceLabel` and `noteText` (口径说明) in the footer
 */
export const SubtractiveBarChart: React.FC<SubtractiveBarChartProps> = ({
  heading,
  badgeText = "",
  sourceLabel = "",
  noteText = "",
  themeId = "commentary_dark",
  standaloneBg = true,
  maxValue = 100,
  ticks = [0, 25, 50, 75, 100],
  rows = DEFAULT_ROWS,
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const safeMax = Math.max(1e-9, maxValue);
  const isLight = themeId === "reference_paper";

  const palette = isLight
    ? {
        fg: "#1E1B2E",
        fgSecondary: "#4A4461",
        muted: "#6A6482",
        badgeBg: "rgba(126, 121, 201, 0.12)",
        badgeBorder: "rgba(57, 60, 112, 0.24)",
        gridLine: "rgba(57, 60, 112, 0.16)",
        rowDivider: "rgba(57, 60, 112, 0.12)",
        trackBg: "rgba(57, 60, 112, 0.09)",
        barFocal: "linear-gradient(90deg, #5F59B3 0%, #8982DC 100%)",
        barNormal: "#B8B3CF",
        sweepColor: "rgba(255,255,255,0.40)",
        paperBg: "#FAF8F3",
        paperGrid: "rgba(149, 138, 175, 0.14)",
      }
    : {
        fg: "#F4F2FA",
        fgSecondary: "#DDD7EA",
        muted: "#A8A3BD",
        badgeBg: "rgba(38, 34, 53, 0.65)",
        badgeBorder: "rgba(206, 200, 222, 0.30)",
        gridLine: "rgba(215, 206, 235, 0.14)",
        rowDivider: "rgba(215, 206, 235, 0.11)",
        trackBg: "rgba(255, 255, 255, 0.065)",
        barFocal: "linear-gradient(90deg, #7C5CFA 0%, #B08CFF 100%)",
        barNormal: "#635E7A",
        sweepColor: "rgba(255,255,255,0.28)",
        paperBg: "",
        paperGrid: "",
      };

  // Gentle 15-degree highlight sheen sweep across the focal bar during hold frames
  const sweepStart = Math.max(48, Math.round(durationInFrames * 0.48));
  const sweepProgress = interpolate(frame, [sweepStart, sweepStart + 38], [-35, 130], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  return (
    <AbsoluteFill
      style={{
        fontFamily: FONT_STACK,
        color: palette.fg,
        backgroundColor: isLight ? palette.paperBg : undefined,
        backgroundImage: isLight
          ? `linear-gradient(${palette.paperGrid} 1px, transparent 1px), linear-gradient(90deg, ${palette.paperGrid} 1px, transparent 1px)`
          : undefined,
        backgroundSize: isLight ? "36px 36px" : undefined,
      }}
    >
      {standaloneBg && !isLight && <StageBackground />}

      <div
        style={{
          position: "absolute",
          top: 56,
          left: 88,
          right: 88,
          display: "flex",
          alignItems: "center",
          gap: 18,
        }}
      >
        <span style={{ fontSize: 40, fontWeight: 700, color: palette.fg }}>{heading}</span>
        {badgeText && (
          <span
            style={{
              fontSize: 19,
              fontWeight: 600,
              color: palette.fgSecondary,
              border: `1px solid ${palette.badgeBorder}`,
              padding: "4px 12px",
              borderRadius: 4,
              backgroundColor: palette.badgeBg,
            }}
          >
            {badgeText}
          </span>
        )}
      </div>

      <div style={{ position: "absolute", top: 235, left: 88, right: 210 }}>
        {/* Reference axis ticks header */}
        <div style={{ display: "grid", gridTemplateColumns: "350px 1fr", gap: 36, marginBottom: 18 }}>
          <div />
          <div style={{ position: "relative", height: 26 }}>
            {ticks.map((t) => (
              <span
                key={t}
                style={{
                  position: "absolute",
                  left: `${(t / safeMax) * 100}%`,
                  transform: "translateX(-50%)",
                  fontSize: 18,
                  color: palette.muted,
                  fontVariantNumeric: "tabular-nums",
                }}
              >
                {t}
              </span>
            ))}
          </div>
        </div>

        <div style={{ position: "relative" }}>
          <div
            style={{
              position: "absolute",
              top: 0,
              bottom: 0,
              left: 386,
              right: 0,
              pointerEvents: "none",
            }}
          >
            {ticks.map((t) => (
              <div
                key={`line-${t}`}
                style={{
                  position: "absolute",
                  left: `${(t / safeMax) * 100}%`,
                  top: 0,
                  bottom: 0,
                  borderLeft: `1px dashed ${palette.gridLine}`,
                }}
              />
            ))}
          </div>

          {rows.map((r, i) => {
            const ef = Math.round((r.enterSec ?? i * 0.25) * fps);
            const p = interpolate(frame, [ef, ef + 34], [0, 1], {
              extrapolateLeft: "clamp",
              extrapolateRight: "clamp",
              easing: EDITORIAL_EASE,
            });
            const curVal = formatAnimatedBarValue(r.value, p);
            const barWidthPct = Math.min(100, (r.value / safeMax) * 100 * p);

            return (
              <div
                key={r.label}
                style={{
                  display: "grid",
                  gridTemplateColumns: "350px 1fr",
                  alignItems: "center",
                  gap: 36,
                  padding: "36px 0",
                  borderBottom: i < rows.length - 1 ? `1px solid ${palette.rowDivider}` : "none",
                }}
              >
                <div>
                  <div
                    style={{
                      fontSize: 30,
                      fontWeight: r.focal ? 700 : 600,
                      color: r.focal ? palette.fg : palette.fgSecondary,
                    }}
                  >
                    {r.label}
                  </div>
                  <div style={{ marginTop: 7, fontSize: 21, color: palette.muted }}>
                    {r.sub}
                  </div>
                </div>

                <div
                  style={{
                    position: "relative",
                    height: 36,
                    width: "100%",
                    borderRadius: 6,
                    backgroundColor: palette.trackBg,
                  }}
                >
                  <div
                    style={{
                      position: "relative",
                      height: "100%",
                      width: `${barWidthPct}%`,
                      borderRadius: 6,
                      overflow: "hidden",
                      background: r.focal ? palette.barFocal : palette.barNormal,
                    }}
                  >
                    {r.focal && frame >= sweepStart && (
                      <div
                        style={{
                          position: "absolute",
                          top: -10,
                          bottom: -10,
                          width: 90,
                          left: `${sweepProgress}%`,
                          transform: "skewX(-18deg)",
                          background: `linear-gradient(90deg, rgba(255,255,255,0) 0%, ${palette.sweepColor} 50%, rgba(255,255,255,0) 100%)`,
                        }}
                      />
                    )}
                  </div>
                  <div
                    style={{
                      position: "absolute",
                      top: "50%",
                      left: `calc(${barWidthPct}% + 18px)`,
                      transform: "translateY(-50%)",
                      whiteSpace: "nowrap",
                      fontVariantNumeric: "tabular-nums",
                      fontSize: r.focal ? 34 : 30,
                      fontWeight: 700,
                      color: r.focal ? palette.fg : palette.fgSecondary,
                    }}
                  >
                    {curVal}
                    {r.unit && (
                      <span
                        style={{
                          fontSize: 19,
                          fontWeight: 400,
                          color: palette.muted,
                          marginLeft: 6,
                        }}
                      >
                        {r.unit}
                      </span>
                    )}
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {(noteText || sourceLabel) && (
        <div
          style={{
            position: "absolute",
            left: 88,
            right: 88,
            bottom: 42,
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 24,
            fontSize: 18,
            color: palette.muted,
          }}
        >
          <span>{noteText}</span>
          <span style={{ whiteSpace: "nowrap" }}>{sourceLabel}</span>
        </div>
      )}
    </AbsoluteFill>
  );
};
