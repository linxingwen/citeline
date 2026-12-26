import { Easing } from "remotion";

/**
 * Shared Brand Design System for 《引线观察》.
 * Rule: Consistent skeleton (fonts, grid, border radius, easing, red-line accent)
 *       with pluggable theme palettes (calm dark slate default to prevent eye fatigue).
 */
export interface ThemeTokens {
  id: string;
  label: string;
  bg: string;
  gridLine: string;
  surface: string;
  surfaceMuted: string;
  border: string;
  ink: string;
  inkSecondary: string;
  inkMuted: string;
  accent: string;
  accentSoft: string;
  highlight: string;
  secondaryAccent: string;
  paperSurface: string;
  paperInk: string;
  paperSecondary: string;
  paperMuted: string;
  paperBorder: string;
  shadow: string;
}

export type ThemeId = string;

export const THEMES: Record<string, ThemeTokens> = {
  // Brand continuity: calm muted purple-gray studio family (matching existing 《引线观察》)
  brand_purple: {
    id: "brand_purple",
    label: "沉稳紫灰演播室（延续原画风）",
    bg: "#2D2938",
    gridLine: "rgba(210, 200, 232, 0.055)",
    surface: "#383346",
    surfaceMuted: "#312C3E",
    border: "rgba(215, 206, 235, 0.16)",
    ink: "#F1EEF6",
    inkSecondary: "#CEC8DA",
    inkMuted: "#9A93AB",
    accent: "#B08AE8",
    accentSoft: "rgba(176, 138, 232, 0.20)",
    highlight: "rgba(238, 194, 72, 0.50)",
    secondaryAccent: "#7BB3D4",
    paperSurface: "#E9E4DC",
    paperInk: "#1D2129",
    paperSecondary: "#404754",
    paperMuted: "#6A7280",
    paperBorder: "#CFC8BA",
    shadow: "0 22px 54px rgba(14, 11, 22, 0.48), 0 4px 14px rgba(14, 11, 22, 0.30)",
  },
  // Calm dark slate-charcoal default: easy on the eyes for 15-min Bilibili deep dives
  editorial_slate: {
    id: "editorial_slate",
    label: "沉稳石板灰（护眼默认）",
    bg: "#21242D",
    gridLine: "rgba(255, 255, 255, 0.042)",
    surface: "#2B303C",
    surfaceMuted: "#242833",
    border: "rgba(255, 255, 255, 0.13)",
    ink: "#EDEFF4",
    inkSecondary: "#C5CBD8",
    inkMuted: "#8F98AA",
    accent: "#D45B54",
    accentSoft: "rgba(212, 91, 84, 0.18)",
    highlight: "rgba(238, 194, 72, 0.52)",
    secondaryAccent: "#6DA8D6",
    // Toned-down warm paper sheet so white official docs don't glare against dark desk
    paperSurface: "#E8E3D9",
    paperInk: "#1D2129",
    paperSecondary: "#404754",
    paperMuted: "#6A7280",
    paperBorder: "#CEC7B8",
    shadow: "0 22px 54px rgba(0, 0, 0, 0.42), 0 4px 14px rgba(0, 0, 0, 0.28)",
  },
  // Warm light paper variant (retained for daytime / special topics)
  editorial_warm: {
    id: "editorial_warm",
    label: "暖纸编辑部（浅色备选）",
    bg: "#F5F1E8",
    gridLine: "rgba(120, 110, 95, 0.08)",
    surface: "#FCFBF8",
    surfaceMuted: "#EFEAE0",
    border: "#D8D1C4",
    ink: "#1D2129",
    inkSecondary: "#4A5260",
    inkMuted: "#7C8492",
    accent: "#B42D2D",
    accentSoft: "rgba(180, 45, 45, 0.11)",
    highlight: "rgba(245, 200, 75, 0.56)",
    secondaryAccent: "#2A5C8A",
    paperSurface: "#FCFBF8",
    paperInk: "#1D2129",
    paperSecondary: "#4A5260",
    paperMuted: "#7C8492",
    paperBorder: "#D8D1C4",
    shadow: "0 18px 42px rgba(32, 28, 22, 0.10), 0 4px 12px rgba(32, 28, 22, 0.06)",
  },
};

export const DEFAULT_THEME_ID = "brand_purple";

export const FONT_STACK =
  '"Microsoft YaHei", "PingFang SC", "Noto Sans SC", "Hiragino Sans GB", sans-serif';

/** Single unified easing curve for the entire show (zero jitter, calm editorial feel) */
export const EDITORIAL_EASE = Easing.bezier(0.22, 1, 0.36, 1);

/** Smooth focus envelope: smoothly enters, holds at 1.0, smoothly dims to resting opacity, optionally restores to 1.0 at end. */
export function computeFocusOpacity(
  frame: number,
  enterFrame: number,
  blurFrame: number | null,
  restoreStart: number | null,
  restingOpacity = 0.40,
  fadeFrames = 18
): number {
  if (frame < enterFrame) return 0;
  if (frame <= enterFrame + fadeFrames) {
    const p = (frame - enterFrame) / fadeFrames;
    return EDITORIAL_EASE(Math.max(0, Math.min(1, p)));
  }
  let op = 1;
  if (blurFrame !== null && frame > blurFrame) {
    const p = Math.min(1, (frame - blurFrame) / fadeFrames);
    op = 1 + (restingOpacity - 1) * EDITORIAL_EASE(p);
  }
  if (restoreStart !== null && frame > restoreStart) {
    const p = Math.min(1, (frame - restoreStart) / fadeFrames);
    const e = EDITORIAL_EASE(p);
    op = op + (1 - op) * e;
  }
  return op;
}

/** Smooth 0..1 active highlight intensity (used for border/shadow/tint transitions, never hard-switches). */
export function computeActiveWeight(
  frame: number,
  enterFrame: number,
  blurFrame: number | null,
  fadeFrames = 16
): number {
  if (frame < enterFrame) return 0;
  if (frame <= enterFrame + fadeFrames) {
    return EDITORIAL_EASE(Math.max(0, Math.min(1, (frame - enterFrame) / fadeFrames)));
  }
  if (blurFrame !== null && frame > blurFrame) {
    const p = Math.min(1, (frame - blurFrame) / fadeFrames);
    return 1 - EDITORIAL_EASE(p);
  }
  return 1;
}

export function mixHex(hexA: string, hexB: string, t: number): string {
  const clamped = Math.max(0, Math.min(1, t));
  const parse = (h: string) => {
    const v = h.replace("#", "");
    return [parseInt(v.slice(0, 2), 16), parseInt(v.slice(2, 4), 16), parseInt(v.slice(4, 6), 16)];
  };
  const [r1, g1, b1] = parse(hexA);
  const [r2, g2, b2] = parse(hexB);
  const r = Math.round(r1 + (r2 - r1) * clamped);
  const g = Math.round(g1 + (g2 - g1) * clamped);
  const b = Math.round(b1 + (b2 - b1) * clamped);
  return `rgb(${r}, ${g}, ${b})`;
}

/** Soft border mixing helper that handles both hex and rgba base borders cleanly. */
export function borderColorForState(isDark: boolean, accentHex: string, weight: number, baseRgb: [number, number, number] = [74, 82, 98]): string {
  if (!isDark) {
    return mixHex("#D8D1C4", accentHex, weight);
  }
  const v = accentHex.replace("#", "");
  const r = parseInt(v.slice(0, 2), 16);
  const g = parseInt(v.slice(2, 4), 16);
  const b = parseInt(v.slice(4, 6), 16);
  const br = Math.round(baseRgb[0] + (r - baseRgb[0]) * weight);
  const bg = Math.round(baseRgb[1] + (g - baseRgb[1]) * weight);
  const bb = Math.round(baseRgb[2] + (b - baseRgb[2]) * weight);
  return `rgb(${br}, ${bg}, ${bb})`;
}
