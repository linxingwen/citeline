---
trigger: glob
globs: "**/src/citeline/**/*.py, **/tests/**/*.py"
description: "Citeline Python media/AI pipeline invariants, Qwen3-TTS/FFmpeg audio guardrails, Fail Loud contract rules, and regression testing constraints."
---

# Citeline Python 工程与媒体管线硬不变量

> 本文件仅在读写 `src/citeline/**/*.py` 或 `tests/**/*.py` 时自动加载；6 步改造流与物理验收流程见 `.agents/skills/citeline-engineering/SKILL.md`。

## 1. 跨模块契约与 Fail Loud
- **显式校验、严禁静默降级**：跨模块数据契约（`script.lines` vs `vo_lines` 组映射、`chapter_id` 边界、`evidence_item_id` 归属、短卡防闪吸并）发生长度不一致、字段缺失或低重合匹配时，必须显式报错或按唯一真相源（SSOT）显式归并，严禁静默跳过或悄悄回退成空卡/错卡。
- **严禁吞异常与糊弄过测**：禁止用裸 `except Exception: pass` 隐藏故障；禁止为换取测试通过而放宽断言/门禁阈值或写单期特例硬编码分支。
- **向后兼容默认字段**：`ShowProfile`（`profiles.py`）、`script.json`、`manifest.json` 新增字段必须带向后兼容默认值，确保 `docs/script_example.json` 与全部历史只读样本可正常解析。

## 2. Qwen3-TTS-12Hz-1.7B-Base 与音频 DSP 红线
- **ICL ~251 帧总流天花板（12.5 Hz）**：`Qwen3-TTS-12Hz-1.7B-Base` 在 ICL 模式（`x_vector_only_mode=False`）下拼接 `[ref_code + gen_code]`，总帧数在 ~251 帧（约 `20.08s`）附近会触发 EOS 截断（`ref_frames + gen_frames ≈ 251`）。
  - 严禁对长参考音频（`> 6.5s`）在 ICL 模式下追加尾部静音（守住 `qwen3_tts_cli.py` 中 `_ensure_ref_wav_tail_silence` 的 `max_ref_sec_for_pad=6.5` 保护）；
  - 使用长参考音（如 `xiaoxia_p1_ref.wav` 10.93s、`shenqing_serena_ref.wav` 11.63s）或出现长句截尾时，使用 `x_vector_only_mode=True`（`0` ref_code 帧，解除 251 帧挤占）并透传 `top_p`。
- **TTS 缓存键一致性**：向 `TTSBackendConfig` 新增任何影响合成结果的推理参数（如 `x_vector_only`、`top_p`）时，必须同步写入 `make_tts_cache_key`（`tts_backend.py`）并在全部缓存查表点（`produce_cmd.py`、`tts_pipeline.py`）透传，防止静默复用旧截尾缓存或 `high_risk_pronunciation_wavs` 路径失联。
- **ASR 与振幅断崖检测的双重假阴性边界**：`Qwen3-ASR-0.6B` 由 LLM 驱动，会靠语言模型先验脑补被切掉的尾字（导致 `end_ok=true` 假绿）；`detect_tail_cutoff` 仅捕获陡峭振幅断崖，会漏过软 EOS 衰减截尾，且其内部会先剥离尾端人工纯零垫音再测衰减（`shared/audio_utils.py`）。修改 TTS/DSP 后**绝不可仅凭 ASR 全绿或振幅规则通过宣称修好**，必须核对原始 codec 帧数/时长并在真实音频上核听确认。
- **FFmpeg 与尾音保护**：进 FFmpeg `atempo`/EQ 滤镜链前必须预垫尾部静音（`pad_before_studio_af` 300ms）并在后置裁剪保留安全余量（`trim_post_af_padding` ≥120ms）；尾部余弦 fade 必须夹紧在静音区内（余量窄时 ≤12ms），严禁衰减有效元音；`synthesize_voiceover` 拼接 `vo.wav` 末尾保留 `0.85s` 静默缓冲防急刹；向 `ffmpeg` 喂帧严禁使用未排空的 `stderr=subprocess.PIPE`。

## 3. 字幕断句与卡片清洗不变量
- **长引语兜底分行禁劈顿号**：`_split_subtitle_text_safely`（`renderer.py`）在超长直引语内部兜底分行时，**仅允许在 `_SUB_STRONG_PAUSES`（`，；：。！？`）处切分**，严禁纳入 `_SUB_MED_PAUSES` 枚举顿号（`、`）。
- **表格清洗与审计联动**：原始无表头多列统计表行不得直接放行进 `editorial_clipping`（含 `highlight_quote`）或 `context_clean` 文本卡；每修补一条真实废片，必须同步补齐 `visual_audit` 拦截规则与 `tests/` 回归单测。

## 4. 便携性与排障底线
- **零本机绝对路径**：`src/citeline/` 非 docstring 字符串字面量严禁出现本机绝对路径（由 `tests/test_architecture_guards.py` 硬拦截），路径统一走 `.env` 或配置。
- **先查一手源码/官方文档**：排查外部模型、推理框架或第三方库故障时，先核查其官方文档、本地源码或开源社区 Issue，严禁靠猜叠脆弱补丁。
- **外部 Web/API 自动化防假绿**：Playwright `browser.close()` 必须收口于 `try ... finally:`；多接口聚合须先显式校验 `data` 非空再返回结果（严禁全失败时返回默认 truthy 字典误报 `ok=True`）；涉及外部平台提交/拦截改动须用真实抓包或 `--mode draft` 实机验收，不得仅凭 Mock 单测宣称可用。
