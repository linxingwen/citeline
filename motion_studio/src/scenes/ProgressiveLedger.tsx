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
    color: "#7DD3FC",
    enterFrame: 18,
    blurFrame: 92,
  },
  {
    idx: "02",
    label: "2021–25 土地缩水额",
    value: 45533,
    unit: "亿元",
    ratio: 0.523,
    color: "#F0645A",
    enterFrame: 90,
    blurFrame: 162,
  },
  {
    idx: "03",
    label: "2027 首批后移中枢",
    value: 1200,
    unit: "亿元",
    ratio: 0.026,
    color: "#F2C14E",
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
 * Midnight Indigo editorial data ledger (zero top color banner, zero SaaS cards, zero glow).
 */
export const ProgressiveLedger: React.FC<ProgressiveLedgerProps> = ({
  themeId = "brand_purple",
  headline = "",
  kicker = "DATA BRIEF · 关键账本",
  sourceNote = "",
  rows = ROWS,
}) => {
  const frame = useCurrentFrame();
  const { durationInFrames } = useVideoConfig();
  const isWarm = themeId === "editorial_warm";
  const bg = isWarm ? "#F6F7F9" : "#16182C";
  const bgGrid = isWarm
    ? "none"
    : "linear-gradient(to right, #1E213B 1px, transparent 1px), linear-gradient(to bottom, #1E213B 1px, transparent 1px)";
  const ink = isWarm ? "#111827" : "#F1F5F9";
  const inkMuted = isWarm ? "#5C6B7F" : "#A6A8C6";
  const kickerColor = isWarm ? "#475569" : "#B6A0F0";
  const rule = isWarm ? "#D8DFE8" : "rgba(182, 174, 232, 0.18)";
  const track = isWarm ? "#E5E9F0" : "rgba(182, 174, 232, 0.12)";

  const restoreStart = Math.max(60, durationInFrames - 60);

  return (
    <AbsoluteFill
      style={{
        backgroundColor: bg,
        backgroundImage: bgGrid,
        backgroundSize: "48px 48px",
        color: ink,
        fontFamily: FONT_STACK,
        padding: "0 152px 200px 152px",
        boxSizing: "border-box",
      }}
    >
      {/* Clean masthead — zero top colored bar */}
      <div
        style={{
          paddingTop: 56,
          paddingBottom: 20,
          borderBottom: `2px solid ${rule}`,
          display: "flex",
          flexDirection: "column",
          gap: 10,
        }}
      >
        <span
          style={{
            fontSize: 20,
            fontWeight: 700,
            color: kickerColor,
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

          const barColor = actW > 0.25 ? row.color : isWarm ? "#94A3B8" : "#5F6388";

          return (
            <div
              key={row.idx || idx}
              style={{
                opacity,
                transform: `translateY(${enterY}px)`,
                padding: "28px 0 26px 0",
                borderBottom: `1px solid ${rule}`,
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "baseline",
                  justifyContent: "space-between",
                  marginBottom: 14,
                }}
              >
                <span
                  style={{
                    fontSize: 33,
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
                      fontSize: 68,
                      fontWeight: 800,
                      lineHeight: 1.0,
                      color: row.color,
                      fontVariantNumeric: "tabular-nums",
                    }}
                  >
                    {shownText}
                  </span>
                  <span style={{ fontSize: 25, fontWeight: 600, color: inkMuted }}>
                    {row.unit}
                  </span>
                </div>
              </div>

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

      {/* Footer source line seated strictly above subtitle safe zone (y=858px) */}
      {sourceNote ? (
        <div
          style={{
            position: "absolute",
            left: 152,
            right: 152,
            top: 858,
            height: 26,
            fontSize: 18,
            color: inkMuted,
          }}
        >
          {sourceNote}
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
