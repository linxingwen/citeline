# 口播配音、毫秒级字幕对齐与广播音画同步实战指南

> 本文档提炼自 Citeline 视频生产流水线（`03_produce`）的真实踩坑与定型方案，面向需要在其他项目中复现**高自然度中文口播配音 + 毫秒级精准字幕 + 广播级音画同步**的开发者与 AI Agent。

---

## 一、端到端技术栈与数据流

```mermaid
flowchart LR
  A["结构化分镜<br/>完整自然句 (tts_group)"] --> B["口播文本预处理<br/>年份汉字化 · 防吞字 · 缩写映射"]
  B --> C["OmniVoice GPU TTS<br/>锁定 .pt 声纹 + 单句增量缓存"]
  C --> D["voiceover_raw.wav<br/>+ timeline.json (组级起止)"]
  A --> E["呼吸短句字幕切分<br/>防词中截断 · 防孤立右引号"]
  D --> F["Faster-Whisper 精对齐<br/>wave+numpy 直解 16kHz<br/>+ 120ms 广电提前量"]
  E --> F
  F --> G["广播音效混音<br/>片头音 + 跨章翻纸音"]
  G --> H["1080p30 NVENC 渲染<br/>整句视觉原子性 (0 半句切卡)"]
```

| 层级 | 选型 | 关键参数 / 设计要点 |
| :--- | :--- | :--- |
| **本地 GPU 语音合成** | **OmniVoice**（独立虚拟环境隔离） | 锁定 `.pt` 固定声纹；快讯读报 `speed=0.84`、`pause_ms=260`；目标语速 `240–300` 字/分 |
| **增量缓存** | 单句级 MD5 缓存（`tts_cache/`） | 键 = `hash(spoken_text + voice + speed)`；微调单句仅重算 ~2s，毫秒级无损拼接整轨 WAV |
| **字幕时间轴对齐** | **Faster-Whisper**（`cuda`/`float16` + `base`） | 标准库 `wave` + `numpy` 直接解码 16kHz PCM 绕过 PyAV 兼容坑；施加 **`lead_sec=0.12`** 提前量 |
| **广播音效合成** | `numpy` 纯程序化 PCM 混音 | 片头 `C5+G5` 双音提示 + 跨章翻纸声（换章前 `0.14s` 触发），无需外部版权音效包 |
| **视频封装** | `ffmpeg` (`h264_nvenc` / 自动回退 `libx264`) | `stderr` 重定向到文件防 Windows 管道死锁 |

---

## 二、中文口播文本预处理（解决 TTS 吞字、机械感与误读）

在把文稿喂给 TTS 之前，必须做一层确定性清洗（保留「显示字幕 `display_text`」与「朗读文本 `spoken_text`」双轨分离）：

1. **四位年份汉字化**：
   - 将 `2026年`、`1999年` 在 `spoken_text` 中转为 `二零二六年`、`一九九九年`，防止 TTS 读成“两千零二十六年”。
2. **量词后紧接数字补轻停顿（防吞字）**：
   - 正则匹配量词后紧接数字日期/数量（如 `362只7日`、`20余名12日`），自动补逗号变成 `362只，7日`，避免 TTS 把两组数字粘连误读。
3. **英文缩写与专业词读音映射**：
   - 对中文 TTS 容易吞音或误读的缩写做显式映射：如 `PDF` → `P D F`、`TNT` → `梯恩梯`、`100Wh` → `100瓦时`、`CAR-T` 按实测调整空格或音译。
4. **句首短过渡词向前合并**：
   - `≤5` 字的过渡短语（如“好的”“随后”“接着”）严禁单独成条闪现，自动并入下一子句。
5. **自然呼吸字幕切分守卫（`_split_subtitle_clauses`）**：
   - 优先按中文逗号/分号/句号切分；超长子句（`>24` 字）二次切分时必须遵守 **3 条铁律**：
     1. 严禁在连续 ASCII 字母/数字中间切开（防止把 `2026`、`CAR-T` 劈成两半）；
     2. 严禁在闭合标点前切开（`if part[i] in "》”’）】」』": continue`，彻底杜绝 `》征求意见稿` 这种孤立右书名号挂在下一行开头）；
     3. 维护高频二字词保护表（`存在`、`针对`、`反对`、`并购`、`但是` 等），严禁因关键字规则（如 `在`、`对`、`并`）把完整词劈开。

---

## 三、双轨合成：整句喂 TTS + 单句级增量缓存

### 为什么绝不能按“10 字短字幕”逐句合成？
如果把每条 8–15 字的短字幕分别喂给 TTS 再拼接，每一小句结尾都会出现句号式降调和固定静音，听起来像机器人报菜名。

### 正确做法：`tts_group` 整句合并 + 子句拆分
1. **合成端（TTS）**：把同一完整自然句（通常 25–56 字，以句号收尾）合并为 **1 个 `tts_group`**，一口气合成一段自然连贯的音频，保留真实语流起伏与逗号轻换气。
2. **展示端（字幕）**：同一 `tts_group` 对应 2–5 条单行短字幕（每行 ≤24 字），共用该组的 `[group_start, group_end]` 时间边界，再由下一节的 Faster-Whisper 精切组内每条子句的精确起止点。
3. **声纹锁定**：必须使用预先提取好的固定 `.pt` 声纹文件（如 `female_news_low`），**严禁整期逐句用自然语言 `--instruct` 抽卡**（会导致每句音色、情绪和语速剧烈漂移）。
4. **单句级缓存**：每组自然句按 `md5(spoken_text + voice + speed)` 缓存为独立 WAV；人工修改某一句文稿后重跑，仅耗时 ~2 秒重算修改句，其余全走缓存毫秒级拼接。
5. **自动语速审计**：合成后计算 `wpm = total_chinese_chars / (duration_sec / 60)`，快讯新闻类锁定 `240–300` 字/分，深度评述类锁定 `205–270` 字/分。

---

## 四、Faster-Whisper 毫秒级字幕精对齐（含 3 个核心避坑）

仅靠字符数比例把一个 10 秒整句拆回 4 条字幕，遇到数字、停顿或语速变化时很容易产生 **0.3–0.6 秒的肉眼可见滞后**。引入本地 GPU `Faster-Whisper`（`base` 模型，6 分钟音频仅耗时 ~20 秒）即可将误差压缩到毫秒级。

### 避坑 1：绕过 PyAV 19.x 兼容崩溃（直接 `wave + numpy` 解码）
新版 `av (PyAV 19.1+)` 会导致 `faster-whisper` 内部调用 `av.open(..., metadata_errors=...)` 直接抛 `TypeError`。
**解法**：用 Python 标准库 `wave` + `numpy` 直接读取 PCM WAV 并线性重采样到 16kHz mono `float32`，直接把 `numpy.ndarray` 传给 `model.transcribe(arr, ...)`，零外部解码器依赖：

```python
import wave
import numpy as np
from faster_whisper import WhisperModel

def load_wav_16k_mono(audio_path: str) -> np.ndarray:
    with wave.open(audio_path, "rb") as wf:
        nch, sw, sr = wf.getnchannels(), wf.getsampwidth(), wf.getframerate()
        raw = wf.readframes(wf.getnframes())
    arr = (
        np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if sw == 2
        else np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    )
    if nch > 1:
        arr = arr.reshape(-1, nch).mean(axis=1)
    if sr != 16000 and arr.size > 0:
        new_len = int(round(arr.size * 16000.0 / sr))
        arr = np.interp(
            np.linspace(0.0, arr.size - 1, new_len, dtype=np.float32),
            np.arange(arr.size, dtype=np.float32),
            arr,
        ).astype(np.float32)
    return arr

model = WhisperModel("base", device="cuda", compute_type="float16")
segments, _ = model.transcribe(load_wav_16k_mono("voiceover_raw.wav"), language="zh", word_timestamps=True, vad_filter=False)
```

### 避坑 2：必须施加广电级 120ms 字幕提前量（`lead_sec = 0.12`）
人眼扫视并锁定新一行文字比人耳听清首字慢约 `100–150ms`。如果把切点死压在上一句最后一个字的结束时刻 `prev_end`，观众主观上仍会觉得**“字幕比声音慢半拍”**。

**正确切点公式**：
1. **组内逗号切分**：定位上一子句尾字在 ASR 字符流中的结束时间 `prev_end` 和下一子句首字的开始时间 `next_start`，取：
   ```python
   raw_cut = min(next_start - lead_sec, 0.5 * (prev_end + next_start))
   ```
2. **跨句（新 `tts_group`）开头提前**：利用前后两句之间的自然停顿 `gap = cur_a - prev_b`，在不覆盖上一句的前提下把新句开头前移：
   ```python
   if gap > 0.06:
       updated[idx]["a"] = round(cur_a - min(lead_sec, gap * 0.65), 3)
   ```
3. **严格单调与边界保护**：每条切点钳位在 `[prev_boundary + 0.15, group_end - 0.15]` 内，确保绝不倒挂或越界；若单条子句 ASR 锚点未命中，平滑回退到原始字重比例切点。

### 避坑 3：纯函数返回值解包与优雅降级
- 对齐函数推荐设计为无副作用纯函数，返回 `(new_manifest, stats)`；**调用方务必显式解包 `manifest, stats = align_manifest_subtitles_with_whisper(...)`**，切勿只接单个变量导致静默丢弃新时间轴！
- 用 `try/except ImportError` 包裹，未安装 `faster-whisper` 的机器自动优雅回退到中文逗号权重切分，保证流水线永不中断。

---

## 五、音画节奏与工程护栏

1. **整句视觉原子性（0 半句切卡）**：
   - 画面卡片切换以 `tts_group`（完整自然句）为最小原子单位；除片头第 1 句（`host_center` 2s → 证据卡）和片尾尾句（→ `host_center`）外，**严禁在同一完整句中间切图**，所有切镜 100% 落在句号停顿处。
2. **程序化广播音效混音（零版权风险）**：
   - 保持原始人声轨 `voiceover_raw.wav` 纯净（供 Faster-Whisper 对齐和外部多轨剪辑导出）；
   - 另生成混音轨 `voiceover_mixed.wav` 喂给视频渲染器：在 `0.0s` 叠加 `C5(523.25Hz)+G5(783.99Hz)` 柔和双音片头，在每个章节切换时间戳的 `t - 0.14s` 处叠加双阶段带通滤波白噪声（模拟清脆翻报声），幅值控制在 `0.14–0.16` 避免压过人声。
3. **FFmpeg Windows 管道防死锁**：
   - Python 通过 `stdin=subprocess.PIPE` 向 `ffmpeg` 连续喂原始 RGB 帧时，**严禁设置未排空的 `stderr=subprocess.PIPE`**（Windows 下 4KB 缓冲区写满后必死锁），必须将 `stderr` 重定向到磁盘日志文件或 `subprocess.DEVNULL`。
4. **环境隔离**：
   - TTS 推理依赖（PyTorch/OmniVoice）与字幕对齐依赖（`faster-whisper`）分别通过独立项目 `.venv` 或环境变量注入 Python 路径，严禁污染全局 `base` 环境。

---

## 六、参考源码入口（Citeline 仓库内）

- 文本规范化、双轨分句与增量 TTS 合成：`src/citeline/produce/scriptwriter.py`
- Faster-Whisper PCM 直解与 120ms 广电精对齐：`src/citeline/produce/subtitle_align.py`
- 程序化片头音与跨章翻纸音效混音：`src/citeline/produce/audio_sfx.py`
- CLI 串联与 NVENC 渲染：`src/citeline/cli.py` / `src/citeline/produce/renderer.py`
