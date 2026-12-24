import React from "react";
import { AbsoluteFill, Easing, interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";
import { FONT_STACK } from "../tokens";

/**
 * Persistent lower-left speaker capsule badge for 《引线观察》 full-bleed motion scenes.
 * Stays rock-solid across shot transitions so identity never flickers or disappears.
 */
export const SpeakerBadge: React.FC<{ label?: string; accentHex?: string }> = ({
  label = "大维 · 主讲",
  accentHex = "#B08CFF",
}) => (
  <div
    style={{
      position: "absolute",
      left: 88,
      bottom: 36,
      display: "flex",
      alignItems: "center",
      gap: 10,
      padding: "7px 18px",
      borderRadius: 999,
      backgroundColor: "rgba(34, 30, 48, 0.86)",
      border: `1px solid ${accentHex}5C`,
      boxShadow: "0 6px 18px rgba(8, 6, 14, 0.45)",
      fontFamily: FONT_STACK,
      fontSize: 19,
      fontWeight: 600,
      color: "#F0ECF8",
      zIndex: 40,
    }}
  >
    <span
      style={{
        width: 8,
        height: 8,
        borderRadius: "50%",
        backgroundColor: accentHex,
        boxShadow: `0 0 8px ${accentHex}CC`,
      }}
    />
    {label}
  </div>
);

/**
 * Standard Exit(8f) -> Gap(2f) -> Enter(14f) shot choreography wrapper (30fps).
 * Prevents cross-dissolve text ghosting and hard cuts while keeping <StageBackground/> persistent.
 */
export const StageShot: React.FC<{
  exitFrames?: number;
  enterGapFrames?: number;
  children: React.ReactNode;
}> = ({ exitFrames = 8, enterGapFrames = 2, children }) => {
  const frame = useCurrentFrame();
  const { durationInFrames, fps } = useVideoConfig();

  const enterSpring = spring({
    frame: Math.max(0, frame - enterGapFrames),
    fps,
    config: { damping: 24, stiffness: 160, mass: 0.85 },
  });
  const enterOpacity = frame < enterGapFrames ? 0 : enterSpring;
  const enterY = (1 - enterSpring) * 14;

  const exitProgress =
    exitFrames > 0
      ? interpolate(
          frame,
          [durationInFrames - exitFrames, durationInFrames],
          [0, 1],
          {
            extrapolateLeft: "clamp",
            extrapolateRight: "clamp",
            easing: Easing.in(Easing.cubic),
          }
        )
      : 0;

  return (
    <AbsoluteFill
      style={{
        opacity: enterOpacity * (1 - exitProgress),
        transform: `translateY(${enterY - 12 * exitProgress}px)`,
      }}
    >
      {children}
    </AbsoluteFill>
  );
};
