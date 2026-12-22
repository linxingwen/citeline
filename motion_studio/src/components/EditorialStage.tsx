import React from "react";
import { AbsoluteFill } from "remotion";
import { FONT_STACK, ThemeTokens } from "../tokens";

export const EditorialStage: React.FC<{
  theme: ThemeTokens;
  progress: number;
  sourceNote?: string;
  children: React.ReactNode;
}> = ({ theme, progress, sourceNote, children }) => {
  return (
    <AbsoluteFill
      style={{
        backgroundColor: theme.bg,
        fontFamily: FONT_STACK,
        color: theme.ink,
        overflow: "hidden",
      }}
    >
      {/* Subtle architectural grid */}
      <AbsoluteFill
        style={{
          backgroundImage: `linear-gradient(to right, ${theme.gridLine} 1px, transparent 1px), linear-gradient(to bottom, ${theme.gridLine} 1px, transparent 1px)`,
          backgroundSize: "72px 72px",
        }}
      />

      {children}

      {/* Fixed safe bottom footer bar (never overlaps document text) */}
      {sourceNote ? (
        <div
          style={{
            position: "absolute",
            left: 56,
            bottom: 24,
            fontSize: 19,
            color: theme.inkMuted,
            letterSpacing: "0.02em",
            fontWeight: 500,
          }}
        >
          {sourceNote}
        </div>
      ) : null}

      {/* Minimal hairline progress bar */}
      <div
        style={{
          position: "absolute",
          left: 0,
          bottom: 0,
          width: `${Math.max(0, Math.min(1, progress)) * 100}%`,
          height: 5,
          backgroundColor: theme.accent,
          opacity: 0.85,
        }}
      />
    </AbsoluteFill>
  );
};
