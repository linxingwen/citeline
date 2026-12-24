import React from "react";
import { AbsoluteFill } from "remotion";

/**
 * Unified persistent studio stage background for 《引线观察》:
 * - Dual-layer radial spotlight (eliminates flat slab look)
 * - Soft radial-masked 48px grid (consistent across every scene)
 * - 2.8% SVG fractal noise dithering (eliminates 8-bit radial banding)
 */
export const StageBackground: React.FC = () => {
  return (
    <AbsoluteFill
      style={{
        backgroundColor: "#15141F",
        backgroundImage: `
          radial-gradient(65% 58% at 50% 48%, rgba(92, 76, 134, 0.28) 0%, rgba(36, 33, 52, 0.14) 50%, rgba(16, 15, 24, 0) 100%),
          radial-gradient(120% 100% at 50% 50%, #262235 0%, #171522 72%, #0F0E17 100%)
        `,
        overflow: "hidden",
      }}
    >
      {/* Subtle 48px grid fading smoothly toward the margins */}
      <AbsoluteFill
        style={{
          backgroundImage:
            "linear-gradient(to right, rgba(196, 188, 232, 0.068) 1px, transparent 1px), linear-gradient(to bottom, rgba(196, 188, 232, 0.068) 1px, transparent 1px)",
          backgroundSize: "48px 48px",
          WebkitMaskImage:
            "radial-gradient(ellipse 68% 62% at 50% 50%, rgba(0,0,0,0.9) 0%, rgba(0,0,0,0.28) 58%, transparent 92%)",
          maskImage:
            "radial-gradient(ellipse 68% 62% at 50% 50%, rgba(0,0,0,0.9) 0%, rgba(0,0,0,0.28) 58%, transparent 92%)",
          pointerEvents: "none",
        }}
      />

      {/* Fractal dithering noise to remove 8-bit gradient banding */}
      <svg
        style={{
          position: "absolute",
          inset: 0,
          width: "100%",
          height: "100%",
          opacity: 0.032,
          pointerEvents: "none",
          mixBlendMode: "overlay",
        }}
      >
        <filter id="citelineDitherNoise">
          <feTurbulence
            type="fractalNoise"
            baseFrequency="0.82"
            numOctaves="2"
            stitchTiles="stitch"
          />
        </filter>
        <rect width="100%" height="100%" filter="url(#citelineDitherNoise)" />
      </svg>
    </AbsoluteFill>
  );
};
