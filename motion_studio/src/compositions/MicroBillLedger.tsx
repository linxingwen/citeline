import React from "react";
import { AbsoluteFill, interpolate, useCurrentFrame, useVideoConfig } from "remotion";
import {
  computeActiveWeight,
  computeFocusOpacity,
  EDITORIAL_EASE,
  FONT_STACK,
  ThemeId,
} from "../tokens";

export type MicroBillTone = "neutral" | "warn" | "gold" | "blue";

export interface MicroBillItem {
  /** 账目名称（建议 ≤10 字） */
  name: string;
  /** 数值金额（支持负数冲减） */
  amount: number;
  /** 单位（如 "元/月"、"万元"、"%") */
  unit?: string;
  /** 口径备注或短说明 */
  note?: string;
  /** 是否为痛点/核心高亮项 */
  highlight?: boolean;
  /** 语义色调 */
  tone?: MicroBillTone;
  /** 秒级入场时间（兼容 30/60fps） */
  enterSec?: number;
  /** 秒级退灰失焦时间（可选） */
  blurSec?: number | null;
  /** 声明式口播触发词（由 spec_builder 同步为 enterSec） */
  trigger?: string;
  /** 兼容 Citeline 标准触发词字段 */
  trigger_keyword?: string;
  /** 小数位数（默认自动推断，最多 2 位） */
  decimals?: number;
}

export interface MicroBillLedgerProps {
  themeId?: ThemeId;
  kicker?: string;
  heading?: string;
  subtitle?: string;
  currencySymbol?: string;
  totalLabel?: string;
  totalUnit?: string;
  deltaLabel?: string;
  deltaValue?: number;
  deltaUnit?: string;
  deltaNote?: string;
  sourceNote?: string;
  items?: MicroBillItem[];
  durationInFrames?: number;
  fps?: number;
  width?: number;
  height?: number;
}

const DEFAULT_ITEMS: MicroBillItem[] = [
  {
    name: "基础固定支出",
    amount: 3200,
    unit: "元/月",
    note: "刚性账单基线",
    tone: "blue",
    enterSec: 0.4,
    blurSec: 2.8,
  },
  {
    name: "隐性附加成本",
    amount: 1450,
    unit: "元/月",
    note: "易被忽略的拆项支出",
    highlight: true,
    tone: "warn",
    enterSec: 2.6,
    blurSec: 5.0,
  },
  {
    name: "弹性浮动开销",
    amount: 680,
    unit: "元/月",
    note: "随周期波动项",
    tone: "gold",
    enterSec: 4.8,
    blurSec: null,
  },
];

function inferDecimals(val: number, explicit?: number): number {
  if (typeof explicit === "number" && explicit >= 0) {
    return Math.min(2, Math.floor(explicit));
  }
  if (Number.isInteger(val)) return 0;
  const frac = String(val).split(".")[1] ?? "";
  return Math.min(2, Math.max(1, frac.length));
}

function formatAmount(value: number, decimals: number): string {
  const safe = Object.is(value, -0) ? 0 : value;
  return safe.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function toneColor(tone: MicroBillTone | undefined, highlight: boolean | undefined): string {
  if (tone === "warn" || (highlight && !tone)) return "#F0645A";
  if (tone === "gold") return "#D99B1E";
  if (tone === "blue") return "#2563EB";
  return "#111827";
}

function toneWash(tone: MicroBillTone | undefined, highlight: boolean | undefined): string {
  if (tone === "warn" || (highlight && !tone)) return "rgba(240, 100, 90, 0.11)";
  if (tone === "gold") return "rgba(242, 193, 78, 0.18)";
  if (tone === "blue") return "rgba(125, 211, 252, 0.16)";
  return "rgba(17, 24, 39, 0.03)";
}

/**
 * 跨领域高复用「微观账单 / 多维拆账」通用 Remotion 积木：
 * - 午夜靛紫 #16182C 暗桌 + 48px #1E213B 极细网格
 * - 冷白 #F6F7F9 编辑向票据账单纸面（零霓虹重发光、零多余装饰框）
 * - 底部严格预留 168px 字幕与章节进度安全区，来源小字位于 y=858px
 * - 右上角 100% 留白避让 B 站水印
 * - 全程使用秒级时间 × fps 驱动，兼容 30fps 预演与 60fps 终版
 */
export const MicroBillLedger: React.FC<MicroBillLedgerProps> = ({
  themeId = "brand_purple",
  kicker = "MICRO LEDGER · 微观拆账",
  heading = "单户月度隐性账单拆解",
  subtitle = "",
  currencySymbol = "¥",
  totalLabel = "实时累计总额",
  totalUnit = "元/月",
  deltaLabel = "",
  deltaValue,
  deltaUnit = "",
  deltaNote = "",
  sourceNote = "",
  items = DEFAULT_ITEMS,
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const isWarmCanvas = themeId === "editorial_warm";

  const deskBg = isWarmCanvas ? "#F6F7F9" : "#16182C";
  const deskGrid = isWarmCanvas
    ? "none"
    : "linear-gradient(to right, #1E213B 1px, transparent 1px), linear-gradient(to bottom, #1E213B 1px, transparent 1px)";
  const deskInk = isWarmCanvas ? "#111827" : "#F1F5F9";
  const deskMuted = isWarmCanvas ? "#5C6B7F" : "#A6A8C6";
  const kickerColor = isWarmCanvas ? "#475569" : "#B6A0F0";

  // Cold-white editorial paper sheet (#F6F7F9) resting flat on the Midnight Indigo desk
  const paperBg = "#F6F7F9";
  const paperInk = "#111827";
  const paperMuted = "#5C6B7F";
  const paperRule = "#D8DFE8";
  const paperRuleStrong = "#1E213B";

  const safeFps = Math.max(1, fps);
  const fadeFrames = Math.max(8, Math.round(0.45 * safeFps));
  const countFrames = Math.max(12, Math.round(0.72 * safeFps));
  const restoreStart = Math.max(fadeFrames * 2, durationInFrames - Math.round(1.4 * safeFps));

  // Normalize enter/blur timings strictly in frames derived from seconds × fps
  const resolvedItems = items.map((item, idx) => {
    const enterSec = typeof item.enterSec === "number" ? item.enterSec : 0.35 + idx * 1.4;
    const enterFrame = Math.max(0, Math.round(enterSec * safeFps));
    const blurFrame =
      typeof item.blurSec === "number" ? Math.max(enterFrame + fadeFrames, Math.round(item.blurSec * safeFps)) : null;
    const decimals = inferDecimals(item.amount, item.decimals);
    return { item, idx, enterFrame, blurFrame, decimals };
  });

  // Compute live running total as each item rolls into the ledger
  let runningTotal = 0;
  let totalDecimals = 0;
  for (const r of resolvedItems) {
    const p = interpolate(frame, [r.enterFrame, r.enterFrame + countFrames], [0, 1], {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
      easing: EDITORIAL_EASE,
    });
    runningTotal += r.item.amount * p;
    totalDecimals = Math.max(totalDecimals, r.decimals);
  }
  const hasDelta = typeof deltaLabel === "string" && deltaLabel.trim().length > 0 && typeof deltaValue === "number";
  const lastEnterFrame =
    resolvedItems.length > 0 ? resolvedItems[resolvedItems.length - 1].enterFrame : Math.round(0.5 * safeFps);
  const deltaEnterFrame = lastEnterFrame + Math.round(0.55 * safeFps);
  const deltaProgress = interpolate(frame, [deltaEnterFrame, deltaEnterFrame + fadeFrames], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  // Responsive spacing inside the vertical safe area (y = 0 .. 848px, bottom 168px strictly reserved)
  const dense = resolvedItems.length >= 5;
  const rowPadY = dense ? 14 : 20;
  const rowNameSize = dense ? 25 : 29;
  const rowAmountSize = dense ? 34 : 40;

  return (
    <AbsoluteFill
      style={{
        backgroundColor: deskBg,
        backgroundImage: deskGrid,
        backgroundSize: "48px 48px",
        fontFamily: FONT_STACK,
        color: deskInk,
        boxSizing: "border-box",
        // Top-right 240px reserved for Bilibili watermark; bottom 168px strictly reserved for subtitles + progress bar
        padding: "48px 128px 168px 128px",
        display: "flex",
        flexDirection: "column",
        justifyContent: "flex-start",
      }}
    >
      {/* Editorial masthead (right-padded to keep top-right Bilibili watermark corner 100% clear) */}
      <div
        style={{
          paddingRight: 220,
          marginBottom: 22,
          display: "flex",
          flexDirection: "column",
          gap: 6,
        }}
      >
        <span
          style={{
            fontSize: 19,
            fontWeight: 700,
            letterSpacing: "0.08em",
            color: kickerColor,
          }}
        >
          {kicker}
        </span>
        <div
          style={{
            fontSize: 42,
            fontWeight: 800,
            lineHeight: 1.18,
            color: deskInk,
          }}
        >
          {heading}
        </div>
        {subtitle ? (
          <div style={{ fontSize: 21, fontWeight: 400, color: deskMuted, marginTop: 2 }}>
            {subtitle}
          </div>
        ) : null}
      </div>

      {/* Cold-white #F6F7F9 editorial bill sheet — zero glow, crisp hairline dividers */}
      <div
        style={{
          width: "100%",
          backgroundColor: paperBg,
          color: paperInk,
          border: `1px solid ${paperRule}`,
          borderTop: `4px solid ${paperRuleStrong}`,
          borderRadius: 4,
          padding: dense ? "20px 42px 22px 42px" : "26px 46px 28px 46px",
          boxSizing: "border-box",
          display: "flex",
          flexDirection: "column",
        }}
      >
        {/* Column headers */}
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            paddingBottom: 12,
            borderBottom: `1.5px solid ${paperRuleStrong}`,
            fontSize: 17,
            fontWeight: 700,
            letterSpacing: "0.04em",
            color: paperMuted,
          }}
        >
          <span>账目明细 / 口径备注</span>
          <span>金额（{currencySymbol || "数值"}）</span>
        </div>

        {/* Itemized ledger rows */}
        <div>
          {resolvedItems.map(({ item, idx, enterFrame, blurFrame, decimals }) => {
            const opacity = computeFocusOpacity(frame, enterFrame, blurFrame, restoreStart, 0.48, fadeFrames);
            const actWeight = computeActiveWeight(frame, enterFrame, blurFrame, fadeFrames);
            const slideY = interpolate(frame, [enterFrame, enterFrame + fadeFrames], [14, 0], {
              extrapolateLeft: "clamp",
              extrapolateRight: "clamp",
              easing: EDITORIAL_EASE,
            });
            const countProg = interpolate(frame, [enterFrame, enterFrame + countFrames], [0, 1], {
              extrapolateLeft: "clamp",
              extrapolateRight: "clamp",
              easing: EDITORIAL_EASE,
            });

            const shownVal = formatAmount(item.amount * countProg, decimals);
            const isHi = Boolean(item.highlight);
            const accent = toneColor(item.tone, isHi);
            const wash = toneWash(item.tone, isHi);
            const rowBg = isHi && actWeight > 0.1 ? wash : "transparent";

            return (
              <div
                key={`${item.name}-${idx}`}
                style={{
                  opacity,
                  transform: `translateY(${slideY}px)`,
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  padding: `${rowPadY}px 14px`,
                  margin: "0 -14px",
                  borderBottom: `1px solid ${paperRule}`,
                  borderLeft: isHi ? `4px solid ${accent}` : "4px solid transparent",
                  backgroundColor: rowBg,
                  boxSizing: "border-box",
                }}
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                    <span
                      style={{
                        fontSize: rowNameSize,
                        fontWeight: isHi ? 800 : 600,
                        color: paperInk,
                        lineHeight: 1.2,
                      }}
                    >
                      {item.name}
                    </span>
                    {isHi ? (
                      <span
                        style={{
                          fontSize: 15,
                          fontWeight: 700,
                          color: accent,
                          border: `1px solid ${accent}`,
                          borderRadius: 2,
                          padding: "2px 8px",
                          lineHeight: 1.2,
                        }}
                      >
                        关键痛点
                      </span>
                    ) : null}
                  </div>
                  {item.note ? (
                    <span style={{ fontSize: 18, fontWeight: 400, color: paperMuted }}>
                      {item.note}
                    </span>
                  ) : null}
                </div>

                <div
                  style={{
                    display: "flex",
                    alignItems: "baseline",
                    gap: 8,
                    whiteSpace: "nowrap",
                    fontVariantNumeric: "tabular-nums",
                  }}
                >
                  <span
                    style={{
                      fontSize: rowAmountSize,
                      fontWeight: isHi ? 800 : 700,
                      color: isHi ? accent : paperInk,
                      lineHeight: 1.0,
                    }}
                  >
                    {item.amount < 0 ? "−" : ""}
                    {currencySymbol}
                    {formatAmount(Math.abs(item.amount * countProg), decimals)}
                  </span>
                  {item.unit ? (
                    <span style={{ fontSize: 18, fontWeight: 500, color: paperMuted }}>
                      {item.unit}
                    </span>
                  ) : null}
                  <span style={{ display: "none" }}>{shownVal}</span>
                </div>
              </div>
            );
          })}
        </div>

        {/* Live running total row */}
        <div
          style={{
            display: "flex",
            alignItems: "baseline",
            justifyContent: "space-between",
            paddingTop: 18,
            borderTop: `2px solid ${paperRuleStrong}`,
            marginTop: -1,
          }}
        >
          <span
            style={{
              fontSize: 24,
              fontWeight: 800,
              color: paperInk,
              letterSpacing: "0.02em",
            }}
          >
            {totalLabel}
          </span>
          <div
            style={{
              display: "flex",
              alignItems: "baseline",
              gap: 10,
              fontVariantNumeric: "tabular-nums",
            }}
          >
            <span
              style={{
                fontSize: dense ? 48 : 56,
                fontWeight: 800,
                color: "#16182C",
                lineHeight: 1.0,
              }}
            >
              {runningTotal < 0 ? "−" : ""}
              {currencySymbol}
              {formatAmount(Math.abs(runningTotal), totalDecimals)}
            </span>
            {totalUnit ? (
              <span style={{ fontSize: 21, fontWeight: 600, color: paperMuted }}>
                {totalUnit}
              </span>
            ) : null}
          </div>
        </div>

        {/* Optional gap / pain-point delta callout */}
        {hasDelta ? (
          <div
            style={{
              opacity: deltaProgress,
              transform: `translateY(${(1 - deltaProgress) * 10}px)`,
              marginTop: 14,
              padding: "12px 16px",
              backgroundColor: "rgba(240, 100, 90, 0.10)",
              borderLeft: "4px solid #F0645A",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 16,
            }}
          >
            <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
              <span style={{ fontSize: 20, fontWeight: 700, color: "#991B1B" }}>
                {deltaLabel}
              </span>
              {deltaNote ? (
                <span style={{ fontSize: 16, color: "#7F1D1D" }}>{deltaNote}</span>
              ) : null}
            </div>
            <div
              style={{
                fontSize: 32,
                fontWeight: 800,
                color: "#B91C1C",
                fontVariantNumeric: "tabular-nums",
                whiteSpace: "nowrap",
              }}
            >
              {deltaValue! > 0 ? "+" : deltaValue! < 0 ? "−" : ""}
              {currencySymbol}
              {formatAmount(Math.abs(deltaValue!), inferDecimals(deltaValue!))}
              {deltaUnit ? (
                <span style={{ fontSize: 18, fontWeight: 600, marginLeft: 6, color: "#7F1D1D" }}>
                  {deltaUnit}
                </span>
              ) : null}
            </div>
          </div>
        ) : null}
      </div>

      {/* Dedicated source note strip seated strictly above the 168px subtitle zone (y = 858px) */}
      {sourceNote ? (
        <div
          style={{
            position: "absolute",
            left: 128,
            right: 128,
            top: 858,
            height: 26,
            fontSize: 18,
            color: deskMuted,
            lineHeight: "26px",
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          {sourceNote}
        </div>
      ) : null}
    </AbsoluteFill>
  );
};
