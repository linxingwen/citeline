import React from "react";
import { AbsoluteFill, Img, interpolate, spring, staticFile, useCurrentFrame, useVideoConfig } from "remotion";
import {
  borderColorForState,
  computeActiveWeight,
  computeFocusOpacity,
  EDITORIAL_EASE,
  FONT_STACK,
  mixHex,
  THEMES,
} from "../tokens";

export interface ShowcaseProps {
  themeId: "brand_purple" | "editorial_slate";
}

/**
 * 28.5-second (855 frames @ 30fps) full multi-scene visual showcase:
 *   0.0 -  3.5s : Studio dual-avatar intro
 *   3.5 - 10.5s : Smooth expand -> Full-bleed Document Scroll + Highlighter
 *  10.5 - 16.5s : Smooth crossfade -> Progressive De-duplicated Ledger
 *  16.5 - 22.5s : Smooth crossfade -> Policy Timeline Progression
 *  22.5 - 28.5s : Smooth crossfade -> Fiscal Flow Diagram -> Full Reveal Hold
 */
export const ShowcaseFull: React.FC<ShowcaseProps> = ({ themeId }) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();
  const theme = THEMES[themeId] ?? THEMES.editorial_slate;
  const isPurple = theme.id === "brand_purple";
  const baseBorderRgb: [number, number, number] = isPurple ? [88, 80, 108] : [74, 82, 98];

  // Cross-scene opacity envelopes (smooth overlaps, zero black flashes)
  const s1Op = 1 - interpolate(frame, [96, 122], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const s2In = interpolate(frame, [96, 122], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const s2Out = interpolate(frame, [306, 330], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const s2Op = s2In * (1 - s2Out);

  const s3In = interpolate(frame, [306, 330], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const s3Out = interpolate(frame, [486, 510], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const s3Op = s3In * (1 - s3Out);

  const s4In = interpolate(frame, [486, 510], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const s4Out = interpolate(frame, [666, 690], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const s4Op = s4In * (1 - s4Out);

  const s5Op = interpolate(frame, [666, 690], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });

  // Compact speaker badge smoothly fades in during full-bleed evidence scenes
  const pillOp = interpolate(frame, [104, 132], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });

  // Semantic accent colors adapted harmoniously to each theme family
  const cBlue = isPurple ? "#7EB3DB" : "#6DA8D6";
  const cTeal = isPurple ? "#68BBA2" : "#52B79A";
  const cMain = theme.accent; // purple #B08AE8 or crimson #D45B54
  const cAmber = "#E0AE4E";

  // ----- Scene 2 local timeline (frames 105..315) -----
  const docScroll = interpolate(frame, [132, 204], [0, -230], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const docZoom = interpolate(frame, [196, 260], [1, 1.06], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const docDim = interpolate(frame, [198, 232], [0, 0.50], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const hlSweep = interpolate(frame, [212, 266], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });

  // ----- Scene 3 local timeline (frames 315..495) -----
  const ledgerRows = [
    { idx: "01", label: "2021 土地出让峰值", val: 87051, unit: "亿元", ratio: 1.0, col: cBlue, enter: 318, blur: 368 },
    { idx: "02", label: "2021–25 土地缩水额", val: 45533, unit: "亿元", ratio: 0.523, col: cMain, enter: 366, blur: 416 },
    { idx: "03", label: "2027 首批后移中枢", val: 1200, unit: "亿元", ratio: 0.026, col: cTeal, enter: 414, blur: null },
  ];
  const ledgerRestore = 454;

  // ----- Scene 4 local timeline (frames 495..675) -----
  const tlNodes = [
    { yr: "2019", t: "国务院发文", sub: "提出后移方向", x: 280, above: true, enter: 502, blur: 542 },
    { yr: "2021", t: "土地峰值", sub: "87,051 亿元", x: 730, above: false, enter: 540, blur: 580 },
    { yr: "2024", t: "三中全会", sub: "稳步推进", x: 1180, above: true, enter: 578, blur: 618 },
    { yr: "2026.12", t: "首批 5 品目", sub: "暂归中央收入", x: 1630, above: false, enter: 616, blur: null },
  ];
  const tlRestore = 642;
  const tlSpine = interpolate(frame, [502, 540, 578, 616], [280, 730, 1180, 1630], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: EDITORIAL_EASE,
  });
  const tlEnd = interpolate(frame, [tlRestore, tlRestore + 16], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });

  // ----- Scene 5 local timeline (frames 675..855) -----
  const flowBoxes = [
    { id: "old", cx: 340, cy: 460, w: 345, h: 204, tag: "旧环节", title: "生产 / 进口", sub: "税源集中产地", col: cBlue, enter: 682, blur: 726 },
    { id: "new", cx: 960, cy: 460, w: 345, h: 204, tag: "新环节", title: "批发 / 零售", sub: "税源迁至消费地", col: cTeal, enter: 724, blur: 768 },
    { id: "gate", cx: 1580, cy: 460, w: 345, h: 204, tag: "归属闸门", title: "暂归中央", sub: "待数据稳定再下划", col: cMain, enter: 766, blur: 810 },
    { id: "impact", cx: 960, cy: 780, w: 480, h: 118, tag: "对地方短期增量", title: "≈ 0（过渡期）", sub: "", col: cAmber, enter: 808, blur: null },
  ];
  const flowRestore = 824;
  const flowEnd = interpolate(frame, [flowRestore, flowRestore + 16], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const a1 = interpolate(frame, [704, 726], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const a2 = interpolate(frame, [746, 768], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const a3 = interpolate(frame, [788, 810], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
  const a1Op = computeFocusOpacity(frame, 704, 768, flowRestore, 0.45, 16);
  const a2Op = computeFocusOpacity(frame, 746, 810, flowRestore, 0.45, 16);
  const a3Op = computeFocusOpacity(frame, 788, null, flowRestore, 0.45, 16);

  // Scene label chip (top-left only; top-right stays 100% blank for Bilibili watermark)
  const chapterName =
    frame < 108 ? "演播室对话态" :
    frame < 318 ? "公文原件滚动" :
    frame < 498 ? "去冗余渐进拆账" :
    frame < 678 ? "时间轴推进" :
    "机制与流向链";

  return (
    <AbsoluteFill style={{ backgroundColor: theme.bg, fontFamily: FONT_STACK, color: theme.ink, overflow: "hidden" }}>
      {/* Unified grid backdrop */}
      <AbsoluteFill
        style={{
          backgroundImage: `linear-gradient(to right, ${theme.gridLine} 1px, transparent 1px), linear-gradient(to bottom, ${theme.gridLine} 1px, transparent 1px)`,
          backgroundSize: isPurple ? "48px 48px" : "72px 72px",
        }}
      />

      {/* ========== SCENE 1: Studio Dual-Avatar Intro ========== */}
      {s1Op > 0.01 && (
        <AbsoluteFill style={{ opacity: s1Op }}>
          {/* Center studio editorial card */}
          <div
            style={{
              position: "absolute",
              left: 330,
              top: 170,
              width: 1260,
              height: 708,
              backgroundColor: theme.surface,
              borderRadius: 16,
              border: `1.5px solid ${theme.border}`,
              boxShadow: theme.shadow,
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              padding: "48px 72px",
              boxSizing: "border-box",
            }}
          >
            <div style={{ width: 64, height: 5, borderRadius: 3, backgroundColor: cMain, marginBottom: 30 }} />
            <div style={{ fontSize: 28, fontWeight: 700, color: cMain, letterSpacing: "0.08em" }}>
              引线观察 · 全链路画风演进样片
            </div>
            <div style={{ fontSize: 54, fontWeight: 700, color: theme.ink, marginTop: 18, textAlign: "center", lineHeight: 1.3 }}>
              {theme.label}
            </div>
            <div style={{ fontSize: 24, color: theme.inkMuted, marginTop: 22 }}>
              演播室对话 → 全屏证据 → 拆账 → 时间轴 → 流向链
            </div>
          </div>

          {/* Left avatar: Xiaoxia */}
          <div style={{ position: "absolute", left: 74, top: 416, display: "flex", flexDirection: "column", alignItems: "center" }}>
            <div style={{ width: 182, height: 182, borderRadius: "50%", overflow: "hidden", border: `3px solid ${theme.border}`, boxShadow: theme.shadow, opacity: 0.88 }}>
              <Img src={staticFile("xiaoxia.png")} style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "center 35%" }} />
            </div>
            <div style={{ marginTop: 14, fontSize: 24, fontWeight: 700, color: theme.inkSecondary }}>小夏</div>
          </div>

          {/* Right avatar: Dawei (active speaker) */}
          <div style={{ position: "absolute", right: 74, top: 416, display: "flex", flexDirection: "column", alignItems: "center" }}>
            <div style={{ width: 182, height: 182, borderRadius: "50%", overflow: "hidden", border: `4px solid ${cMain}`, boxShadow: theme.shadow }}>
              <Img src={staticFile("dawei.png")} style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "center 35%" }} />
            </div>
            <div style={{ marginTop: 14, fontSize: 24, fontWeight: 700, color: theme.ink }}>大维</div>
          </div>
        </AbsoluteFill>
      )}

      {/* ========== SCENE 2: Full-Bleed Document Scroll + Highlighter ========== */}
      {s2Op > 0.01 && (
        <AbsoluteFill style={{ opacity: s2Op }}>
          <div
            style={{
              position: "absolute",
              top: 76,
              bottom: 78,
              left: 0,
              right: 0,
              display: "flex",
              justifyContent: "center",
              overflow: "hidden",
            }}
          >
            <div
              style={{
                width: 1320,
                transformOrigin: "50% 42%",
                transform: `scale(${docZoom}) translateY(${docScroll}px)`,
                willChange: "transform",
              }}
            >
              <div
                style={{
                  backgroundColor: theme.paperSurface,
                  color: theme.paperInk,
                  borderRadius: 10,
                  border: `1px solid ${theme.paperBorder}`,
                  boxShadow: theme.shadow,
                  padding: "52px 84px 86px",
                }}
              >
                <div style={{ height: 6, backgroundColor: isPurple ? "#6A4C93" : "#B42D2D", margin: "-52px -84px 38px", borderTopLeftRadius: 10, borderTopRightRadius: 10 }} />
                <div style={{ opacity: 1 - docDim }}>
                  <div style={{ fontSize: 20, fontWeight: 700, color: isPurple ? "#6A4C93" : "#B42D2D" }}>
                    中华人民共和国财政部 · 税政司政策解读
                  </div>
                  <div style={{ height: 1, backgroundColor: theme.paperBorder, margin: "16px 0 24px" }} />
                  <div style={{ fontSize: 40, fontWeight: 700, lineHeight: 1.35, marginBottom: 34 }}>
                    就调整消费税征收环节等有关事项答记者问
                  </div>
                  <p style={{ fontSize: 26, lineHeight: 1.75, color: theme.paperSecondary, margin: "0 0 34px" }}>
                    一、综合考虑行业集中度、流通链条规范程度和征管风险，首批选取小汽车等5个品目开展征收环节后移改革试点。
                  </p>
                  <p style={{ fontSize: 26, lineHeight: 1.75, color: theme.paperSecondary, margin: "0 0 42px" }}>
                    二、相关部门将同步升级税务信息系统，确保政策平稳落地、衔接有序。
                  </p>
                  <div style={{ height: 1, backgroundColor: theme.paperBorder, margin: "24px 0 38px" }} />
                </div>

                <div>
                  <p style={{ fontSize: 29, fontWeight: 700, margin: "0 0 16px" }}>
                    三、小汽车等5个品目后移征收环节后，消费税收入下划地方有什么考虑？
                  </p>
                  <p style={{ fontSize: 28, lineHeight: 1.85, margin: 0 }}>
                    <strong>答：</strong>目前税源集中在生产地，后移征收环节后，税源将向消费地转移。{" "}
                    <span style={{ position: "relative", display: "inline", fontWeight: 700, padding: "2px 6px" }}>
                      <span
                        style={{
                          position: "absolute",
                          inset: 0,
                          backgroundColor: theme.highlight,
                          borderBottom: `4px solid ${isPurple ? "#6A4C93" : "#B42D2D"}`,
                          borderRadius: 4,
                          transformOrigin: "left center",
                          transform: `scaleX(${hlSweep})`,
                        }}
                      />
                      <span style={{ position: "relative", zIndex: 1 }}>
                        改革初期，暂不调整消费税收入归属，仍为中央收入；
                      </span>
                    </span>{" "}
                    待形成稳定数据后，再研究下划地方的具体安排。
                  </p>
                </div>

                <div style={{ opacity: 1 - docDim, marginTop: 44 }}>
                  <p style={{ fontSize: 26, lineHeight: 1.75, color: theme.paperSecondary, margin: 0 }}>
                    四、后续将在总结试点经验、评估征管能力和市场影响的基础上，审慎研究其他品目方案。
                  </p>
                </div>
              </div>
            </div>
          </div>
        </AbsoluteFill>
      )}

      {/* ========== SCENE 3: Progressive De-duplicated Ledger ========== */}
      {s3Op > 0.01 && (
        <AbsoluteFill style={{ opacity: s3Op }}>
          <div style={{ position: "absolute", inset: "152px 150px 132px", display: "flex", flexDirection: "column", justifyContent: "center", gap: 34 }}>
            {ledgerRows.map((row) => {
              const op = computeFocusOpacity(frame, row.enter, row.blur, ledgerRestore, 0.36, 16);
              const actW = computeActiveWeight(frame, row.enter, row.blur, 14);
              const endW = interpolate(frame, [ledgerRestore, ledgerRestore + 16], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
              const bMix = Math.max(actW, endW * 0.72);
              const yOff = interpolate(frame, [row.enter, row.enter + 20], [26, 0], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
              const barP = interpolate(frame, [row.enter + 6, row.enter + 36], [0, 1], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
              return (
                <div
                  key={row.idx}
                  style={{
                    opacity: op,
                    transform: `translateY(${yOff}px) scale(${0.992 + 0.008 * actW})`,
                    backgroundColor: theme.surface,
                    borderRadius: 12,
                    padding: "36px 44px 38px",
                    border: `2px solid ${borderColorForState(true, row.col, bMix, baseBorderRgb)}`,
                    boxShadow: `0 ${10 + 12 * actW}px ${26 + 20 * actW}px rgba(0, 0, 0, ${0.18 + 0.16 * actW})`,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", marginBottom: 22 }}>
                    <div style={{ display: "flex", alignItems: "baseline", gap: 20 }}>
                      <span style={{ fontSize: 26, fontWeight: 700, color: row.col }}>{row.idx}</span>
                      <span style={{ fontSize: 38, fontWeight: 700, color: theme.ink }}>{row.label}</span>
                    </div>
                    <div style={{ display: "flex", alignItems: "baseline", gap: 10 }}>
                      <span style={{ fontSize: 52, fontWeight: 700, color: row.col, fontVariantNumeric: "tabular-nums" }}>
                        {Math.round(row.val * barP).toLocaleString("en-US")}
                      </span>
                      <span style={{ fontSize: 24, fontWeight: 600, color: theme.inkMuted }}>{row.unit}</span>
                    </div>
                  </div>
                  <div style={{ width: "100%", height: 22, borderRadius: 11, backgroundColor: theme.surfaceMuted, overflow: "hidden" }}>
                    <div style={{ width: `${Math.max(0.014, row.ratio * barP) * 100}%`, height: "100%", backgroundColor: row.col, borderRadius: 11 }} />
                  </div>
                </div>
              );
            })}
          </div>
        </AbsoluteFill>
      )}

      {/* ========== SCENE 4: Policy Timeline Progression ========== */}
      {s4Op > 0.01 && (
        <AbsoluteFill style={{ opacity: s4Op }}>
          <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
            <line x1={220} y1={540} x2={1700} y2={540} stroke={theme.border} strokeWidth={4} strokeLinecap="round" />
            {frame >= 502 && (
              <line x1={280} y1={540} x2={tlSpine} y2={540} stroke={cMain} strokeWidth={6} strokeLinecap="round" />
            )}
            {tlNodes.map((n) => {
              const op = computeFocusOpacity(frame, n.enter, n.blur, tlRestore, 0.42, 16);
              const actW = computeActiveWeight(frame, n.enter, n.blur, 14);
              const cm = Math.max(actW, tlEnd);
              const col = mixHex(isPurple ? "#8F88A2" : "#8F98AA", cMain, cm);
              const pop = spring({ frame: Math.max(0, frame - n.enter), fps, config: { damping: 16, stiffness: 160, mass: 0.7 } });
              return (
                <g key={n.yr} opacity={op}>
                  <line x1={n.x} y1={n.above ? 526 : 554} x2={n.x} y2={n.above ? 526 - 72 * pop : 554 + 72 * pop} stroke={col} strokeWidth={3} strokeLinecap="round" />
                  {actW > 0.02 && <circle cx={n.x} cy={540} r={28 * actW} fill={cMain} opacity={0.18 * actW} />}
                  <circle cx={n.x} cy={540} r={12 + 4 * actW} fill={cm > 0.5 ? col : theme.surface} stroke={col} strokeWidth={4} />
                </g>
              );
            })}
          </svg>
          {tlNodes.map((n) => {
            const op = computeFocusOpacity(frame, n.enter, n.blur, tlRestore, 0.42, 16);
            const actW = computeActiveWeight(frame, n.enter, n.blur, 14);
            const yrCol = mixHex(isPurple ? "#BFB8CE" : "#C5CBD8", cMain, Math.max(actW, tlEnd));
            const shift = interpolate(frame, [n.enter, n.enter + 18], [n.above ? 18 : -18, 0], { extrapolateLeft: "clamp", extrapolateRight: "clamp", easing: EDITORIAL_EASE });
            return (
              <div
                key={`t-${n.yr}`}
                style={{
                  position: "absolute",
                  left: n.x - 180,
                  width: 360,
                  top: n.above ? 302 : 644,
                  textAlign: "center",
                  opacity: op,
                  transform: `translateY(${shift}px)`,
                }}
              >
                <div style={{ fontSize: 48, fontWeight: 700, color: yrCol, lineHeight: 1.15 }}>{n.yr}</div>
                <div style={{ fontSize: 32, fontWeight: 700, color: theme.ink, marginTop: 10 }}>{n.t}</div>
                <div style={{ fontSize: 23, color: theme.inkMuted, marginTop: 6 }}>{n.sub}</div>
              </div>
            );
          })}
        </AbsoluteFill>
      )}

      {/* ========== SCENE 5: Fiscal Flow Diagram ========== */}
      {s5Op > 0.01 && (
        <AbsoluteFill style={{ opacity: s5Op }}>
          <svg width={1920} height={1080} style={{ position: "absolute", inset: 0 }}>
            <defs>
              <marker id={`ab-${themeId}`} markerWidth="12" markerHeight="12" refX="8" refY="6" orient="auto">
                <path d="M0,1 L10,6 L0,11 Z" fill={cBlue} />
              </marker>
              <marker id={`am-${themeId}`} markerWidth="12" markerHeight="12" refX="8" refY="6" orient="auto">
                <path d="M0,1 L10,6 L0,11 Z" fill={cMain} />
              </marker>
              <marker id={`aa-${themeId}`} markerWidth="12" markerHeight="12" refX="8" refY="6" orient="auto">
                <path d="M0,1 L10,6 L0,11 Z" fill={cAmber} />
              </marker>
            </defs>
            <path d="M 524 460 L 774 460" fill="none" stroke={cBlue} strokeWidth={4} strokeDasharray={250} strokeDashoffset={250 * (1 - a1)} markerEnd={a1 > 0.85 ? `url(#ab-${themeId})` : undefined} opacity={a1Op} />
            <path d="M 1144 460 L 1394 460" fill="none" stroke={cMain} strokeWidth={4} strokeDasharray={250} strokeDashoffset={250 * (1 - a2)} markerEnd={a2 > 0.85 ? `url(#am-${themeId})` : undefined} opacity={a2Op} />
            <path d="M 1580 564 L 1580 780 L 1212 780" fill="none" stroke={cAmber} strokeWidth={4} strokeLinejoin="round" strokeDasharray={584} strokeDashoffset={584 * (1 - a3)} markerEnd={a3 > 0.85 ? `url(#aa-${themeId})` : undefined} opacity={a3Op} />
          </svg>
          <div style={{ position: "absolute", left: 589, width: 120, top: 420, textAlign: "center", fontSize: 21, fontWeight: 700, color: cBlue, opacity: a1Op * Math.min(1, Math.max(0, (a1 - 0.35) / 0.5)) }}>征管后移</div>
          <div style={{ position: "absolute", left: 1209, width: 120, top: 420, textAlign: "center", fontSize: 21, fontWeight: 700, color: cMain, opacity: a2Op * Math.min(1, Math.max(0, (a2 - 0.35) / 0.5)) }}>收入判定</div>
          {flowBoxes.map((b) => {
            const op = computeFocusOpacity(frame, b.enter, b.blur, flowRestore, 0.42, 16);
            const actW = computeActiveWeight(frame, b.enter, b.blur, 14);
            const bMix = Math.max(actW, flowEnd);
            const sp = spring({ frame: Math.max(0, frame - b.enter), fps, config: { damping: 18, stiffness: 150, mass: 0.75 } });
            const isBot = b.id === "impact";
            return (
              <div
                key={b.id}
                style={{
                  position: "absolute",
                  left: b.cx - b.w / 2,
                  top: b.cy - b.h / 2,
                  width: b.w,
                  height: b.h,
                  opacity: op,
                  transform: `translateY(${(1 - sp) * 20}px) scale(${0.985 + 0.015 * actW})`,
                  backgroundColor: theme.surface,
                  borderRadius: 14,
                  border: `2.5px solid ${borderColorForState(true, b.col, bMix, baseBorderRgb)}`,
                  boxShadow: `0 ${12 + 12 * actW}px ${26 + 22 * actW}px rgba(0, 0, 0, ${0.22 + 0.18 * actW})`,
                  display: "flex",
                  flexDirection: "column",
                  alignItems: "center",
                  justifyContent: "center",
                  padding: "16px 24px",
                  boxSizing: "border-box",
                }}
              >
                {!isBot && (
                  <div style={{ position: "absolute", top: 0, left: 36, right: 36, height: 6, borderBottomLeftRadius: 4, borderBottomRightRadius: 4, backgroundColor: b.col, opacity: 0.45 + 0.55 * bMix }} />
                )}
                <div style={{ fontSize: isBot ? 22 : 21, fontWeight: 700, color: b.col, letterSpacing: "0.04em" }}>{b.tag}</div>
                <div style={{ fontSize: 38, fontWeight: 700, color: isBot ? b.col : theme.ink, marginTop: 10 }}>{b.title}</div>
                {b.sub ? <div style={{ fontSize: 22, color: theme.inkMuted, marginTop: 10 }}>{b.sub}</div> : null}
              </div>
            );
          })}
        </AbsoluteFill>
      )}

      {/* Top-left subtle label (top-right 100% blank for Bilibili watermark) */}
      <div
        style={{
          position: "absolute",
          left: 48,
          top: 26,
          display: "flex",
          alignItems: "center",
          gap: 12,
          fontSize: 20,
          fontWeight: 600,
          color: theme.inkSecondary,
        }}
      >
        <span style={{ color: cMain, fontWeight: 700 }}>引线观察</span>
        <span style={{ opacity: 0.4 }}>·</span>
        <span>{chapterName}</span>
      </div>

      {/* Minimal bottom-left speaker pill (only during full-bleed evidence scenes) */}
      {pillOp > 0.01 && (
        <div
          style={{
            position: "absolute",
            left: 48,
            bottom: 22,
            height: 44,
            padding: "0 16px 0 6px",
            borderRadius: 22,
            backgroundColor: theme.surface,
            border: `1px solid ${theme.border}`,
            display: "flex",
            alignItems: "center",
            gap: 10,
            opacity: pillOp,
            boxShadow: "0 8px 20px rgba(0,0,0,0.28)",
          }}
        >
          <div style={{ width: 32, height: 32, borderRadius: "50%", overflow: "hidden", border: `1.5px solid ${cMain}` }}>
            <Img src={staticFile("dawei.png")} style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "center 35%" }} />
          </div>
          <span style={{ fontSize: 18, fontWeight: 600, color: theme.ink }}>大维</span>
        </div>
      )}

      {/* Bottom hairline progress bar */}
      <div
        style={{
          position: "absolute",
          left: 0,
          bottom: 0,
          width: `${(frame / (durationInFrames - 1)) * 100}%`,
          height: 5,
          backgroundColor: cMain,
          opacity: 0.9,
        }}
      />
    </AbsoluteFill>
  );
};
