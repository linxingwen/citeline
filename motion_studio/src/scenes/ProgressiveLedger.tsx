import React from "react";
import { interpolate, useCurrentFrame, useVideoConfig } from "remotion";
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
    color: "#6DA8D6",
    enterFrame: 18,
    blurFrame: 92,
  },
  {
    idx: "02",
    label: "2021–25 土地缩水额",
    value: 45533,
    unit: "亿元",
    ratio: 0.523,
    color: "#D9665E",
    enterFrame: 90,
    blurFrame: 162,
  },
  {
    idx: "03",
    label: "2027 首批后移中枢",
    value: 1200,
    unit: "亿元",
    ratio: 0.026,
    color: "#52B79A",
    enterFrame: 160,
    blurFrame: null,
  },
];

export interface ProgressiveLedgerProps {
  themeId?: ThemeId;
  sourceNote?: string;
  rows?: LedgerRow[];
  durationInFrames?: number;
  fps?: number;
}

export const ProgressiveLedger: React.FC<ProgressiveLedgerProps> = ({
  themeId = DEFAULT_THEME_ID,
  sourceNote = "数据来源：财政部 2021–2025 年财政收支情况 · 华泰证券测算",
  rows = ROWS,
}) => {
  const frame = useCurrentFrame();
  const { durationInFrames } = useVideoConfig();
  const theme = THEMES[themeId] ?? THEMES[DEFAULT_THEME_ID];
  const isDark = theme.id === "editorial_slate";
  const restoreStart = Math.max(60, durationInFrames - 68);

  return (
    <EditorialStage
      theme={theme}
      progress={frame / Math.max(1, durationInFrames - 1)}
      sourceNote={sourceNote}
    >
      {/* Pure de-duplicated layout: zero redundant prose headlines or subtitles */}
      <div
        style={{
          position: "absolute",
          inset: "152px 150px 130px",
          display: "flex",
          flexDirection: "column",
          justifyContent: "center",
          gap: 34,
        }}
      >
        {rows.map((row) => {
          const opacity = computeFocusOpacity(frame, row.enterFrame, row.blurFrame, restoreStart, 0.36, 18);
          const actW = computeActiveWeight(frame, row.enterFrame, row.blurFrame, 16);
          const endHighlight = interpolate(frame, [restoreStart, restoreStart + 18], [0, 1], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
            easing: EDITORIAL_EASE,
          });
          const borderMix = Math.max(actW, endHighlight * 0.7);

          const enterY = interpolate(frame, [row.enterFrame, row.enterFrame + 22], [28, 0], {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
            easing: EDITORIAL_EASE,
          });

          const barProg = interpolate(frame, [row.enterFrame + 8, row.enterFrame + 42], [0, 1], {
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

          return (
            <div
              key={row.idx}
              style={{
                opacity,
                transform: `translateY(${enterY}px) scale(${0.992 + 0.008 * actW})`,
                backgroundColor: theme.surface,
                borderRadius: 12,
                padding: "38px 46px 40px",
                border: `2px solid ${borderColorForState(isDark, row.color, borderMix)}`,
                boxShadow:
                  actW > 0.05
                    ? `0 20px 44px rgba(0, 0, 0, ${0.32 * actW})`
                    : "0 6px 16px rgba(0, 0, 0, 0.16)",
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "baseline",
                  justifyContent: "space-between",
                  marginBottom: 24,
                }}
              >
                <div style={{ display: "flex", alignItems: "baseline", gap: 20 }}>
                  <span style={{ fontSize: 26, fontWeight: 700, color: row.color }}>{row.idx}</span>
                  <span style={{ fontSize: 38, fontWeight: 700, color: theme.ink, letterSpacing: "0.01em" }}>
                    {row.label}
                  </span>
                </div>
                <div style={{ display: "flex", alignItems: "baseline", gap: 10 }}>
                  <span
                    style={{
                      fontSize: 52,
                      fontWeight: 700,
                      color: row.color,
                      fontVariantNumeric: "tabular-nums",
                    }}
                  >
                    {shownText}
                  </span>
                  <span style={{ fontSize: 24, fontWeight: 600, color: theme.inkMuted }}>{row.unit}</span>
                </div>
              </div>

              {/* Clean proportional SVG bar */}
              <div
                style={{
                  width: "100%",
                  height: 22,
                  borderRadius: 11,
                  backgroundColor: theme.surfaceMuted,
                  overflow: "hidden",
                }}
              >
                <div
                  style={{
                    width: `${Math.max(0.014, row.ratio * barProg) * 100}%`,
                    height: "100%",
                    backgroundColor: row.color,
                    borderRadius: 11,
                  }}
                />
              </div>
            </div>
          );
        })}
      </div>
    </EditorialStage>
  );
};
