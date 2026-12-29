import React from "react";
import { interpolate, useCurrentFrame, useVideoConfig } from "remotion";
import { EditorialStage } from "../components/EditorialStage";
import { DEFAULT_THEME_ID, EDITORIAL_EASE, THEMES, ThemeId } from "../tokens";

export interface DocScrollHighlightProps {
  themeId?: ThemeId;
  sourceNote?: string;
  durationInFrames?: number;
  fps?: number;
  headerOrg?: string;
  docUrl?: string;
  docTitle?: string;
  docDate?: string;
  paragraphs?: Array<{ heading?: string; body: string }>;
  targetHeading?: string;
  targetPrefix?: string;
  highlightText?: string;
  targetSuffix?: string;
  afterParagraphs?: Array<{ heading?: string; body: string }>;
  highlightStartFrame?: number;
  scrollEndY?: number;
}

export const DocScrollHighlight: React.FC<DocScrollHighlightProps> = ({
  themeId = DEFAULT_THEME_ID,
  sourceNote = "来源：财政部税政司官方网站 · 2026-12-14",
  headerOrg = "中华人民共和国财政部 · 税政司政策解读",
  docUrl = "https://szs.mof.gov.cn/zhengcejiedu/202612/t20261214_4006482.htm",
  docTitle = "财政部 海关总署 税务总局有关司负责人\n就调整消费税征收环节等有关事项答记者问",
  docDate = "发布日期：2026-12-14",
  paragraphs,
  targetHeading = "三、小汽车等5个品目后移征收环节后，消费税收入下划地方有什么考虑？",
  targetPrefix = "目前，小汽车等5个品目消费税税源集中在生产地，后移征收环节，税源将向消费地转移，地区间税源分布会发生较大变化。",
  highlightText = "改革初期，暂不调整消费税收入归属，仍为中央收入；",
  targetSuffix = "待稳定运行一段时间、各地区形成稳定的消费税收入数据后，结合央地财力、地区间税源分布等实际情况，再研究将5个品目消费税收入下划地方的具体安排，适当增加地方自主财力。",
  afterParagraphs = [],
  highlightStartFrame,
  scrollEndY = -640,
}) => {
  const frame = useCurrentFrame();
  const { durationInFrames } = useVideoConfig();
  const theme = THEMES[themeId] ?? THEMES[DEFAULT_THEME_ID];

  const effDuration = Math.max(1, durationInFrames - 1);
  const hlStart =
    typeof highlightStartFrame === "number" && Number.isFinite(highlightStartFrame)
      ? Math.max(12, Math.min(effDuration - 16, highlightStartFrame))
      : Math.min(162, effDuration * 0.48);
  const hlEnd = Math.min(effDuration, hlStart + 18);
  // Lock scroll + subtle push-in to the SAME window so document settles cleanly BEFORE highlight sweep (zero secondary twitch)
  const scrollStart = Math.max(12, Math.min(45, hlStart - 64));
  const scrollEnd = Math.max(scrollStart + 36, hlStart - 14);

  // Smooth document scroll from header down to centered target clause
  const scrollY = interpolate(frame, [scrollStart, scrollEnd], [0, scrollEndY], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  // Gentle synchronized focus zoom sharing exact same curve & endpoint as scrollY
  const zoom = interpolate(frame, [scrollStart, scrollEnd], [1, 1.035], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  // Softly dim surrounding non-target paragraphs as document settles
  const dimOpacity = interpolate(frame, [Math.max(10, scrollEnd - 22), scrollEnd], [0, 0.50], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  // Left-to-right highlighter sweep directly bound to the real DOM text span
  const hlScaleX = interpolate(frame, [hlStart, hlEnd], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  // Subtle paper lift-in
  const enterOpacity = interpolate(frame, [0, 22], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });
  const enterY = interpolate(frame, [0, 28], [26, 0], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });

  const nonFocusStyle: React.CSSProperties = {
    opacity: 1 - dimOpacity,
  };

  return (
    <EditorialStage
      theme={theme}
      progress={frame / (durationInFrames - 1)}
      sourceNote={sourceNote}
    >
      {/* Safe viewport frame so document NEVER collides with bottom source bar */}
      <div
        style={{
          position: "absolute",
          top: 38,
          bottom: 66,
          left: 0,
          right: 0,
          display: "flex",
          justifyContent: "center",
          overflow: "hidden",
          opacity: enterOpacity,
          transform: `translateY(${enterY}px)`,
        }}
      >
        <div
          style={{
            width: 1360,
            transformOrigin: "50% 42%",
            transform: `translateY(${scrollY}px) scale(${zoom})`,
            willChange: "transform",
          }}
        >
          {/* Paper sheet */}
          <div
            style={{
              backgroundColor: theme.paperSurface,
              borderRadius: 10,
              boxShadow: theme.shadow,
              border: `1px solid ${theme.paperBorder}`,
              padding: "58px 88px 90px",
              boxSizing: "border-box",
              color: theme.paperInk,
            }}
          >
            {/* Subtle single-color top hairline (no loud multi-color banner) */}
            <div
              style={{
                height: 3,
                backgroundColor: "#2A2D4A",
                margin: "-58px -88px 42px",
                borderTopLeftRadius: 10,
                borderTopRightRadius: 10,
              }}
            />

            <div style={nonFocusStyle}>
              <div style={{ fontSize: 21, fontWeight: 700, color: theme.accent, letterSpacing: "0.04em" }}>
                {headerOrg}
              </div>
              <div style={{ fontSize: 18, color: theme.paperMuted, marginTop: 8 }}>
                {docUrl}
              </div>
              <div style={{ height: 1, backgroundColor: theme.paperBorder, margin: "22px 0 28px" }} />

              <h1
                style={{
                  fontSize: 42,
                  lineHeight: 1.35,
                  fontWeight: 700,
                  margin: "0 0 14px",
                  color: theme.paperInk,
                  whiteSpace: "pre-line",
                }}
              >
                {docTitle}
              </h1>
              <div style={{ fontSize: 20, color: theme.paperMuted, marginBottom: 38 }}>
                {docDate}
              </div>

              {(paragraphs && paragraphs.length > 0
                ? paragraphs
                : [
                    {
                      heading: "一、本次消费税征收环节后移改革的主要背景是什么？",
                      body: "为落实党中央、国务院关于推进消费税征收环节后移并稳步下划地方的改革部署，结合部分应税消费品生产经营和税收征管实际情况，经国务院批准，现行部分在生产（进口）环节征收的品目调整为批发或零售环节征收，进一步理顺税收征管机制。",
                    },
                    {
                      heading: "二、此次首批调整涉及哪些应税消费品？",
                      body: "综合考虑行业集中度、流通链条规范程度和征管风险，首批选取小汽车等5个品目开展征收环节后移改革试点。相关部门将同步升级税务信息系统，确保政策平稳落地。",
                    },
                  ]
              ).map((p, i) => (
                <React.Fragment key={i}>
                  {p.heading ? (
                    <p style={{ fontSize: 28, fontWeight: 700, margin: "0 0 12px" }}>{p.heading}</p>
                  ) : null}
                  <p style={{ fontSize: 26, lineHeight: 1.75, color: theme.paperSecondary, margin: "0 0 34px" }}>
                    {p.body}
                  </p>
                </React.Fragment>
              ))}

              <div style={{ height: 1, backgroundColor: theme.paperBorder, margin: "28px 0 38px" }} />
            </div>

            {/* Target clause stays crisp and centered while surroundings dim */}
            <div style={{ padding: "12px 0" }}>
              <p style={{ fontSize: 30, fontWeight: 700, margin: "0 0 18px", color: theme.paperInk }}>
                {targetHeading}
              </p>
              <p style={{ fontSize: 29, lineHeight: 1.85, color: theme.paperInk, margin: 0 }}>
                {targetPrefix}{" "}
                <span
                  style={{
                    position: "relative",
                    display: "inline",
                    fontWeight: 700,
                    padding: "2px 6px",
                    borderRadius: 4,
                  }}
                >
                  {/* Animated marker highlight tightly bound to the exact text span */}
                  <span
                    style={{
                      position: "absolute",
                      inset: 0,
                      backgroundColor: theme.highlight,
                      borderBottom: `4px solid ${theme.accent}`,
                      borderRadius: 4,
                      transformOrigin: "left center",
                      transform: `scaleX(${hlScaleX})`,
                      zIndex: 0,
                    }}
                  />
                  <span style={{ position: "relative", zIndex: 1 }}>
                    {highlightText}
                  </span>
                </span>{" "}
                {targetSuffix}
              </p>
            </div>

            {afterParagraphs && afterParagraphs.length > 0 ? (
              <div style={{ ...nonFocusStyle, marginTop: 48 }}>
                {afterParagraphs.map((p, i) => (
                  <React.Fragment key={i}>
                    {p.heading ? (
                      <p style={{ fontSize: 28, fontWeight: 700, margin: "0 0 12px" }}>{p.heading}</p>
                    ) : null}
                    <p style={{ fontSize: 26, lineHeight: 1.75, color: theme.paperSecondary, margin: "0 0 24px" }}>
                      {p.body}
                    </p>
                  </React.Fragment>
                ))}
              </div>
            ) : null}
          </div>
        </div>
      </div>
    </EditorialStage>
  );
};
