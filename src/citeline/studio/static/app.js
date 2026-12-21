const state = {
  status: null,
  episodes: [],
  currentEpisodeId: null,
  episodeDetail: null,
  shortlist: null,
  selectedTopics: [],
  ingestedUrlMeta: {},
  activeJobId: null,
  lastJobId: null,
  eventSource: null,
};

const $ = (id) => document.getElementById(id);

function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
  if (!res.ok) {
    throw new Error(data.detail || `HTTP ${res.status}`);
  }
  return data;
}

function getSelectedModel() {
  return $("select-model").value || "";
}

async function refreshStatus() {
  try {
    const st = await api("/api/status");
    state.status = st;

    const dockerOk = st.services.dailyhot.ready || st.services.rsshub.ready;
    setPill("pill-docker", dockerOk, dockerOk ? "Docker 采集就绪" : "Docker 未就绪");

    const llmOk = st.llm.ready;
    setPill("pill-llm", llmOk, llmOk ? `本地 LLM (${st.llm.models.length} 模型)` : "本地 LLM 未启动");
    if (st.llm.monitor_url) $("link-llm-monitor").href = st.llm.monitor_url;

    const sel = $("select-model");
    const prev = sel.value || "";
    sel.innerHTML = "";

    let firstCloudVal = "";
    if (st.cloud_llm && st.cloud_llm.configured && (st.cloud_llm.models || []).length) {
      const grpCloud = document.createElement("optgroup");
      grpCloud.label = `云端主力 (${st.cloud_llm.label || "Cloud"})`;
      for (const cm of st.cloud_llm.models) {
        const opt = document.createElement("option");
        opt.value = `cloud:${cm}`;
        opt.textContent = `${st.cloud_llm.label || "Cloud"} · ${cm}`;
        grpCloud.appendChild(opt);
        if (!firstCloudVal) firstCloudVal = opt.value;
      }
      sel.appendChild(grpCloud);
    }

    if (st.show_local_llm) {
      const grpAuto = document.createElement("optgroup");
      grpAuto.label = "本地策略";
      grpAuto.innerHTML =
        `<option value="smart">智能分档（选品/简报 IQ2 · 深度 Q4）</option>` +
        `<option value="">按 .env 默认（${escapeHtml(st.llm.configured_model || "auto")}）</option>`;
      sel.appendChild(grpAuto);
      if ((st.llm.models || []).length) {
        const grpLocal = document.createElement("optgroup");
        grpLocal.label = "本机免费 (Atomic Engine 8080)";
        for (const m of st.llm.models) {
          const opt = document.createElement("option");
          opt.value = m;
          opt.textContent = m;
          grpLocal.appendChild(opt);
        }
        sel.appendChild(grpLocal);
      }
    } else if (!firstCloudVal) {
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = `按 .env 默认（${st.llm.configured_model || "auto"}）`;
      sel.appendChild(opt);
    }

    if (prev && [...sel.options].some((o) => o.value === prev)) {
      sel.value = prev;
    } else if (firstCloudVal) {
      sel.value = firstCloudVal;
    }

    if (st.active_job && st.active_job.job_id !== state.activeJobId) {
      attachJobStream(st.active_job);
    }
  } catch (err) {
    showToast(`状态检测失败：${err.message}`);
  }
}

function setPill(id, ok, text) {
  const el = $(id);
  el.classList.remove("ok", "bad");
  el.classList.add(ok ? "ok" : "bad");
  el.innerHTML = `<span class="dot"></span>${escapeHtml(text)}`;
}

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function loadEpisodes(selectId = null) {
  const data = await api("/api/episodes");
  state.episodes = data.episodes || [];
  renderEpisodeList();
  const target = selectId || state.currentEpisodeId || (state.episodes[0] && state.episodes[0].episode_id);
  if (target) {
    await selectEpisode(target);
  }
}

function renderEpisodeList() {
  const box = $("episode-list");
  box.innerHTML = "";
  if (!state.episodes.length) {
    box.innerHTML = `<div class="muted" style="padding:12px;">暂无期次，请点击上方新建。</div>`;
    return;
  }
  for (const ep of state.episodes) {
    const btn = document.createElement("button");
    btn.className = `ep-item${ep.episode_id === state.currentEpisodeId ? " active" : ""}`;
    const trackText = ep.track === "deep_dive" ? "深度" : "简报";
    const badges = [
      trackText,
      ep.managed ? "工作区" : "历史",
      ep.has_mp4 ? "已出片" : ep.has_vo ? "有文稿" : "待制作",
    ];
    btn.innerHTML = `
      <div class="ep-item-title">${escapeHtml(ep.title)}</div>
      <div class="ep-item-meta">${badges.map((b) => `<span>${escapeHtml(b)}</span>`).join("·")}</div>
    `;
    btn.addEventListener("click", () => selectEpisode(ep.episode_id));
    box.appendChild(btn);
  }
}

async function selectEpisode(episodeId) {
  state.currentEpisodeId = episodeId;
  renderEpisodeList();
  const detail = await api(`/api/episodes/${encodeURIComponent(episodeId)}`);
  state.episodeDetail = detail;
  state.selectedTopics = Array.isArray(detail.meta.selected_topics) ? [...detail.meta.selected_topics] : [];

  $("empty-state").classList.add("hidden");
  $("episode-view").classList.remove("hidden");

  const spec = detail.track_spec || {};
  $("ep-track-tag").textContent = spec.label || detail.meta.track;
  $("ep-maturity-tag").textContent = spec.maturity === "verified" ? "已实战闭环" : "可扩展轨道";
  $("ep-id-label").textContent = detail.meta.episode_id;
  $("ep-title").textContent = detail.meta.title || detail.meta.episode_id;
  $("ep-tagline").textContent = `${spec.tagline || ""} · 网页端选完保存后回对话交接`;
  $("hint-model-tip").textContent = "写稿、审稿与交付门禁均在对话内进行";

  // Keep Step 1 focused on topic selection & handoff
  const isDeep = Boolean(spec.supports_synthesize);
  $("wrap-sl-synth").classList.add("hidden");
  $("sl-synth").checked = false;
  $("btn-ref-ai-pick").classList.add("hidden");
  $("btn-synth-export").classList.add("hidden");
  $("btn-synth-import-open").classList.add("hidden");

  renderTopicQueue();
  updateSelectedCount();
  renderBriefs(detail.briefs || []);
  renderQualityAndBranding(detail);
  renderScriptEval(detail.script_eval || null);
  renderVoEditor(detail.vo || {});
  renderCards(detail.cards || []);
  renderPublish(detail);
  await loadSelectedTopicsStatus();
  await loadShortlist();
}

function renderQualityAndBranding(detail) {
  const brand = detail.branding || { profiles: [], host_avatar: "" };
  const sel = $("prod-profile");
  const prevVal = sel.value;
  sel.innerHTML = "";
  const track = detail.meta?.track || "reference";
  let preferred = detail.meta?.profile || "";
  for (const p of brand.profiles || []) {
    const opt = document.createElement("option");
    opt.value = p.path;
    opt.textContent = p.label;
    sel.appendChild(opt);
    if ((!preferred || preferred === "reference") && track === "reference" && p.track === "reference" && p.path !== "reference") {
      preferred = p.path;
    }
  }
  if (prevVal && [...sel.options].some((o) => o.value === prevVal)) {
    sel.value = prevVal;
  } else if (preferred && [...sel.options].some((o) => o.value === preferred)) {
    sel.value = preferred;
  }

  $("prod-host-avatar").checked = Boolean(brand.host_avatar);
  $("prod-host-avatar").disabled = !brand.host_avatar;

  const qBox = $("quality-banner");
  const warns = (detail.quality_warnings || []).filter((w) => w.level === "error" || w.level === "warn");
  if (!detail.briefs?.length) {
    qBox.classList.add("hidden");
    qBox.innerHTML = "";
  } else if (!warns.length) {
    qBox.classList.remove("hidden");
    qBox.innerHTML = `<div class="q-alert ok">出片前质量体检通过：未检出跨题污染、词中异常断句或超长句。</div>`;
  } else {
    qBox.classList.remove("hidden");
    qBox.innerHTML = warns
      .map((w) => `<div class="q-alert ${escapeHtml(w.level)}"><strong>[${escapeHtml(w.code)}]</strong> ${escapeHtml(w.message)}</div>`)
      .join("");
  }
}

async function loadShortlist() {
  if (!state.currentEpisodeId) return;
  const sl = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/shortlist`);
  state.shortlist = sl;
  $("shortlist-raw-md").textContent = sl.exists ? sl.markdown : "尚未生成 shortlist.md，点击上方「运行采集与选品」。";
  renderShortlistCards(sl);
}

function buildTopicCard(item, isProposal) {
  const checked = state.selectedTopics.some((t) => t.title === item.title);
  const isCovered = Boolean(item.history_match && item.history_match.relation === "duplicate_recent");
  const isHighRisk = Boolean(item.compliance_warning && item.compliance_warning.includes("B站高危"));
  const card = document.createElement("div");
  card.className = `topic-card${checked ? " selected" : ""}${isCovered ? " is-covered" : ""}${isHighRisk ? " is-risk" : ""}`;

  const scoreCls = item.score != null && item.score >= 7.5 ? "score-badge high" : "score-badge";
  const tagParts = [];
  if (item.topic_bucket) tagParts.push(`<span class="tag-chip fmt">${escapeHtml(item.topic_bucket)}</span>`);
  else if (item.format) tagParts.push(`<span class="tag-chip fmt">${escapeHtml(item.format)}</span>`);
  if (item.history_match && item.history_match.badge_text) {
    const hmCls = isCovered ? "tag-chip dup" : "tag-chip followup";
    tagParts.push(`<span class="${hmCls}">${escapeHtml(item.history_match.badge_text)}</span>`);
  }
  if (item.compliance_warning) {
    tagParts.push(`<span class="tag-chip risk">${escapeHtml(item.compliance_warning)}</span>`);
  }
  if (item.source_status) tagParts.push(`<span class="tag-chip">${escapeHtml(item.source_status)}</span>`);
  for (const s of (item.sources || []).slice(0, 4)) {
    tagParts.push(`<span class="tag-chip src">${escapeHtml(s)}</span>`);
  }

  const angleText = item.editor_angle || item.editor_note || "";
  const angleHtml = angleText ? `<div class="topic-angle">${escapeHtml(angleText)}</div>` : "";

  const links = item.links || [];
  const linksHtml = links.length
    ? `<div class="topic-links">${links
        .map(
          (lk) =>
            `<div class="topic-link-row"><span class="topic-link-src">${escapeHtml(lk.source)}${
              lk.date ? " · " + escapeHtml(lk.date.slice(5)) : ""
            }</span><a href="${escapeHtml(lk.url)}" target="_blank" rel="noopener">${escapeHtml(lk.title)}</a></div>`
        )
        .join("")}</div>`
    : `<div class="topic-card-body">${escapeHtml(item.summary || "")}</div>`;

  const gapHtml = item.silence_gap ? `<div class="topic-gap">提示：${escapeHtml(item.silence_gap)}</div>` : "";

  card.innerHTML = `
    <div class="topic-card-head">
      <input type="checkbox" ${checked ? "checked" : ""} />
      <div class="topic-card-title">${isProposal ? `<span class="badge bad">${escapeHtml(item.id)}</span> ` : ""}${escapeHtml(item.title)}</div>
      ${item.score != null ? `<span class="${scoreCls}">${item.score}</span>` : ""}
    </div>
    ${tagParts.length ? `<div class="topic-tags">${tagParts.join("")}</div>` : ""}
    ${angleHtml}
    ${linksHtml}
    ${gapHtml}
  `;
  const chk = card.querySelector("input");
  chk.addEventListener("change", () => toggleTopicSelection(item, chk.checked, card));
  card.addEventListener("click", (e) => {
    if (e.target.closest("a") || e.target === chk) return;
    chk.checked = !chk.checked;
    toggleTopicSelection(item, chk.checked, card);
  });
  return card;
}

const rawTierState = { loaded: false, offset: 0, limit: 60, total: 0, hasMore: false, items: [] };

function findCardDataByTitle(title) {
  const sl = state.shortlist || {};
  const pools = [
    ...(sl.proposals || []),
    ...(sl.candidates || []),
    ...(sl.stage1_candidates || []),
    ...(rawTierState.items || []),
  ];
  return pools.find((x) => x && x.title === title) || null;
}

function renderSelectedTier() {
  const box = $("shortlist-selected");
  const cntEl = $("tier-selected-count");
  if (!box) return;
  const list = state.selectedTopics || [];
  if (cntEl) cntEl.textContent = `${list.length} 条`;
  box.innerHTML = "";
  if (!list.length) {
    box.innerHTML = `<div class="muted" style="padding:10px;">尚未勾选选题，请在下方目录 1 / 目录 2 / 目录 3 中勾选（推荐 5–7 条）。</div>`;
    return;
  }
  for (const t of list) {
    const rich = findCardDataByTitle(t.title);
    const cardData = rich || {
      title: t.title,
      keyword: t.keyword || "",
      score: null,
      format: "已选选题",
      sources: [],
      links: [],
      summary: t.keyword ? `检索关键词：${t.keyword}` : "",
    };
    box.appendChild(buildTopicCard(cardData, false));
  }
}

function syncCardCheckboxesByTitle(title, checked) {
  for (const containerId of ["shortlist-proposals", "shortlist-candidates", "shortlist-stage1", "shortlist-raw-items"]) {
    const cont = $(containerId);
    if (!cont) continue;
    for (const card of cont.querySelectorAll(".topic-card")) {
      const titleEl = card.querySelector(".topic-card-title");
      const rawTitle = titleEl ? titleEl.textContent.replace(/^P\d+\s+/, "").trim() : "";
      if (rawTitle === title) {
        const chk = card.querySelector("input[type='checkbox']");
        if (chk) chk.checked = checked;
        card.classList.toggle("selected", checked);
      }
    }
  }
}

async function loadRawTierItems(reset = true) {
  if (!state.currentEpisodeId) return;
  const box = $("shortlist-raw-items");
  const btnMore = $("btn-raw-more");
  if (reset) {
    rawTierState.offset = 0;
    rawTierState.items = [];
    box.innerHTML = `<div class="muted" style="padding:10px;">正在加载原始入库新闻...</div>`;
  }
  const q = ($("raw-filter-q")?.value || "").trim();
  const src = ($("raw-filter-source")?.value || "").trim();
  const days = parseInt($("raw-filter-days")?.value || "3", 10) || 3;
  const qs = new URLSearchParams({
    days: String(days),
    q,
    source: src,
    limit: String(rawTierState.limit),
    offset: String(rawTierState.offset),
  });
  const res = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/raw-items?${qs.toString()}`);
  rawTierState.loaded = true;
  rawTierState.total = res.total || 0;
  rawTierState.hasMore = Boolean(res.has_more);
  rawTierState.offset += (res.items || []).length;

  const srcSel = $("raw-filter-source");
  if (srcSel && srcSel.options.length <= 1 && (res.available_sources || []).length) {
    const curVal = srcSel.value;
    srcSel.innerHTML = `<option value="">全部来源媒体 (${res.available_sources.length})</option>` +
      res.available_sources.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("");
    srcSel.value = curVal;
  }

  if (reset) box.innerHTML = "";
  if (reset && !(res.items || []).length) {
    box.innerHTML = `<div class="muted" style="padding:10px;">当前筛选条件下暂无原始入库新闻。</div>`;
  } else {
    for (const it of res.items || []) {
      rawTierState.items.push(it);
      box.appendChild(buildTopicCard(it, false));
    }
  }
  renderSelectedTier();
  $("tier-raw-count").textContent = `${rawTierState.total} 条`;
  if (btnMore) {
    btnMore.classList.toggle("hidden", !rawTierState.hasMore);
    btnMore.textContent = `加载更多（已显示 ${rawTierState.offset} / ${rawTierState.total} 条）`;
  }
}

function renderShortlistCards(sl) {
  const propBox = $("shortlist-proposals");
  const candBox = $("shortlist-candidates");
  const s1Box = $("shortlist-stage1");
  propBox.innerHTML = "";
  candBox.innerHTML = "";
  if (s1Box) s1Box.innerHTML = "";

  const cands = sl.candidates || [];
  const s1Cands = sl.stage1_candidates || [];

  for (const p of sl.proposals || []) propBox.appendChild(buildTopicCard(p, true));
  for (const c of cands) candBox.appendChild(buildTopicCard(c, false));
  if (s1Box) {
    if (!s1Cands.length) {
      s1Box.innerHTML = `<div class="muted" style="padding:10px;">当前没有未进目录 1 的其余聚类事件。</div>`;
    } else {
      for (const sc of s1Cands) s1Box.appendChild(buildTopicCard(sc, false));
    }
  }

  const topCntEl = $("tier-top-count");
  if (topCntEl) topCntEl.textContent = `${cands.length} 条`;
  const s1CntEl = $("tier-stage1-count");
  if (s1CntEl) s1CntEl.textContent = `${s1Cands.length} 条`;
  const rawCntEl = $("tier-raw-count");
  if (rawCntEl) rawCntEl.textContent = `${sl.raw_recent_count || 0} 条`;

  rawTierState.loaded = false;
  const rawBoxEl = $("tier-raw-box");
  if (rawBoxEl && rawBoxEl.open) {
    loadRawTierItems(true).catch(() => {});
  }
  renderSelectedTier();
  updateSelectedCount();
}

async function loadSelectedTopicsStatus() {
  const bar = $("handoff-status-bar");
  if (!bar || !state.currentEpisodeId) return;
  try {
    const res = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/selected-topics`);
    if (res && res.exists) {
      renderHandoffBanner(res);
      if ($("handoff-note-input")) $("handoff-note-input").value = res.note || "";
    } else {
      bar.classList.add("hidden");
    }
  } catch {
    bar.classList.add("hidden");
  }
}

function renderHandoffBanner(info) {
  const bar = $("handoff-status-bar");
  if (!bar) return;
  bar.classList.remove("hidden");
  $("handoff-status-title").textContent = `已保存选题交接文件（${info.count || 0} 条）`;
  $("handoff-status-path").textContent = info.path || "";
  $("handoff-status-time").textContent = info.confirmed_at ? `· ${info.confirmed_at.replace("T", " ").slice(0, 19)} UTC` : "";
  $("handoff-cmd-preview").textContent = info.handoff_command || `${state.currentEpisodeId} 选好了，共 ${info.count || 0} 条`;
}

async function confirmTopicsAndSave() {
  if (!state.currentEpisodeId) return;
  if (!state.selectedTopics.length) {
    showToast("请先勾选至少 1 条选题（推荐 5–6 条）");
    return;
  }
  const btn = $("btn-confirm-topics");
  const prevLabel = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "保存中...";
  }
  try {
    const enriched = state.selectedTopics.map((t) => {
      const rich = findCardDataByTitle(t.title);
      return {
        title: t.title,
        keyword: t.keyword || rich?.search_keyword || rich?.keyword || "",
        urls: (t.urls && t.urls.length ? t.urls : (rich?.links || []).map((l) => l && l.url).filter(Boolean)),
        sources: t.sources || rich?.sources || [],
        topic_bucket: t.topic_bucket || rich?.topic_bucket || "",
        score: t.score ?? rich?.score ?? null,
        summary: t.summary || rich?.summary || "",
        compliance_warning: t.compliance_warning || rich?.compliance_warning || "",
        history_match: t.history_match || rich?.history_match || null,
        note: t.note || "",
      };
    });
    const note = ($("handoff-note-input")?.value || "").trim();
    const res = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/confirm-topics`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ topics: enriched, note }),
    });
    renderHandoffBanner(res);
    showToast(`已保存 ${res.count} 条选题到 selected_topics.json`);
  } catch (err) {
    showToast(`保存失败：${err.message}`);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevLabel || "确认选题并保存";
    }
  }
}

async function toggleTopicSelection(item, checked, cardEl) {
  if (checked) {
    if (!state.selectedTopics.some((t) => t.title === item.title)) {
      const urls = (item.links || []).map((l) => l && l.url).filter(Boolean);
      state.selectedTopics.push({
        title: item.title,
        keyword: item.search_keyword || item.keyword || "",
        urls,
        sources: item.sources || [],
        topic_bucket: item.topic_bucket || "",
        score: item.score ?? null,
        summary: item.summary || "",
        compliance_warning: item.compliance_warning || "",
        history_match: item.history_match || null,
      });
    }
    cardEl.classList.add("selected");
  } else {
    state.selectedTopics = state.selectedTopics.filter((t) => t.title !== item.title);
    cardEl.classList.remove("selected");
  }
  syncCardCheckboxesByTitle(item.title, checked);
  renderSelectedTier();
  updateSelectedCount();
  renderTopicQueue();
  try {
    await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ selected_topics: state.selectedTopics }),
    });
  } catch {}
}

function updateSelectedCount() {
  const el = $("selected-count");
  if (!el) return;
  const count = state.selectedTopics.length;
  const track = state.episodeDetail?.meta?.track || "reference";
  if (track === "reference") {
    if (count >= 5 && count <= 7) {
      el.className = "capacity-badge ok";
      el.textContent = `已勾选 ${count} 条（推荐 5–7 条 · 达标）`;
    } else if (count < 5) {
      el.className = "capacity-badge warn";
      el.textContent = `已勾选 ${count} 条（推荐 5–7 条 · 偏少）`;
    } else {
      el.className = "capacity-badge over";
      el.textContent = `已勾选 ${count} 条（推荐 5–7 条 · 偏多）`;
    }
    return;
  }
  el.className = "muted";
  el.textContent = `已勾选 ${count} 条`;
}

function resolveBoundUrlLabel(url, topic) {
  const meta = state.ingestedUrlMeta[url];
  if (meta) {
    const src = meta.source_name ? `${meta.source_name} · ` : "";
    const ttl = meta.title || url;
    const chars = meta.char_count ? ` (${meta.char_count}字)` : "";
    return `${src}${ttl}${chars}`;
  }
  const rich = findCardDataByTitle(topic?.title || "");
  if (rich && Array.isArray(rich.links)) {
    const hit = rich.links.find((l) => l && l.url === url);
    if (hit) {
      const src = hit.source ? `${hit.source} · ` : "";
      return `${src}${hit.title || url}`;
    }
  }
  try {
    const u = new URL(url);
    return `${u.hostname.replace(/^www\./, "")}${u.pathname.slice(0, 28)}`;
  } catch {
    return String(url).slice(0, 44);
  }
}

function buildEnrichedTopics() {
  return state.selectedTopics.map((t) => {
    const baseUrls = Array.isArray(t.urls) ? t.urls.filter(Boolean) : [];
    if (baseUrls.length) return { ...t, urls: baseUrls };
    const rich = findCardDataByTitle(t.title);
    const urls = rich ? (rich.links || []).map((l) => l && l.url).filter(Boolean) : [];
    return { ...t, urls };
  });
}

async function syncSelectedTopicsToServer() {
  if (!state.currentEpisodeId) return;
  try {
    await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ selected_topics: buildEnrichedTopics() }),
    });
  } catch {}
}

async function reinvestigateSingleTopic(idx) {
  const topics = buildEnrichedTopics();
  const target = topics[idx];
  if (!target || !(target.title || "").trim()) {
    return showToast("请先填写该条选题的标题");
  }
  try {
    const job = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/investigate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        topics,
        topic_indices: [idx],
        web_supplement: $("inv-web-sup").checked,
        max_items: Number($("inv-max-items").value) || 5,
        model: getSelectedModel(),
        extra_args: $("inv-extra-args").value,
      }),
    });
    attachJobStream(job);
  } catch (err) {
    showToast(`重核本条失败：${err.message}`);
  }
}

async function ingestUrlForTopic(idx, urlInput, submitBtn, statusEl) {
  const url = (urlInput.value || "").trim();
  if (!url) return showToast("请先粘贴完整链接");
  submitBtn.disabled = true;
  statusEl.textContent = "正在抓取并校验正文...";
  statusEl.className = "q-ingest-status muted";
  try {
    await syncSelectedTopicsToServer();
    const res = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/reach-ingest`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        topic_index: idx,
        auto_reinvestigate: true,
        model: getSelectedModel(),
        max_items: Number($("inv-max-items").value) || 5,
      }),
    });
    if (res.item) {
      state.ingestedUrlMeta[url] = res.item;
      if (res.item.url) state.ingestedUrlMeta[res.item.url] = res.item;
    }
    if (Array.isArray(res.selected_topics)) {
      state.selectedTopics = res.selected_topics;
    }
    const fetchedTitle = res.item?.title || res.item?.source_name || "外部链接";
    const chars = res.item?.char_count || 0;
    showToast(`已入库「${fetchedTitle.slice(0, 24)}」（${chars} 字），正在重核第 ${idx + 1} 条`);
    renderTopicQueue();
    updateSelectedCount();
    if (res.job) attachJobStream(res.job);
  } catch (err) {
    statusEl.textContent = err.message;
    statusEl.className = "q-ingest-status err";
    showToast(err.message);
  } finally {
    submitBtn.disabled = false;
  }
}

function renderTopicQueue() {
  const box = $("topic-queue");
  box.innerHTML = "";
  if (!state.selectedTopics.length) {
    box.innerHTML = `<div class="muted">暂无待核查选题。可从「01 选品台」勾选，或点击「+ 手动加 1 条选题」/「+ 贴外部链接新增一条选题」。</div>`;
    return;
  }
  state.selectedTopics.forEach((t, idx) => {
    const urls = Array.isArray(t.urls) ? t.urls.filter(Boolean) : [];
    const urlsHtml = urls.length
      ? `<span class="q-url-count">已绑 ${urls.length} 条链接</span>` +
        urls
          .map((u) => {
            const label = resolveBoundUrlLabel(u, t);
            return `<a class="q-url-chip" href="${escapeHtml(u)}" target="_blank" rel="noopener" title="${escapeHtml(u)}">${escapeHtml(label)}</a>`;
          })
          .join("")
      : `<span class="q-url-count empty">尚未绑定实证链接（可点右侧「+ 补证链接」一键补入）</span>`;

    const row = document.createElement("div");
    row.className = "queue-row";
    row.innerHTML = `
      <div class="queue-main">
        <span class="queue-idx mono">${idx + 1}</span>
        <input type="text" class="q-title" value="${escapeHtml(t.title)}" placeholder="选题标题" />
        <input type="text" class="q-kw" value="${escapeHtml(t.keyword || "")}" placeholder="检索关键词（可选）" />
        <div class="inline-actions queue-actions">
          <button class="btn btn-dark btn-sm btn-add-url" title="为本条选题贴入外部报道/公告链接，自动抓取入库并仅重核本条">+ 补证链接</button>
          <button class="btn btn-outline btn-sm btn-reinvestigate" title="仅重核本条选题（不重跑其余选题）">重核本条</button>
          <button class="btn btn-outline btn-sm btn-local-search" title="0 成本秒搜本地归档里的财媒/一线报道">查本地财媒</button>
          <button class="btn btn-outline btn-sm btn-ai-search" title="复制联网补搜提示词给网页版 AI">网页 AI 补搜</button>
          <button class="btn btn-outline btn-sm btn-remove">移除</button>
        </div>
      </div>
      <div class="queue-url-meta">${urlsHtml}</div>
      <div class="queue-ingest-drawer hidden">
        <input type="text" class="q-ingest-url grow-input" placeholder="粘贴该条新闻的补充报道/公告直达链接（http/https）..." />
        <button class="btn btn-accent btn-sm btn-ingest-submit">一键入库并重核本条</button>
        <span class="q-ingest-status muted"></span>
      </div>
    `;
    row.querySelector(".q-title").addEventListener("input", (e) => { state.selectedTopics[idx].title = e.target.value; });
    row.querySelector(".q-kw").addEventListener("input", (e) => { state.selectedTopics[idx].keyword = e.target.value; });
    row.querySelector(".btn-local-search").addEventListener("click", () => searchLocalMediaForTopic(state.selectedTopics[idx]));
    row.querySelector(".btn-ai-search").addEventListener("click", () => copyWebAiSearchPrompt(state.selectedTopics[idx]));
    row.querySelector(".btn-reinvestigate").addEventListener("click", () => reinvestigateSingleTopic(idx));

    const drawer = row.querySelector(".queue-ingest-drawer");
    const urlInput = row.querySelector(".q-ingest-url");
    const submitBtn = row.querySelector(".btn-ingest-submit");
    const statusEl = row.querySelector(".q-ingest-status");

    row.querySelector(".btn-add-url").addEventListener("click", () => {
      const opening = drawer.classList.contains("hidden");
      drawer.classList.toggle("hidden", !opening);
      if (opening) urlInput.focus();
    });
    submitBtn.addEventListener("click", () => ingestUrlForTopic(idx, urlInput, submitBtn, statusEl));
    urlInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") ingestUrlForTopic(idx, urlInput, submitBtn, statusEl);
    });

    row.querySelector(".btn-remove").addEventListener("click", () => {
      state.selectedTopics.splice(idx, 1);
      renderTopicQueue();
      updateSelectedCount();
      syncSelectedTopicsToServer();
    });
    box.appendChild(row);
  });
}

async function searchLocalMediaForTopic(topic) {
  const q = (topic.keyword || topic.title || "").trim();
  if (!q) return showToast("请先填写选题标题或检索关键词");
  try {
    const res = await api(
      `/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/archive-search?q=${encodeURIComponent(q)}&non_official_only=true&limit=12`
    );
    if (!res.items || !res.items.length) {
      showToast(`本地归档暂未命中「${q}」的非官方报道，可点「网页 AI 补搜」`);
      return;
    }
    const lines = res.items.map(
      (it, i) =>
        `${i + 1}. [${it.source_name} · ${it.actor_level} · ${it.published_at.slice(0, 10)}]\n` +
        `   标题：${it.title}\n   链接：${it.url}\n   摘要：${it.snippet}`
    );
    openBridgeModal({
      title: `本地归档非官方/财媒命中（共 ${res.total} 条，展示前 ${res.items.length} 条）`,
      desc: `检索词：「${q}」（0 成本秒搜）。若已覆盖财媒视角，可直接在「检索关键词」填入更精准的共享词后核查。`,
      text: lines.join("\n\n"),
      readonly: true,
      showCopy: true,
      showImport: false,
    });
  } catch (err) {
    showToast(`本地补搜失败：${err.message}`);
  }
}

async function copyWebAiSearchPrompt(topic) {
  const title = (topic.title || "").trim();
  const kw = (topic.keyword || "").trim();
  const prompt =
    `我正在核查这条新闻/政策，目前只有官方通稿，缺少一线现场或市场化媒体解读：\n` +
    `- 选题：${title}\n` +
    (kw ? `- 关键词：${kw}\n` : "") +
    `请帮我联网检索 2–3 篇权威市场化媒体（优先财新、澎湃新闻、第一财经、界面、南方周末或行业媒体）的深度解读、数据核验或基层落地反馈报道，\n` +
    `直接给我「媒体名 + 标题 + 原始直达 URL + 2 句核心增量观点」，不要编造链接，方便我直接贴入 Citeline 补证入库。`;
  await navigator.clipboard.writeText(prompt);
  showToast("已复制联网补搜提示词，直接发给网页版 AI 即可");
}

function renderBriefs(briefs) {
  $("briefs-count").textContent = `${briefs.length} 份`;
  const box = $("briefs-list");
  box.innerHTML = "";
  if (!briefs.length) {
    box.innerHTML = `<div class="muted">尚未生成核查简报。</div>`;
    return;
  }
  for (const b of briefs) {
    const card = document.createElement("div");
    card.className = "brief-card";
    const inqHtml = (b.deep_inquiries || []).length
      ? `<div style="margin-top:8px;"><strong>三问深挖：</strong>${b.deep_inquiries
          .map((q) => `<span class="badge ${q.status === "covered" ? "ok" : "warn"}">${escapeHtml(q.axis)}: ${escapeHtml(q.status)}</span>`)
          .join(" ")}</div>`
      : "";
    const claimsHtml = (b.claims || [])
      .slice(0, 6)
      .map((c) => `<li><span class="mono muted">[${escapeHtml(c.depth_level)}]</span> ${escapeHtml(c.statement)}</li>`)
      .join("");
    card.innerHTML = `
      <div class="brief-head">
        <div>
          <strong>${escapeHtml(b.title)}</strong>
          <span class="mono muted">(${escapeHtml(b.filename)})</span>
        </div>
        <div class="inline-actions">
          <span class="badge ok">${b.claim_count} 条事实</span>
          ${b.data_card_count ? `<span class="badge">${b.data_card_count} 张图表</span>` : ""}
          <button class="btn btn-outline btn-sm btn-raw-brief">查看 JSON</button>
        </div>
      </div>
      <ul class="claim-list">${claimsHtml}</ul>
      ${inqHtml}
    `;
    card.querySelector(".btn-raw-brief").addEventListener("click", () => openRawBriefModal(b.filename));
    box.appendChild(card);
  }
}

function formatScoreNum(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return "0";
  return Math.abs(n - Math.round(n)) < 0.05 ? String(Math.round(n)) : n.toFixed(1);
}

function renderScriptEval(ev) {
  const box = $("script-eval-bar");
  if (!box) return;
  if (!ev || typeof ev.total_score !== "number") {
    box.className = "script-eval-bar hidden";
    box.innerHTML = "";
    return;
  }

  const total = Number(ev.total_score);
  const tier = total >= 82 ? "ok" : total >= 65 ? "warn" : "bad";
  const grade = ev.grade ? ` (${escapeHtml(ev.grade)})` : "";
  const dimsHtml = (ev.dimensions || [])
    .map((d) => {
      const ratio = d.max_score > 0 ? d.score / d.max_score : 1;
      const dTier = ratio >= 0.85 ? "ok" : ratio >= 0.7 ? "warn" : "bad";
      const tip = (d.issues || []).length ? ` title="${escapeHtml(d.issues.join("；"))}"` : "";
      return `<span class="eval-dim-pill ${dTier}"${tip}>${escapeHtml(d.name || d.key)} ${formatScoreNum(d.score)}/${formatScoreNum(d.max_score)}</span>`;
    })
    .join("");

  const topIssues = ev.top_issues || [];
  const topicIssues = (ev.topics || []).filter((t) => (t.issues || []).length > 0);
  let detailsHtml = "";
  if (topIssues.length || topicIssues.length) {
    const topListHtml = topIssues.length
      ? `<ul class="eval-issue-list">${topIssues.map((iss) => `<li>${escapeHtml(iss)}</li>`).join("")}</ul>`
      : "";
    const topicsHtml = topicIssues
      .map(
        (t) =>
          `<div class="eval-topic-block">` +
          `<div class="eval-topic-title">${escapeHtml(t.title || t.topic_id)} <span class="mono muted">(${formatScoreNum(t.score)}分)</span></div>` +
          `<ul class="eval-issue-list">${(t.issues || []).map((iss) => `<li>${escapeHtml(iss)}</li>`).join("")}</ul>` +
          `</div>`
      )
      .join("");
    const countLabel = [
      topIssues.length ? `${topIssues.length} 条要点` : "",
      topicIssues.length ? `${topicIssues.length} 条分题` : "",
    ]
      .filter(Boolean)
      .join(" · ");
    detailsHtml =
      `<details class="eval-details">` +
      `<summary>查看待优化问题（${countLabel}）</summary>` +
      `${topListHtml}${topicsHtml}` +
      `</details>`;
  }

  box.className = `script-eval-bar ${tier}`;
  box.innerHTML = `
    <div class="eval-head">
      <span class="eval-score-badge ${tier}">文稿专业评分 ${formatScoreNum(total)}/100${grade}</span>
      ${ev.summary ? `<span class="eval-summary-inline">${escapeHtml(ev.summary)}</span>` : ""}
    </div>
    ${dimsHtml ? `<div class="eval-dims">${dimsHtml}</div>` : ""}
    ${detailsHtml}
  `;
}

function renderVoEditor(vo) {
  $("vo-editor").value = vo.text || "";
  const badge = $("vo-warn-badge");
  badge.className = "badge";
  if (!vo.exists) {
    badge.textContent = "未生成";
  } else if (vo.long_line_count > 0) {
    badge.textContent = `超长句 ${vo.long_line_count} 行 (>56字)`;
    badge.classList.add("bad");
  } else {
    badge.textContent = `已就绪 · ${(vo.lines || []).length} 行`;
    badge.classList.add("ok");
  }
  const longBox = $("vo-long-list");
  const longs = (vo.lines || []).filter((l) => l.too_long);
  longBox.innerHTML = longs.length
    ? `超 56 字预警：` + longs.map((l) => `第 ${l.line_no} 行（${l.char_len}字）`).join("、")
    : "";
}

function renderCards(cards) {
  $("cards-count").textContent = `${cards.length} 张`;
  const rb = state.episodeDetail?.review_board_rel || "";
  const rbLink = $("link-review-board");
  if (rb) {
    rbLink.href = `/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/media/${rb}`;
    rbLink.classList.remove("hidden");
  } else {
    rbLink.classList.add("hidden");
  }

  const box = $("cards-grid");
  box.innerHTML = "";
  if (!cards.length) {
    box.innerHTML = `<div class="muted">尚未抓取证据卡，点击上方「闸门 2：抓取证据卡与审片板」。</div>`;
    return;
  }
  for (const c of cards) {
    const div = document.createElement("div");
    div.className = "evidence-card";
    const imgUrl = `/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/media/${c.relpath}?t=${c.mtime}`;
    div.innerHTML = `
      <img src="${imgUrl}" alt="${escapeHtml(c.filename)}" loading="lazy" />
      <div class="evidence-card-foot">
        <span class="mono" title="${escapeHtml(c.filename)}">${escapeHtml(c.filename.slice(0, 22))}</span>
        <label class="btn btn-outline btn-sm" style="cursor:pointer;">
          换图<input type="file" accept="image/png" class="hidden" />
        </label>
      </div>
    `;
    const fileInput = div.querySelector("input[type=file]");
    fileInput.addEventListener("change", () => {
      if (fileInput.files && fileInput.files[0]) uploadCardReplacement(c.filename, fileInput.files[0]);
    });
    div.addEventListener("dragover", (e) => { e.preventDefault(); div.classList.add("drag-over"); });
    div.addEventListener("dragleave", () => div.classList.remove("drag-over"));
    div.addEventListener("drop", (e) => {
      e.preventDefault();
      div.classList.remove("drag-over");
      const f = e.dataTransfer?.files?.[0];
      if (f) uploadCardReplacement(c.filename, f);
    });
    box.appendChild(div);
  }
}

async function uploadCardReplacement(filename, file) {
  const fd = new FormData();
  fd.append("file", file);
  try {
    await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/cards/${encodeURIComponent(filename)}`, {
      method: "POST",
      body: fd,
    });
    showToast(`已替换 ${filename}，可前往第 4 步点「热重渲」`);
    await selectEpisode(state.currentEpisodeId);
  } catch (err) {
    showToast(`替换失败：${err.message}`);
  }
}

function renderPublish(detail) {
  const rerenderBtn = $("btn-rerender");
  const canRerender = Boolean(detail.has_manifest || (detail.mp4s && detail.mp4s.length));
  rerenderBtn.disabled = !canRerender;
  rerenderBtn.title = canRerender
    ? "仅替换了证据卡 PNG 后，跳过 TTS 配音快速重压视频"
    : "请先点击左侧「闸门 3：全量配音渲染 + 封面」完成首次出片";
  const jyBtn = $("btn-export-jianying");
  if (jyBtn) {
    jyBtn.disabled = !canRerender;
    jyBtn.title = canRerender
      ? "一键导出多轨解耦剪映草稿（每张证据卡/字幕/头像/音效独立可拖）"
      : "请先完成闸门 3 渲染后再导出剪映草稿";
  }

  const vBox = $("video-preview-wrap");
  if (detail.mp4s && detail.mp4s.length) {
    const url = `/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/media/${detail.mp4s[0]}?t=${Date.now()}`;
    vBox.innerHTML = `<video controls preload="metadata" src="${url}"></video>`;
  } else {
    vBox.innerHTML = `<div class="muted">尚未渲染出 MP4 成片</div>`;
  }

  const cBox = $("cover-preview-wrap");
  if (detail.covers && detail.covers.length) {
    const curl = `/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/media/${detail.covers[0]}?t=${Date.now()}`;
    cBox.innerHTML = `<div class="muted" style="margin-bottom:4px;">封面预览</div><img src="${curl}" alt="cover" />`;
  } else {
    cBox.innerHTML = "";
  }

  $("pub-desc-text").value = detail.publish_pack?.description || "";
  $("pub-audit-text").textContent = detail.publish_pack?.sources_audit || "暂无信源审计清单";
}

function attachJobStream(job) {
  if (state.eventSource) {
    state.eventSource.close();
    state.eventSource = null;
  }
  state.activeJobId = job.job_id;
  state.lastJobId = job.job_id;

  const drawer = $("log-drawer");
  drawer.classList.add("open");
  $("log-body").textContent = "";
  $("job-dot").className = "dot running";
  $("job-title").textContent = `正在执行：${job.title}`;
  $("job-meta").textContent = job.job_id;
  $("btn-cancel-job").classList.remove("hidden");

  const es = new EventSource(`/api/jobs/${encodeURIComponent(job.job_id)}/stream`);
  state.eventSource = es;
  es.onmessage = (ev) => {
    try {
      const { line } = JSON.parse(ev.data);
      const body = $("log-body");
      body.textContent += line + "\n";
      body.scrollTop = body.scrollHeight;
    } catch {}
  };
  es.addEventListener("done", async (ev) => {
    es.close();
    state.eventSource = null;
    state.activeJobId = null;
    $("btn-cancel-job").classList.add("hidden");
    let finalJob = job;
    try { finalJob = JSON.parse(ev.data); } catch {}
    const ok = finalJob.status === "succeeded";
    $("job-dot").className = `dot ${ok ? "ok" : "bad"}`;
    $("job-title").textContent = `${ok ? "已完成" : "执行结束（" + finalJob.status + "）"}：${finalJob.title}`;
    showToast(ok ? `任务完成：${finalJob.title}` : `任务未成功（${finalJob.status}），可点右下角复制报错`);
    await refreshStatus();
    if (state.currentEpisodeId) {
      await loadEpisodes(state.currentEpisodeId);
    }
  });
  es.onerror = () => {
    // Allow browser auto-reconnect while running
  };
}

function switchStep(step) {
  document.querySelectorAll(".step-tab").forEach((b) => b.classList.toggle("active", b.dataset.step === step));
  document.querySelectorAll(".step-panel").forEach((p) => p.classList.toggle("active", p.id === `panel-${step}`));
}

async function openRawBriefModal(filename) {
  const data = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/briefs/${encodeURIComponent(filename)}`);
  openBridgeModal({
    title: `原始核查文件：${filename}`,
    desc: "只读视图（用于深度轨核查逃生舱或复制给网页版 AI 排查）。",
    text: JSON.stringify(data, null, 2),
    readonly: true,
    showCopy: true,
    showImport: false,
  });
}

function openBridgeModal({ title, desc, text, readonly, showCopy, showImport }) {
  $("bridge-title").textContent = title;
  $("bridge-desc").textContent = desc;
  const ta = $("bridge-textarea");
  ta.value = text || "";
  ta.readOnly = Boolean(readonly);
  $("btn-bridge-copy").classList.toggle("hidden", !showCopy);
  $("btn-bridge-import").classList.toggle("hidden", !showImport);
  $("modal-bridge").classList.remove("hidden");
}

function wireEvents() {
  document.querySelectorAll(".step-tab").forEach((b) => b.addEventListener("click", () => switchStep(b.dataset.step)));
  document.querySelectorAll("[data-close]").forEach((b) =>
    b.addEventListener("click", () => $(b.dataset.close).classList.add("hidden"))
  );

  $("btn-refresh-status").addEventListener("click", refreshStatus);
  $("btn-up").addEventListener("click", async () => {
    try {
      const job = await api("/api/services/up", { method: "POST" });
      attachJobStream(job);
    } catch (err) { showToast(err.message); }
  });

  $("btn-new-episode").addEventListener("click", () => {
    $("new-ep-id").value = "";
    $("new-ep-title").value = "";
    $("modal-new-ep").classList.remove("hidden");
  });

  $("btn-confirm-new-ep").addEventListener("click", async () => {
    try {
      const res = await api("/api/episodes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          episode_id: $("new-ep-id").value.trim(),
          title: $("new-ep-title").value.trim(),
          track: $("new-ep-track").value,
        }),
      });
      $("modal-new-ep").classList.add("hidden");
      await loadEpisodes(res.meta.episode_id);
      showToast(`已创建期次 ${res.meta.episode_id}`);
    } catch (err) { showToast(err.message); }
  });

  $("btn-reload-ep").addEventListener("click", () => state.currentEpisodeId && selectEpisode(state.currentEpisodeId));
  $("btn-open-folder").addEventListener("click", async () => {
    if (!state.currentEpisodeId) return;
    try {
      await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/open-folder`, { method: "POST" });
    } catch (err) { showToast(err.message); }
  });

  $("btn-run-shortlist").addEventListener("click", async () => {
    try {
      const job = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/shortlist`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          collect: $("sl-collect").checked,
          llm_judge: $("sl-judge").checked,
          synthesize: $("sl-synth").checked,
          top_k: Number($("sl-topk").value) || 8,
          model: getSelectedModel(),
          extra_args: $("sl-extra-args").value,
        }),
      });
      attachJobStream(job);
    } catch (err) { showToast(err.message); }
  });

  $("btn-ref-ai-pick").addEventListener("click", () => {
    const md = state.shortlist?.markdown || "";
    if (!md) return showToast("请先运行采集与选品生成 shortlist.md");
    const basePrompt =
      state.shortlist?.reference_pick_prompt ||
      state.status?.reference_pick_prompt ||
      "这是本期《引线简报》（对标《参考信息》风格，5–7 条跨题材新闻拼盘，默认推荐 6 条）生成的 shortlist.md。\n" +
        "请帮我从中挑出 **5–7 条（默认推荐 6 条）** 最值得做成一期 7–10 分钟快节奏新闻拼盘的组合：\n" +
        "1. 优先选有明确制度/规则变化、宏观数据反差、跨国科技博弈或公共公平争议的新闻，剔除例行会议与日常央行逆回购；\n" +
        "2. 5–7 条之间尽量覆盖多元《参考信息》题材桶（国际与跨国科技 / 民生政策 / 宏观产业 / 制度张力 / 司法问责 / 社会切面）；\n" +
        "3. 严禁合并成深度大议题，保持 5–7 条独立短评拼盘结构；\n" +
        "4. 输出：5–7 条编号（默认 6 条）+ 建议口播标题 + 所属题材桶 + 一句话入选理由 + 每条核查建议关键词。";
    const prompt = `${basePrompt}\n\n${md}`;
    openBridgeModal({
      title: "借力网页版 AI：《参考信息》5–7 条跨题材拼盘选品参谋",
      desc: "点击「一键复制全部」发给网页版 AI；看完它的 5–7 条推荐（默认推荐 6 条）后，回到本页直接勾选对应卡片即可进入核查。",
      text: prompt,
      readonly: true,
      showCopy: true,
      showImport: false,
    });
  });

  $("btn-synth-export").addEventListener("click", async () => {
    try {
      const res = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/synth-export`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reuse_existing: true, model: getSelectedModel() }),
      });
      if (res.ready) {
        openBridgeModal({
          title: "借力网页版 AI：Stage 3 跨条深度综合",
          desc: "点击「一键复制全部」，直接发给已加载 WEB_AI_CONTEXT.md 的网页版 AI；拿到 JSON 后点「导入网页 AI 提案 JSON」。",
          text: `${res.prompt}\n\n\`\`\`json\n${res.pack_json}\n\`\`\``,
          readonly: true,
          showCopy: true,
          showImport: false,
        });
      } else if (res.job) {
        attachJobStream(res.job);
      }
    } catch (err) { showToast(err.message); }
  });

  $("btn-synth-import-open").addEventListener("click", () => {
    openBridgeModal({
      title: "导入网页版 AI 返回的深度提案 JSON",
      desc: "把网页版 AI 输出的 JSON 数组（或包含 proposals 键的 JSON 对象）粘贴到下方，点击导入即可渲染到选品单。",
      text: "",
      readonly: false,
      showCopy: false,
      showImport: true,
    });
  });

  $("btn-bridge-copy").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("bridge-textarea").value);
    showToast("已复制到剪贴板");
  });

  $("btn-bridge-import").addEventListener("click", async () => {
    try {
      const job = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/synth-import`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ proposals_json: $("bridge-textarea").value }),
      });
      $("modal-bridge").classList.add("hidden");
      attachJobStream(job);
    } catch (err) { showToast(err.message); }
  });

  $("btn-go-investigate").addEventListener("click", () => switchStep("investigate"));
  $("btn-confirm-topics")?.addEventListener("click", confirmTopicsAndSave);
  $("btn-copy-handoff")?.addEventListener("click", async () => {
    const cmd = ($("handoff-cmd-preview")?.textContent || "").trim();
    if (!cmd) return showToast("尚未生成交接口令，请先点击「确认选题并保存」");
    try {
      await navigator.clipboard.writeText(cmd);
      showToast(`已复制：${cmd}`);
    } catch {
      showToast("复制失败，请手动选中口令复制");
    }
  });
  $("btn-toggle-legacy-tabs")?.addEventListener("click", () => {
    const btn = $("btn-toggle-legacy-tabs");
    const legacyTabs = document.querySelectorAll(".step-tab.legacy-tab");
    const shouldShow = [...legacyTabs].some((el) => el.classList.contains("hidden"));
    legacyTabs.forEach((el) => el.classList.toggle("hidden", !shouldShow));
    if (btn) btn.textContent = shouldShow ? "隐藏其他旧步骤" : "展开其他旧步骤";
  });
  $("btn-add-manual-topic").addEventListener("click", () => {
    state.selectedTopics.push({ title: "", keyword: "" });
    renderTopicQueue();
    updateSelectedCount();
  });

  $("btn-run-investigate").addEventListener("click", async () => {
    const valid = state.selectedTopics
      .filter((t) => (t.title || "").trim())
      .map((t) => {
        if (t.urls && t.urls.length) return t;
        const rich = findCardDataByTitle(t.title);
        const urls = rich ? (rich.links || []).map((l) => l && l.url).filter(Boolean) : [];
        return { ...t, urls };
      });
    if (!valid.length) return showToast("请先至少勾选或填写 1 条选题");
    try {
      const job = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/investigate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          topics: valid,
          web_supplement: $("inv-web-sup").checked,
          max_items: Number($("inv-max-items").value) || 5,
          model: getSelectedModel(),
          extra_args: $("inv-extra-args").value,
        }),
      });
      attachJobStream(job);
    } catch (err) { showToast(err.message); }
  });

  $("btn-toggle-new-topic-reach")?.addEventListener("click", () => {
    const bar = $("new-topic-reach-bar");
    if (!bar) return;
    const opening = bar.classList.contains("hidden");
    bar.classList.toggle("hidden", !opening);
    if (opening) $("reach-new-topic-url")?.focus();
  });

  const submitNewTopicFromUrl = async () => {
    const input = $("reach-new-topic-url");
    const btn = $("btn-reach-new-topic");
    const url = (input?.value || "").trim();
    if (!url) return showToast("请先粘贴完整链接");
    if (btn) btn.disabled = true;
    try {
      await syncSelectedTopicsToServer();
      const res = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/reach-ingest`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url,
          create_new_topic: true,
          auto_reinvestigate: true,
          model: getSelectedModel(),
          max_items: Number($("inv-max-items").value) || 5,
        }),
      });
      if (res.item) {
        state.ingestedUrlMeta[url] = res.item;
        if (res.item.url) state.ingestedUrlMeta[res.item.url] = res.item;
      }
      if (Array.isArray(res.selected_topics)) {
        state.selectedTopics = res.selected_topics;
      }
      if (input) input.value = "";
      $("new-topic-reach-bar")?.classList.add("hidden");
      renderTopicQueue();
      updateSelectedCount();
      const fetchedTitle = res.item?.title || res.item?.source_name || "外部链接";
      const chars = res.item?.char_count || 0;
      showToast(`已抓取「${fetchedTitle.slice(0, 24)}」（${chars} 字）并新增选题开始核查`);
      if (res.job) attachJobStream(res.job);
    } catch (err) {
      showToast(err.message);
    } finally {
      if (btn) btn.disabled = false;
    }
  };
  $("btn-reach-new-topic")?.addEventListener("click", submitNewTopicFromUrl);
  $("reach-new-topic-url")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") submitNewTopicFromUrl();
  });

  const triggerProduce = async (stage) => {
    const mc = Number($("prod-max-claims").value);
    try {
      const job = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/produce`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          stage,
          cover: $("pub-cover").checked,
          prefer_snapshot: $("prod-prefer-snap").checked,
          polish_llm: $("prod-polish").checked,
          allow_archive_topic: $("prod-allow-archive").checked,
          allow_ugc_sources: $("prod-allow-ugc").checked,
          max_claims: mc > 0 ? mc : null,
          profile: $("prod-profile").value || "",
          use_host_avatar: $("prod-host-avatar").checked,
          cover_line1: $("pub-cover-l1").value || "",
          cover_line2: $("pub-cover-l2").value || "",
          model: getSelectedModel(),
          extra_args: $("prod-extra-args").value,
        }),
      });
      attachJobStream(job);
    } catch (err) { showToast(err.message); }
  };

  $("btn-produce-script").addEventListener("click", () => triggerProduce("script"));
  $("btn-produce-review").addEventListener("click", () => triggerProduce("review"));
  $("btn-produce-all").addEventListener("click", () => triggerProduce("all"));

  $("btn-save-vo").addEventListener("click", async () => {
    try {
      const vo = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/script`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: $("vo-editor").value }),
      });
      renderVoEditor(vo);
      if ("script_eval" in vo) {
        if (state.episodeDetail) state.episodeDetail.script_eval = vo.script_eval;
        renderScriptEval(vo.script_eval || null);
      }
      showToast("vo_lines.txt 已保存");
    } catch (err) { showToast(err.message); }
  });

  $("btn-copy-vo-ai").addEventListener("click", async () => {
    try {
      const res = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/polish-bundle`);
      await navigator.clipboard.writeText(res.bundle);
      showToast(`已一键复制完整润色包（含 ${res.issues_count} 项待优化问题 + ${res.briefs_count} 份核查事实 + 原稿），可直接发给网页 AI`);
    } catch (err) {
      showToast(err.message);
    }
  });

  $("btn-rerender").addEventListener("click", async () => {
    try {
      const job = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/rerender`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fps: 30 }),
      });
      attachJobStream(job);
    } catch (err) { showToast(err.message); }
  });

  const exportJyBtn = $("btn-export-jianying");
  if (exportJyBtn) {
    exportJyBtn.addEventListener("click", async () => {
      exportJyBtn.disabled = true;
      const oldText = exportJyBtn.textContent;
      exportJyBtn.textContent = "导出草稿中...";
      try {
        const res = await api(`/api/episodes/${encodeURIComponent(state.currentEpisodeId)}/export-jianying`, {
          method: "POST",
        });
        const t = res.tracks || {};
        showToast(`已导出剪映草稿「${res.draft_name}」（${t.evidence_card_clips || 0}张卡 / ${t.subtitle_clips || 0}条字幕），打开剪映即可编辑`);
      } catch (err) {
        showToast(err.message);
      } finally {
        exportJyBtn.disabled = false;
        exportJyBtn.textContent = oldText;
      }
    });
  }

  $("btn-copy-desc").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("pub-desc-text").value);
    showToast("已复制 B 站简介与时间戳");
  });
  $("btn-copy-audit").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("pub-audit-text").textContent);
    showToast("已复制信源审计清单");
  });

  $("log-drawer-toggle").addEventListener("click", () => $("log-drawer").classList.toggle("open"));
  $("btn-toggle-log").addEventListener("click", () => $("log-drawer").classList.toggle("open"));
  $("btn-cancel-job").addEventListener("click", async () => {
    if (!state.activeJobId) return;
    await api(`/api/jobs/${encodeURIComponent(state.activeJobId)}/cancel`, { method: "POST" });
    showToast("已发送停止信号");
  });
  $("btn-copy-error").addEventListener("click", async () => {
    const jid = state.activeJobId || state.lastJobId;
    if (!jid) return showToast("当前还没有任务日志");
    const res = await api(`/api/jobs/${encodeURIComponent(jid)}/error-bundle`);
    await navigator.clipboard.writeText(res.bundle);
    showToast("已复制报错诊断包，可直接粘贴给网页版 AI");
  });

  // 3-tier shortlist collapsible raw-items lazy loader & filter
  const tierRawBox = $("tier-raw-box");
  if (tierRawBox) {
    tierRawBox.addEventListener("toggle", () => {
      if (tierRawBox.open && !rawTierState.loaded) {
        loadRawTierItems(true).catch((err) => showToast(err.message));
      }
    });
  }
  const triggerRawSearch = () => loadRawTierItems(true).catch((err) => showToast(err.message));
  $("btn-raw-search")?.addEventListener("click", triggerRawSearch);
  $("raw-filter-source")?.addEventListener("change", triggerRawSearch);
  $("raw-filter-days")?.addEventListener("change", triggerRawSearch);
  $("raw-filter-q")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") triggerRawSearch();
  });
  $("btn-raw-more")?.addEventListener("click", () => {
    loadRawTierItems(false).catch((err) => showToast(err.message));
  });
}

async function init() {
  wireEvents();
  await Promise.all([refreshStatus(), loadEpisodes()]);
}

init();
