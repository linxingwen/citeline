import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame, useVideoConfig } from "remotion";
import {
  computeActiveWeight,
  computeFocusOpacity,
  EDITORIAL_EASE,
  FONT_STACK,
  ThemeId,
} from "../tokens";

export interface LedgerRow {
  idx: string;
  label: string;
  value: number;
  unit: string;
  ratio: number;
  color: string;
  enterFrame: number;
  blurFrame: number | null;
  decimals?: number;
}

const ROWS: LedgerRow[] = [
  {
    idx: "01",
    label: "2021 土地出让峰值",
    value: 87051,
    unit: "亿元",
    ratio: 1.0,
    color: "#3A6B9C",
    enterFrame: 18,
    blurFrame: 92,
  },
  {
    idx: "02",
    label: "2021–25 土地缩水额",
    value: 45533,
    unit: "亿元",
    ratio: 0.523,
    color: "#C8322B",
    enterFrame: 90,
    blurFrame: 162,
  },
  {
    idx: "03",
    label: "2027 首批后移中枢",
    value: 1200,
    unit: "亿元",
    ratio: 0.026,
    color: "#2F6F5E",
    enterFrame: 160,
    blurFrame: null,
  },
];

export interface ProgressiveLedgerProps {
  themeId?: ThemeId;
  headline?: string;
  kicker?: string;
  sourceNote?: string;
  rows?: LedgerRow[];
  durationInFrames?: number;
  fps?: number;
}

/**
 * Economist / Financial Times inspired editorial data ledger.
 * Zero grid clutter, zero rounded SaaS cards, zero glowing shadows, zero pill bars.
 */
export const ProgressiveLedger: React.FC<ProgressiveLedgerProps> = ({
  themeId = "editorial_warm",
  headline = "",
  kicker = "DATA BRIEF · 关键账本",
  sourceNote = "",
  rows = ROWS,
}) => {
  const frame = useCurrentFrame();
  const { durationInFrames } = useVideoConfig();
  const isDark = themeId === "editorial_slate";
  const bg = isDark ? "#14161B" : "#F4F1EA";
  const ink = isDark ? "#ECEAE4" : "#181A1F";
  const inkMuted = isDark ? "#9CA0A8" : "#5F5A51";
  const rule = isDark ? "rgba(236, 234, 228, 0.16)" : "#D1C9BA";
  const track = isDark ? "rgba(236, 234, 228, 0.09)" : "#E3DDD0";
  const accentRed = "#C8322B";

  const restoreStart = Math.max(60, durationInFrames - 60);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: bg,
        color: ink,
        fontFamily: FONT_STACK,
        padding: "0 120px 168px 120px",
        boxSizing: "border-box",
      }}
    >
      {/* Signature Economist-style crimson top rule */}
      <div
        style={{
          position: "absolute",
          top: 0,
          left: 0,
          right: 0,
          height: 6,
          backgroundColor: accentRed,
        }}
      />

      {/* Compact editorial masthead */}
      <div
        style={{
          paddingTop: 54,
          paddingBottom: 22,
          borderBottom: `2px solid ${ink}`,
          display: "flex",
          flexDirection: "column",
          gap: 8,
        }}
      >
        <span
          style={{
            fontSize: 20,
            fontWeight: 700,
            color: accentRed,
            letterSpacing: "0.08em",
          }}
        >
          {kicker}
        </span>
        {headline ? (
          <div style={{ fontSize: 44, fontWeight: 800, color: ink, lineHeight: 1.2 }}>
            {headline}
          </div>
        ) : null}
      </div>

      {/* Horizontal ruled rows — Big Number + sharp proportional bar */}
      <div
        style={{
          flex: 1,
          display: "flex",
          flexDirection: "column",
          justifyContent: "center",
          gap: 0,
        }}
      >
        {rows.map((row, idx) => {
          const opacity = computeFocusOpacity(
            frame,
            row.enterFrame,
            row.blurFrame,
            restoreStart,
            0.34,
            16
          );
          const actW = computeActiveWeight(frame, row.enterFrame, row.blurFrame, 14);
          const enterY = interpolate(frame, [row.enterFrame, row.enterFrame + 18], [18, 0], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
            easing: EDITORIAL_EASE,
          });
          const barProg = interpolate(frame, [row.enterFrame + 4, row.enterFrame + 32], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
            easing: EDITORIAL_EASE,
          });

          const decimals = typeof row.decimals === "number" && row.decimals > 0 ? row.decimals : 0;
          const rawVal = row.value * barProg;
          const shownText =
            decimals > 0
              ? Number(rawVal.toFixed(decimals)).toLocaleString("en-US", {
                  minimumFractionDigits: decimals,
                  maximumFractionDigits: decimals,
                })
              : Math.round(rawVal).toLocaleString("en-US");

          const barColor = actW > 0.25 ? row.color : isDark ? "#7E8591" : "#8A8478";

          return (
            <div
              key={row.idx || idx}
              style={{
                opacity,
                transform: `translateY(${enterY}px)`,
                padding: "30px 0 28px 0",
                borderBottom: `1px solid ${rule}`,
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "baseline",
                  justifyContent: "space-between",
                  marginBottom: 16,
                }}
              >
                <span
                  style={{
                    fontSize: 34,
                    fontWeight: 700,
                    color: ink,
                    letterSpacing: "0.01em",
                  }}
                >
                  {row.label}
                </span>
                <div style={{ display: "flex", alignItems: "baseline", gap: 10 }}>
                  <span
                    style={{
                      fontSize: 74,
                      fontWeight: 800,
                      lineHeight: 1.0,
                      color: row.color,
                      fontVariantNumeric: "tabular-nums",
                    }}
                  >
                    {shownText}
                  </span>
                  <span style={{ fontSize: 26, fontWeight: 600, color: inkMuted }}>
                    {row.unit}
                  </span>
                </div>
              </div>

              {/* Sharp Tufte horizontal bar (zero rounded pills, zero glow) */}
              <div
                style={{
                  width: "100%",
                  height: 12,
                  backgroundColor: track,
                }}
              >
                <div
                  style={{
                    width: `${Math.max(0.012, row.ratio * barProg) * 100}%`,
                    height: "100%",
                    backgroundColor: barColor,
                  }}
                />
              </div>
            </div>
          );
        })}
      </div>

      {/* Footer source line seated safely above bottom subtitle bar */}
      {sourceNote ? (
        <div
          style={{
            position: "absolute",
            left: 120,
            right: 120,
            bottom: 196,
            fontSize: 20,
            color: inkMuted,
          }}
        >
          {sourceNote}
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
