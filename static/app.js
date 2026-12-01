(() => {
  const LOSSLESS_VIDEO_AUDIO_CODECS = new Set(["flac", "alac", "pcm_s16le", "pcm_s24le"]);
  const LOSSLESS_AUDIO_FORMATS = new Set(["flac", "alac", "wav", "wv"]);

  const state = {
    initialized: false,
    activeMode: "video", // video | audio | mux
    activeDropZone: null,
    system: null,
    presetsData: null,

    // Video mode state
    selectedFiles: [], // [{ path, name, size_bytes, media, base_dir }]
    activeFileIndex: -1,

    // Audio mode state
    audioFiles: [], // [{ path, name, size_bytes, media, base_dir }]
    activeAudioIndex: -1,

    // Mux mode state
    muxVideo: null, // { path, name, size_bytes, media }
    muxAudios: [], // [{ path, name, size_bytes, language, title, delay_ms, default }]
    muxSubtitles: [], // [{ path, name, size_bytes, language, title, default }]
    muxFormat: "mkv",

    // Shared task queue
    tasks: [],
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg, type = "info") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    $("toastContainer").appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    const i = Math.min(units.length - 1, Math.floor(Math.log(bytes) / Math.log(1024)));
    return `${(bytes / Math.pow(1024, i)).toFixed(i === 0 ? 0 : 2)} ${units[i]}`;
  }

  function formatDuration(sec) {
    if (!sec || sec <= 0) return "00:00";
    const s = Math.floor(sec % 60);
    const m = Math.floor((sec / 60) % 60);
    const h = Math.floor(sec / 3600);
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function getErrorMessage(err) {
    if (!err) return "未知错误";
    if (typeof err === "string") return err;
    return err.message || String(err);
  }

  function fillSelect(id, items, labelKey = "label") {
    const sel = $(id);
    if (!sel) return;
    sel.innerHTML = "";
    for (const item of items) {
      const o = document.createElement("option");
      o.value = item.id;
      o.textContent = item[labelKey];
      sel.appendChild(o);
    }
  }

  function syncOutputDirs(dirPath) {
    if (!dirPath) return;
    $("optOutputDir").value = dirPath;
    $("audOutputDir").value = dirPath;
    $("muxOutputDir").value = dirPath;
  }

  // --- Real-time task event receiver pushed from Python via window.evaluate_js ---
  function handleTaskEvent(msg) {
    if (!msg || !msg.type) return;
    if (msg.type === "snapshot") {
      state.tasks = msg.data || [];
      renderTasks();
    } else if (msg.type === "task_update") {
      const updated = msg.data;
      const idx = state.tasks.findIndex((t) => t.id === updated.id);
      if (idx >= 0) {
        state.tasks[idx] = updated;
      } else {
        state.tasks.unshift(updated);
      }
      renderTasks();
    } else if (msg.type === "task_removed") {
      state.tasks = state.tasks.filter((t) => t.id !== msg.data.id);
      renderTasks();
    }
  }
  window.__onTaskEvent = handleTaskEvent;

  // --- Native Drag-and-Drop Receiver (pushed from Python DOMEventHandler) ---
  function clearDragHighlights() {
    document.querySelectorAll(".drop-zone.drag-over").forEach((el) => {
      el.classList.remove("drag-over");
    });
  }

  async function handleNativeDrop(paths) {
    clearDragHighlights();
    const dropZone = state.activeDropZone;
    state.activeDropZone = null;

    if (!Array.isArray(paths) || paths.length === 0) return;

    const recursive =
      state.activeMode === "audio"
        ? $("chkAudioRecursive").checked
        : $("chkRecursiveScan").checked;

    try {
      const res = await window.pywebview.api.resolve_dropped_paths({
        paths,
        mode: state.activeMode,
        drop_zone: dropZone,
        recursive,
      });

      const videos = res.videos || [];
      const audios = res.audios || [];
      const subtitles = res.subtitles || [];
      const rejected = res.rejected_count || 0;

      // 1. Specific burn-in subtitle drop zone in Video mode
      if (dropZone === "video-subtitle") {
        const textSub = subtitles.find((s) => !s.path.toLowerCase().endsWith(".sup"));
        if (textSub) {
          $("optSubtitlePath").value = textSub.path;
          refreshCommandPreview();
          showToast(`已导入外挂字幕: ${textSub.name}`, "success");
        } else {
          showToast("请拖入 .srt / .ass / .ssa / .vtt 格式字幕文件", "error");
        }
        return;
      }

      // 2. Video Transcode Mode
      if (state.activeMode === "video") {
        let handled = false;
        if (videos.length > 0) {
          addSelectedFiles(videos);
          handled = true;
        }
        if (subtitles.length === 1 && videos.length === 0) {
          const textSub = subtitles.find((s) => !s.path.toLowerCase().endsWith(".sup"));
          if (textSub) {
            $("optSubtitlePath").value = textSub.path;
            refreshCommandPreview();
            showToast(`已自动填入外挂字幕: ${textSub.name}`, "success");
            handled = true;
          }
        }
        if (!handled) {
          showToast("未检测到可导入的视频文件", "error");
        } else if (rejected > 0) {
          showToast(`已忽略 ${rejected} 个不支持的文件`, "info");
        }
        return;
      }

      // 3. Standalone Audio Mode
      if (state.activeMode === "audio") {
        const combined = [...audios, ...videos];
        if (combined.length > 0) {
          addAudioFiles(combined);
        } else {
          showToast("未检测到可压制的音频或视频文件", "error");
        }
        if (rejected > 0) {
          showToast(`已忽略 ${rejected} 个不支持的文件`, "info");
        }
        return;
      }

      // 4. Video Muxing Mode
      if (state.activeMode === "mux") {
        const msgs = [];
        if (dropZone === "mux-video") {
          if (videos.length > 0) {
            await setMuxVideo(videos[0]);
            msgs.push(`主视频: ${videos[0].name}`);
          } else {
            showToast("请拖入视频文件到主视频轨道槽", "error");
            return;
          }
        } else if (dropZone === "mux-audio") {
          const audList = [...audios, ...videos];
          if (audList.length > 0) {
            addMuxAudios(audList);
            msgs.push(`${audList.length} 条音频`);
          } else {
            showToast("请拖入音频文件到音频轨道区", "error");
            return;
          }
        } else if (dropZone === "mux-subtitle") {
          if (subtitles.length > 0) {
            addMuxSubtitles(subtitles);
            msgs.push(`${subtitles.length} 条字幕`);
          } else {
            showToast("请拖入字幕文件到字幕轨道区", "error");
            return;
          }
        } else {
          // Smart auto-classification across the whole Mux workspace
          if (videos.length > 0) {
            await setMuxVideo(videos[0]);
            msgs.push(`主视频`);
          }
          if (audios.length > 0) {
            addMuxAudios(audios);
            msgs.push(`${audios.length} 条音频`);
          }
          if (subtitles.length > 0) {
            addMuxSubtitles(subtitles);
            msgs.push(`${subtitles.length} 条字幕`);
          }
        }

        if (msgs.length > 0) {
          showToast(`已拖入封装素材: ${msgs.join(" · ")}`, "success");
        } else {
          showToast("未检测到可用于封装的视频、音频或字幕文件", "error");
        }
      }
    } catch (err) {
      showToast(`拖放导入失败: ${getErrorMessage(err)}`, "error");
    }
  }
  window.__onNativeDrop = handleNativeDrop;

  // --- Mode Switching ---
  function switchMode(mode) {
    state.activeMode = mode;
    document.querySelectorAll(".mode-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === mode);
    });
    document.querySelectorAll(".workspace-view").forEach((v) => {
      v.classList.toggle("active", v.id === `view-${mode}`);
    });
    if (mode === "video") refreshCommandPreview();
    if (mode === "audio") refreshAudioCommandPreview();
    if (mode === "mux") refreshMuxCommandPreview();
  }

  // --- Init (invoked strictly after pywebviewready) ---
  async function init() {
    if (state.initialized) return;
    state.initialized = true;

    bindEvents();
    try {
      const [sys, presets, taskRes] = await Promise.all([
        window.pywebview.api.get_system_info(),
        window.pywebview.api.get_presets(),
        window.pywebview.api.get_tasks(),
      ]);
      state.system = sys;
      state.presetsData = presets;
      state.tasks = taskRes.tasks || [];

      syncOutputDirs(sys.default_output_dir || "");
      $("maxWorkersSelect").value = String(sys.max_workers || 2);

      renderHardwareInfo(sys.hardware);
      renderPresetsAndOptions(presets);
      renderAudioOptionsAndPresets(presets);
      renderMuxOptions(presets);

      applyPreset(presets.presets[0]);
      applyAudioPreset(presets.audio_presets[3]); // Default FLAC lossless preset
      renderMuxTracks();
      renderTasks();
    } catch (err) {
      showToast(`初始化失败: ${getErrorMessage(err)}`, "error");
    }
  }

  // --- Hardware UI ---
  function renderHardwareInfo(hw) {
    const badge = $("hwBadge");
    const badgeText = $("hwBadgeText");
    const pref = hw.preferred_backend;

    if (pref && pref !== "cpu" && hw.backends[pref]?.available) {
      badge.classList.add("hw-ready");
      badgeText.textContent = `${hw.os} · 硬件加速就绪 (${pref.toUpperCase()})`;
    } else {
      badge.classList.remove("hw-ready");
      badgeText.textContent = `${hw.os} · CPU 软件编码`;
    }

    $("hwSystemSummary").textContent = `${hw.os} (${hw.arch}) · ${hw.ffmpeg_version || "FFmpeg"}`;

    const grid = $("hwCardsGrid");
    grid.innerHTML = "";
    const order = ["videotoolbox", "nvenc", "qsv", "amf"];
    for (const key of order) {
      const b = hw.backends[key];
      if (!b) continue;
      const card = document.createElement("div");
      card.className = `hw-card ${b.available ? "available" : ""}`;
      const encList = Object.entries(b.encoders || {})
        .map(([k, v]) => `${k.toUpperCase()}: ${v}`)
        .join(" / ");
      card.innerHTML = `
        <div class="hw-card-top">
          <strong>${escapeHtml(b.name)}</strong>
          <span class="pill ${b.available ? "green" : ""}">${b.available ? "可用" : "不可用"}</span>
        </div>
        <div class="muted">${escapeHtml(b.description)}</div>
        <div class="muted" style="margin-top:4px;">${escapeHtml(encList || "当前平台/GPU 未检测到可用编码器")}</div>
      `;
      grid.appendChild(card);
    }

    const sel = $("optHwAccel");
    for (const opt of sel.options) {
      if (opt.value in hw.backends) {
        const b = hw.backends[opt.value];
        const tag = b.available ? " [可用]" : " [当前不可用-将回退CPU]";
        opt.textContent = `${b.name}${tag}`;
      }
    }
  }

  // =========================================================================
  // MODE 1: VIDEO TRANSCODE
  // =========================================================================
  function renderPresetsAndOptions(data) {
    fillSelect("optFormat", data.formats);
    fillSelect("optVideoCodec", data.video_codecs);
    fillSelect("optRateControl", data.rate_control_modes);
    fillSelect("optAudioCodec", data.audio_codecs);
    fillSelect("optResolution", data.resolutions);

    const pGrid = $("presetsGrid");
    pGrid.innerHTML = "";
    for (const preset of data.presets) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card";
      btn.dataset.presetId = preset.id;
      btn.innerHTML = `
        <div class="preset-name">${escapeHtml(preset.name)}</div>
        <div class="preset-desc">${escapeHtml(preset.description)}</div>
      `;
      btn.addEventListener("click", () => applyPreset(preset));
      pGrid.appendChild(btn);
    }
  }

  function applyPreset(preset) {
    document.querySelectorAll("#presetsGrid .preset-card").forEach((el) => {
      el.classList.toggle("active", el.dataset.presetId === preset.id);
    });
    const o = preset.options || {};
    if (o.output_format) $("optFormat").value = o.output_format;
    if (o.video_codec) $("optVideoCodec").value = o.video_codec;
    $("optRateControl").value = o.rate_control || "crf";
    if (o.audio_codec) $("optAudioCodec").value = o.audio_codec;
    if (o.audio_bitrate) $("optAudioBitrate").value = o.audio_bitrate;
    if (o.resolution) $("optResolution").value = o.resolution;
    if (o.crf !== undefined) {
      $("optCrf").value = String(o.crf);
      $("crfValueLabel").textContent = String(o.crf);
    }
    $("optVideoBitrate").value = o.video_bitrate || (o.rate_control && o.rate_control !== "crf" ? "4000k" : "");
    if (o.encoder_preset) $("optEncoderPreset").value = o.encoder_preset;
    if (o.hw_accel) $("optHwAccel").value = o.hw_accel;
    $("optFps").value = o.fps ? String(o.fps) : "";

    updateFieldVisibility();
    refreshCommandPreview();
  }

  function updateFieldVisibility() {
    const fmt = $("optFormat").value;
    const rc = $("optRateControl").value;
    const audioCodec = $("optAudioCodec").value;
    const isAudioOnly = ["mp3", "m4a", "wav", "flac"].includes(fmt);
    const isGif = fmt === "gif";
    const isVideo = !isAudioOnly && !isGif;

    document.querySelectorAll(".video-only-field").forEach((el) => {
      el.classList.toggle("hidden", !isVideo);
    });
    document.querySelectorAll(".video-gif-field").forEach((el) => {
      el.classList.toggle("hidden", isAudioOnly);
    });

    // Rate control panel switching
    if (isVideo) {
      const isCrf = rc === "crf";
      $("crfControlBox").classList.toggle("hidden", !isCrf);
      $("bitrateControlBox").classList.toggle("hidden", isCrf);

      if (!isCrf) {
        if (!$("optVideoBitrate").value.trim() && !$("optTargetSizeMb").value.trim()) {
          $("optVideoBitrate").value = "4000k";
        }
        const titles = {
          abr_1pass: "1-pass ABR — 单次平均码率",
          cbr_1pass: "1-pass CBR — 单次恒定码率 (minrate = maxrate = bitrate)",
          abr_2pass: "2-pass ABR — 二次平均码率 (全局统计 + 精准分配)",
        };
        const hints = {
          abr_1pass: "单次编码逼近目标平均码率，速度快且支持硬件加速；也可在「进阶处理」设置目标体积自动反算码率。",
          cbr_1pass: "严格锁定恒定码率并启用 VBV 缓冲约束，适合推流或固定带宽分发场景。",
          abr_2pass: "将依次执行 Pass 1 统计分析与 Pass 2 正式编码（自动使用 CPU 软编），同等码率/体积下画质最优。",
        };
        $("bitrateModeTitle").textContent = titles[rc] || "目标视频码率设置";
        $("bitrateModeHint").textContent = hints[rc] || "";
        $("twoPassNoticeBadge").classList.toggle("hidden", rc !== "abr_2pass");
      }
    }

    // Audio bitrate visibility (hide for lossless, copy, none, gif)
    document.querySelectorAll(".audio-bitrate-field").forEach((el) => {
      const hideBitrate =
        isGif ||
        fmt === "wav" ||
        fmt === "flac" ||
        (isVideo && (["none", "copy"].includes(audioCodec) || LOSSLESS_VIDEO_AUDIO_CODECS.has(audioCodec)));
      el.classList.toggle("hidden", hideBitrate);
    });
  }

  function collectOptions() {
    const rc = $("optRateControl").value;
    return {
      output_format: $("optFormat").value,
      video_codec: $("optVideoCodec").value,
      rate_control: rc,
      hw_accel: $("optHwAccel").value,
      resolution: $("optResolution").value,
      fps: $("optFps").value ? Number($("optFps").value) : null,
      crf: Number($("optCrf").value),
      encoder_preset: $("optEncoderPreset").value,
      audio_codec: $("optAudioCodec").value,
      audio_bitrate: $("optAudioBitrate").value,
      start_time: $("optStartTime").value.trim(),
      end_time: $("optEndTime").value.trim(),
      subtitle_path: $("optSubtitlePath").value.trim(),
      subtitle_stream_index:
        $("optSubtitleStream").value === "" ? null : Number($("optSubtitleStream").value),
      target_size_mb: $("optTargetSizeMb").value ? Number($("optTargetSizeMb").value) : null,
      video_bitrate: rc === "crf" ? "" : $("optVideoBitrate").value.trim(),
      video_maxrate: $("optVideoMaxrate").value.trim(),
      video_bufsize: rc === "crf" ? "" : $("optVideoBufsize").value.trim(),
    };
  }

  let previewTimer = null;
  function refreshCommandPreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      const active = state.selectedFiles[state.activeFileIndex] || state.selectedFiles[0];
      try {
        const res = await window.pywebview.api.preview_command({
          input_path: active ? active.path : null,
          output_dir: $("optOutputDir").value.trim() || null,
          options: collectOptions(),
          media_info: active?.media || null,
        });
        $("cmdPreviewText").textContent = res.command_str;
        const m = res.meta || {};
        const pill = $("resolvedEncoderPill");
        if (m.two_pass) {
          pill.textContent = `2-pass ABR: ${m.resolved_encoder} (CPU)`;
          pill.className = "pill amber";
        } else if (m.is_hardware) {
          pill.textContent = `硬件加速: ${m.resolved_encoder} (${m.resolved_backend})`;
          pill.className = "pill green";
        } else {
          pill.textContent = `编码器: ${m.resolved_encoder || "自动"} (CPU)`;
          pill.className = "pill blue";
        }
      } catch (err) {
        $("cmdPreviewText").textContent = `参数提示: ${getErrorMessage(err)}`;
      }
    }, 150);
  }

  async function pickVideoFiles() {
    try {
      const res = await window.pywebview.api.pick_video_files();
      if (res?.files?.length > 0) addSelectedFiles(res.files);
    } catch (err) {
      showToast(`选择文件失败: ${getErrorMessage(err)}`, "error");
    }
  }

  async function pickBatchDirectory() {
    try {
      const recursive = $("chkRecursiveScan").checked;
      const res = await window.pywebview.api.pick_batch_directory(recursive);
      if (!res || res.cancelled) return;
      if (!res.files || res.files.length === 0) {
        showToast("所选目录下未找到视频文件", "error");
        return;
      }
      addSelectedFiles(res.files, res.directory);
    } catch (err) {
      showToast(`扫描目录失败: ${getErrorMessage(err)}`, "error");
    }
  }

  async function pickOutputDirectory() {
    try {
      const current = $("optOutputDir").value.trim() || null;
      const res = await window.pywebview.api.pick_output_directory(current);
      if (res?.path) {
        syncOutputDirs(res.path);
        refreshCommandPreview();
        refreshAudioCommandPreview();
        refreshMuxCommandPreview();
        showToast(`输出目录已设置为: ${res.path}`, "success");
      }
    } catch (err) {
      showToast(`选择输出目录失败: ${getErrorMessage(err)}`, "error");
    }
  }

  async function pickSubtitleFile() {
    try {
      const res = await window.pywebview.api.pick_subtitle_file();
      if (res?.path) {
        $("optSubtitlePath").value = res.path;
        refreshCommandPreview();
      }
    } catch (err) {
      showToast(`选择字幕失败: ${getErrorMessage(err)}`, "error");
    }
  }

  function addSelectedFiles(files, baseDir = null) {
    const existing = new Set(state.selectedFiles.map((f) => f.path));
    let added = 0;
    for (const f of files) {
      if (!existing.has(f.path)) {
        state.selectedFiles.push({
          path: f.path,
          name: f.name,
          size_bytes: f.size_bytes || 0,
          media: f.media || null,
          base_dir: f.base_dir || baseDir,
        });
        existing.add(f.path);
        added++;
      }
    }
    if (state.activeFileIndex < 0 && state.selectedFiles.length > 0) {
      state.activeFileIndex = 0;
    }
    renderSelectedFiles();
    if (state.activeFileIndex >= 0) inspectFile(state.activeFileIndex);
    refreshCommandPreview();
    if (added > 0) showToast(`已添加 ${added} 个视频文件`, "success");
  }

  function renderSelectedFiles() {
    const list = $("selectedFileList");
    $("selectedCount").textContent = String(state.selectedFiles.length);
    if (state.selectedFiles.length === 0) {
      list.innerHTML = `<li class="empty-hint">尚未添加视频文件（支持直接拖拽文件或文件夹）</li>`;
      $("mediaInspector").classList.add("hidden");
      return;
    }

    list.innerHTML = "";
    state.selectedFiles.forEach((f, idx) => {
      const li = document.createElement("li");
      li.className = `file-item ${idx === state.activeFileIndex ? "active" : ""}`;
      li.innerHTML = `
        <div class="file-item-main">
          <div class="file-item-name" title="${escapeHtml(f.path)}">${escapeHtml(f.name)}</div>
          <div class="file-item-meta">${formatBytes(f.size_bytes)} · ${escapeHtml(f.path)}</div>
        </div>
        <button class="icon-btn" title="移除" type="button">✕</button>
      `;
      li.addEventListener("click", (e) => {
        if (e.target.tagName === "BUTTON") return;
        state.activeFileIndex = idx;
        renderSelectedFiles();
        inspectFile(idx);
        refreshCommandPreview();
      });
      li.querySelector("button").addEventListener("click", () => {
        state.selectedFiles.splice(idx, 1);
        if (state.activeFileIndex >= state.selectedFiles.length) {
          state.activeFileIndex = state.selectedFiles.length - 1;
        }
        renderSelectedFiles();
        if (state.activeFileIndex >= 0) inspectFile(state.activeFileIndex);
        refreshCommandPreview();
      });
      list.appendChild(li);
    });
  }

  async function inspectFile(index) {
    const item = state.selectedFiles[index];
    if (!item) return;
    if (!item.media) {
      try {
        const res = await window.pywebview.api.probe_file(item.path);
        item.media = res.media;
        item.size_bytes = res.media.size_bytes || item.size_bytes;
      } catch (err) {
        showToast(`无法读取媒体信息: ${getErrorMessage(err)}`, "error");
        return;
      }
    }
    const m = item.media;
    const v = m.video || {};
    const a = (m.audio && m.audio[0]) || null;
    $("mediaInspector").classList.remove("hidden");
    $("mediaInspectorGrid").innerHTML = `
      <div class="inspector-kv"><span>分辨率 / 帧率</span><strong>${v.width ? `${v.width}×${v.height}` : "无视频"} ${v.fps ? `@ ${v.fps} fps` : ""}</strong></div>
      <div class="inspector-kv"><span>视频编码</span><strong>${escapeHtml(v.codec || "-")} ${v.pix_fmt ? `(${escapeHtml(v.pix_fmt)})` : ""}</strong></div>
      <div class="inspector-kv"><span>时长 / 体积</span><strong>${formatDuration(m.duration)} · ${formatBytes(m.size_bytes)}</strong></div>
      <div class="inspector-kv"><span>音频轨道</span><strong>${a ? `${escapeHtml(a.codec)} · ${a.channels}ch · ${Math.round((a.bit_rate || 0) / 1000)}k` : "无音轨"}</strong></div>
    `;

    const subSel = $("optSubtitleStream");
    subSel.innerHTML = `<option value="">不压制内嵌字幕</option>`;
    for (const s of m.subtitles || []) {
      const o = document.createElement("option");
      o.value = String(s.index);
      o.textContent = `轨道 #${s.index} (${s.codec}${s.language ? `, ${s.language}` : ""}${s.title ? ` - ${s.title}` : ""})`;
      subSel.appendChild(o);
    }
    refreshCommandPreview();
  }

  async function submitTranscode() {
    if (state.selectedFiles.length === 0) {
      showToast("请先添加至少一个输入视频文件", "error");
      return;
    }
    const options = collectOptions();
    const outputDir = $("optOutputDir").value.trim();

    const groups = new Map();
    for (const f of state.selectedFiles) {
      const key = f.base_dir || "";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(f.path);
    }

    const btn = $("btnStartTranscode");
    btn.disabled = true;
    try {
      let total = 0;
      for (const [baseDir, inputs] of groups.entries()) {
        const res = await window.pywebview.api.submit_tasks({
          inputs,
          options,
          output_dir: outputDir || null,
          base_dir: baseDir || null,
        });
        total += (res.tasks || []).length;
      }
      showToast(`已提交 ${total} 个视频转码任务到队列`, "success");
    } catch (err) {
      showToast(`提交失败: ${getErrorMessage(err)}`, "error");
    } finally {
      btn.disabled = false;
    }
  }

  // =========================================================================
  // MODE 2: STANDALONE AUDIO ENCODING
  // =========================================================================
  function renderAudioOptionsAndPresets(data) {
    fillSelect("audFormat", data.audio_encode_formats);
    fillSelect("audSampleRate", data.audio_sample_rates);
    fillSelect("audChannels", data.audio_channels);

    const grid = $("audioPresetsGrid");
    grid.innerHTML = "";
    for (const preset of data.audio_presets) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card";
      btn.dataset.presetId = preset.id;
      btn.innerHTML = `
        <div class="preset-name">${escapeHtml(preset.name)}</div>
        <div class="preset-desc">${escapeHtml(preset.description)}</div>
      `;
      btn.addEventListener("click", () => applyAudioPreset(preset));
      grid.appendChild(btn);
    }
  }

  function applyAudioPreset(preset) {
    document.querySelectorAll("#audioPresetsGrid .preset-card").forEach((el) => {
      el.classList.toggle("active", el.dataset.presetId === preset.id);
    });
    const o = preset.options || {};
    if (o.output_format) $("audFormat").value = o.output_format;
    if (o.audio_bitrate) $("audBitrate").value = o.audio_bitrate;
    $("audMp3Vbr").value = o.mp3_vbr_quality != null ? String(o.mp3_vbr_quality) : "";
    if (o.flac_compression_level != null) $("audFlacLevel").value = String(o.flac_compression_level);
    if (o.wav_bit_depth != null) $("audWavDepth").value = String(o.wav_bit_depth);
    updateAudioFieldVisibility();
    refreshAudioCommandPreview();
  }

  function updateAudioFieldVisibility() {
    const fmt = $("audFormat").value;
    const isLossless = LOSSLESS_AUDIO_FORMATS.has(fmt);
    const isMp3 = fmt === "mp3";
    const isMp3Vbr = isMp3 && $("audMp3Vbr").value !== "";

    $("audBitrateField").classList.toggle("hidden", isLossless || isMp3Vbr);
    $("audMp3VbrField").classList.toggle("hidden", !isMp3);
    $("audFlacLevelField").classList.toggle("hidden", fmt !== "flac");
    $("audWavDepthField").classList.toggle("hidden", fmt !== "wav");
    $("audGainField").classList.toggle("hidden", $("audNormalize").value !== "gain");
  }

  function collectAudioOptions() {
    return {
      output_format: $("audFormat").value,
      audio_bitrate: $("audBitrate").value,
      mp3_vbr_quality: $("audFormat").value === "mp3" && $("audMp3Vbr").value !== "" ? Number($("audMp3Vbr").value) : null,
      flac_compression_level: Number($("audFlacLevel").value),
      wav_bit_depth: Number($("audWavDepth").value),
      sample_rate: $("audSampleRate").value ? Number($("audSampleRate").value) : null,
      channels: $("audChannels").value ? Number($("audChannels").value) : null,
      audio_stream_index: $("audStreamIndex").value === "" ? null : Number($("audStreamIndex").value),
      normalize: $("audNormalize").value,
      gain_db: Number($("audGainDb").value || 0),
      start_time: $("audStartTime").value.trim(),
      end_time: $("audEndTime").value.trim(),
    };
  }

  let audioPreviewTimer = null;
  function refreshAudioCommandPreview() {
    clearTimeout(audioPreviewTimer);
    audioPreviewTimer = setTimeout(async () => {
      const active = state.audioFiles[state.activeAudioIndex] || state.audioFiles[0];
      try {
        const res = await window.pywebview.api.preview_audio_command({
          input_path: active ? active.path : null,
          output_dir: $("audOutputDir").value.trim() || null,
          options: collectAudioOptions(),
          media_info: active?.media || null,
        });
        $("audCmdPreviewText").textContent = res.command_str;
        const m = res.meta || {};
        const pill = $("audioEncoderPill");
        pill.textContent = m.audio_lossless
          ? `无损编码: ${m.resolved_encoder}`
          : `音频编码: ${m.resolved_encoder}`;
        pill.className = `pill ${m.audio_lossless ? "green" : "blue"}`;
      } catch (err) {
        $("audCmdPreviewText").textContent = `参数提示: ${getErrorMessage(err)}`;
      }
    }, 150);
  }

  async function pickAudioFiles() {
    try {
      const res = await window.pywebview.api.pick_audio_files();
      if (res?.files?.length > 0) addAudioFiles(res.files);
    } catch (err) {
      showToast(`选择音频失败: ${getErrorMessage(err)}`, "error");
    }
  }

  async function pickAudioDirectory() {
    try {
      const recursive = $("chkAudioRecursive").checked;
      const res = await window.pywebview.api.pick_audio_batch_directory(recursive);
      if (!res || res.cancelled) return;
      if (!res.files || res.files.length === 0) {
        showToast("所选目录下未找到音频或视频文件", "error");
        return;
      }
      addAudioFiles(res.files, res.directory);
    } catch (err) {
      showToast(`扫描目录失败: ${getErrorMessage(err)}`, "error");
    }
  }

  function addAudioFiles(files, baseDir = null) {
    const existing = new Set(state.audioFiles.map((f) => f.path));
    let added = 0;
    for (const f of files) {
      if (!existing.has(f.path)) {
        state.audioFiles.push({
          path: f.path,
          name: f.name,
          size_bytes: f.size_bytes || 0,
          media: f.media || null,
          base_dir: f.base_dir || baseDir,
        });
        existing.add(f.path);
        added++;
      }
    }
    if (state.activeAudioIndex < 0 && state.audioFiles.length > 0) {
      state.activeAudioIndex = 0;
    }
    renderAudioFiles();
    if (state.activeAudioIndex >= 0) inspectAudioFile(state.activeAudioIndex);
    refreshAudioCommandPreview();
    if (added > 0) showToast(`已添加 ${added} 个音频压制文件`, "success");
  }

  function renderAudioFiles() {
    const list = $("audioFileList");
    $("audioSelectedCount").textContent = String(state.audioFiles.length);
    if (state.audioFiles.length === 0) {
      list.innerHTML = `<li class="empty-hint">尚未添加音频文件（支持拖拽 MP3 / WAV / FLAC / M4A / 视频等）</li>`;
      $("audioInspector").classList.add("hidden");
      return;
    }

    list.innerHTML = "";
    state.audioFiles.forEach((f, idx) => {
      const li = document.createElement("li");
      li.className = `file-item ${idx === state.activeAudioIndex ? "active" : ""}`;
      li.innerHTML = `
        <div class="file-item-main">
          <div class="file-item-name" title="${escapeHtml(f.path)}">${escapeHtml(f.name)}</div>
          <div class="file-item-meta">${formatBytes(f.size_bytes)} · ${escapeHtml(f.path)}</div>
        </div>
        <button class="icon-btn" title="移除" type="button">✕</button>
      `;
      li.addEventListener("click", (e) => {
        if (e.target.tagName === "BUTTON") return;
        state.activeAudioIndex = idx;
        renderAudioFiles();
        inspectAudioFile(idx);
        refreshAudioCommandPreview();
      });
      li.querySelector("button").addEventListener("click", () => {
        state.audioFiles.splice(idx, 1);
        if (state.activeAudioIndex >= state.audioFiles.length) {
          state.activeAudioIndex = state.audioFiles.length - 1;
        }
        renderAudioFiles();
        if (state.activeAudioIndex >= 0) inspectAudioFile(state.activeAudioIndex);
        refreshAudioCommandPreview();
      });
      list.appendChild(li);
    });
  }

  async function inspectAudioFile(index) {
    const item = state.audioFiles[index];
    if (!item) return;
    if (!item.media) {
      try {
        const res = await window.pywebview.api.probe_file(item.path);
        item.media = res.media;
        item.size_bytes = res.media.size_bytes || item.size_bytes;
      } catch (err) {
        showToast(`无法读取音频信息: ${getErrorMessage(err)}`, "error");
        return;
      }
    }
    const m = item.media;
    const a = (m.audio && m.audio[0]) || null;
    $("audioInspector").classList.remove("hidden");
    $("audioInspectorGrid").innerHTML = `
      <div class="inspector-kv"><span>音频编码 / 位深</span><strong>${a ? `${escapeHtml(a.codec)}${a.bit_depth ? ` (${a.bit_depth}-bit)` : ""}` : "无音轨"}</strong></div>
      <div class="inspector-kv"><span>采样率 / 声道</span><strong>${a ? `${a.sample_rate || "-"} Hz · ${a.channels || "-"}ch` : "-"}</strong></div>
      <div class="inspector-kv"><span>时长 / 体积</span><strong>${formatDuration(m.duration)} · ${formatBytes(m.size_bytes)}</strong></div>
      <div class="inspector-kv"><span>码率 / 音轨数</span><strong>${a && a.bit_rate ? `${Math.round(a.bit_rate / 1000)} kbps` : "-"} · 共 ${(m.audio || []).length} 轨</strong></div>
    `;

    const sel = $("audStreamIndex");
    sel.innerHTML = `<option value="">默认第一条音轨 (#0)</option>`;
    for (const tr of m.audio || []) {
      const o = document.createElement("option");
      o.value = String(tr.index);
      o.textContent = `音轨 #${tr.index} (${tr.codec}, ${tr.channels}ch, ${tr.sample_rate}Hz${tr.language ? `, ${tr.language}` : ""})`;
      sel.appendChild(o);
    }
    refreshAudioCommandPreview();
  }

  async function submitAudioEncode() {
    if (state.audioFiles.length === 0) {
      showToast("请先添加至少一个音频或视频文件", "error");
      return;
    }
    const options = collectAudioOptions();
    const outputDir = $("audOutputDir").value.trim();

    const groups = new Map();
    for (const f of state.audioFiles) {
      const key = f.base_dir || "";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(f.path);
    }

    const btn = $("btnStartAudioEncode");
    btn.disabled = true;
    try {
      let total = 0;
      for (const [baseDir, inputs] of groups.entries()) {
        const res = await window.pywebview.api.submit_audio_tasks({
          inputs,
          options,
          output_dir: outputDir || null,
          base_dir: baseDir || null,
        });
        total += (res.tasks || []).length;
      }
      showToast(`已提交 ${total} 个音频压制任务到队列`, "success");
    } catch (err) {
      showToast(`提交失败: ${getErrorMessage(err)}`, "error");
    } finally {
      btn.disabled = false;
    }
  }

  // =========================================================================
  // MODE 3: VIDEO MUXING (MP4 / MKV)
  // =========================================================================
  function renderMuxOptions(data) {
    fillSelect("muxAudioMode", data.mux_audio_modes);

    const grid = $("muxFormatCards");
    grid.innerHTML = "";
    for (const fmt of data.mux_formats) {
      const card = document.createElement("button");
      card.type = "button";
      card.className = `mux-format-card ${fmt.id === state.muxFormat ? "active" : ""}`;
      card.dataset.muxFmt = fmt.id;
      card.innerHTML = `
        <strong>${escapeHtml(fmt.label)}</strong>
        <span>${escapeHtml(fmt.description)}</span>
      `;
      card.addEventListener("click", () => {
        state.muxFormat = fmt.id;
        updateMuxUiState();
        refreshMuxCommandPreview();
      });
      grid.appendChild(card);
    }
    updateMuxUiState();
  }

  function updateMuxUiState() {
    document.querySelectorAll(".mux-format-card").forEach((el) => {
      el.classList.toggle("active", el.dataset.muxFmt === state.muxFormat);
    });
    const mode = $("muxAudioMode").value;
    $("muxAudioBitrateField").classList.toggle("hidden", !["aac", "opus"].includes(mode));
    $("muxSummaryPill").textContent = `${mode === "copy" ? "流复制封装" : `音频重编码 (${mode.toUpperCase()})`} · ${state.muxFormat.toUpperCase()}`;

    $("muxCompatHint").textContent =
      state.muxFormat === "mp4"
        ? "MP4 封装自动启用 +faststart，文本字幕（.srt / .ass / .vtt）自动转为 mov_text 软字幕；若需完整保留 ASS 特效或 .sup 图形字幕请选择 MKV。"
        : "MKV 支持原样流复制封装 ASS 特效字幕、PGS (.sup) 图形字幕以及 FLAC / ALAC / PCM 等所有无损音轨。";
  }

  async function setMuxVideo(file) {
    state.muxVideo = {
      path: file.path,
      name: file.name,
      size_bytes: file.size_bytes || 0,
      media: null,
    };
    renderMuxTracks();
    try {
      const res = await window.pywebview.api.probe_file(file.path);
      state.muxVideo.media = res.media;
      state.muxVideo.size_bytes = res.media.size_bytes || state.muxVideo.size_bytes;
      renderMuxTracks();
    } catch (err) {
      showToast(`无法读取主视频信息: ${getErrorMessage(err)}`, "error");
    }
    refreshMuxCommandPreview();
  }

  function addMuxAudios(files) {
    const existing = new Set(state.muxAudios.map((t) => t.path));
    for (const f of files) {
      if (!existing.has(f.path)) {
        state.muxAudios.push({
          path: f.path,
          name: f.name,
          size_bytes: f.size_bytes || 0,
          language: "",
          title: "",
          delay_ms: 0,
          default: state.muxAudios.length === 0,
        });
        existing.add(f.path);
      }
    }
    renderMuxTracks();
    refreshMuxCommandPreview();
  }

  function addMuxSubtitles(files) {
    const existing = new Set(state.muxSubtitles.map((t) => t.path));
    for (const f of files) {
      if (!existing.has(f.path)) {
        state.muxSubtitles.push({
          path: f.path,
          name: f.name,
          size_bytes: f.size_bytes || 0,
          language: "chi",
          title: "",
          default: state.muxSubtitles.length === 0,
        });
        existing.add(f.path);
      }
    }
    renderMuxTracks();
    refreshMuxCommandPreview();
  }

  function buildLanguageOptionsHtml(selected) {
    const langs = (state.presetsData && state.presetsData.track_languages) || [{ id: "", label: "未指定" }];
    return langs
      .map((l) => `<option value="${escapeHtml(l.id)}" ${l.id === selected ? "selected" : ""}>${escapeHtml(l.label)}</option>`)
      .join("");
  }

  function renderMuxTracks() {
    // Video slot
    const vSlot = $("muxVideoSlot");
    if (!state.muxVideo) {
      vSlot.innerHTML = `<span class="muted">拖入或选择主视频文件（封装默认零重编码极速流复制）</span>`;
    } else {
      const m = state.muxVideo.media;
      const v = m?.video;
      const metaLine = v
        ? `${v.codec} · ${v.width}×${v.height} @ ${v.fps || "-"}fps · ${formatDuration(m.duration)} · 内置 ${(m.audio || []).length} 音轨 / ${(m.subtitles || []).length} 字幕`
        : `${formatBytes(state.muxVideo.size_bytes)}`;
      vSlot.innerHTML = `
        <div class="track-row-top">
          <div class="file-item-main">
            <div class="file-item-name" title="${escapeHtml(state.muxVideo.path)}">${escapeHtml(state.muxVideo.name)}</div>
            <div class="file-item-meta">${escapeHtml(metaLine)}</div>
          </div>
          <button id="btnRemoveMuxVideo" class="icon-btn" title="清除主视频" type="button">✕</button>
        </div>
      `;
      $("btnRemoveMuxVideo").addEventListener("click", () => {
        state.muxVideo = null;
        renderMuxTracks();
        refreshMuxCommandPreview();
      });
    }

    // Audio tracks
    $("muxAudioCount").textContent = String(state.muxAudios.length);
    const aList = $("muxAudioList");
    if (state.muxAudios.length === 0) {
      aList.innerHTML = `<div class="empty-hint">拖入或点击添加外挂音轨（支持多音轨、语言/标题与偏移）</div>`;
    } else {
      aList.innerHTML = "";
      state.muxAudios.forEach((tr, idx) => {
        const row = document.createElement("div");
        row.className = "track-row";
        row.innerHTML = `
          <div class="track-row-top">
            <span class="track-row-name" title="${escapeHtml(tr.path)}">#${idx + 1} ${escapeHtml(tr.name)} (${formatBytes(tr.size_bytes)})</span>
            <button class="icon-btn" title="移除音轨" type="button">✕</button>
          </div>
          <div class="track-row-controls">
            <select data-field="language">${buildLanguageOptionsHtml(tr.language)}</select>
            <input type="text" data-field="title" placeholder="轨道标题 (如 国语无损)" value="${escapeHtml(tr.title)}" />
            <input type="number" data-field="delay_ms" step="50" placeholder="偏移 ms" title="音画同步偏移（毫秒，正值延后、负值提前）" value="${tr.delay_ms || 0}" />
            <label class="track-default-label"><input type="checkbox" data-field="default" ${tr.default ? "checked" : ""} />默认</label>
          </div>
        `;
        row.querySelector("button").addEventListener("click", () => {
          state.muxAudios.splice(idx, 1);
          renderMuxTracks();
          refreshMuxCommandPreview();
        });
        row.querySelector('[data-field="language"]').addEventListener("change", (e) => {
          tr.language = e.target.value;
          refreshMuxCommandPreview();
        });
        row.querySelector('[data-field="title"]').addEventListener("input", (e) => {
          tr.title = e.target.value;
          refreshMuxCommandPreview();
        });
        row.querySelector('[data-field="delay_ms"]').addEventListener("input", (e) => {
          tr.delay_ms = Number(e.target.value || 0);
          refreshMuxCommandPreview();
        });
        row.querySelector('[data-field="default"]').addEventListener("change", (e) => {
          if (e.target.checked) {
            state.muxAudios.forEach((item, i) => {
              item.default = i === idx;
            });
            renderMuxTracks();
          } else {
            tr.default = false;
          }
          refreshMuxCommandPreview();
        });
        aList.appendChild(row);
      });
    }

    // Subtitle tracks
    $("muxSubCount").textContent = String(state.muxSubtitles.length);
    const sList = $("muxSubtitleList");
    if (state.muxSubtitles.length === 0) {
      sList.innerHTML = `<div class="empty-hint">拖入或点击添加 .srt / .ass / .ssa / .vtt / .sup 字幕</div>`;
    } else {
      sList.innerHTML = "";
      state.muxSubtitles.forEach((tr, idx) => {
        const row = document.createElement("div");
        row.className = "track-row";
        row.innerHTML = `
          <div class="track-row-top">
            <span class="track-row-name" title="${escapeHtml(tr.path)}">#${idx + 1} ${escapeHtml(tr.name)}</span>
            <button class="icon-btn" title="移除字幕" type="button">✕</button>
          </div>
          <div class="track-row-controls sub-controls">
            <select data-field="language">${buildLanguageOptionsHtml(tr.language)}</select>
            <input type="text" data-field="title" placeholder="字幕标题 (如 简体中文)" value="${escapeHtml(tr.title)}" />
            <label class="track-default-label"><input type="checkbox" data-field="default" ${tr.default ? "checked" : ""} />默认</label>
          </div>
        `;
        row.querySelector("button").addEventListener("click", () => {
          state.muxSubtitles.splice(idx, 1);
          renderMuxTracks();
          refreshMuxCommandPreview();
        });
        row.querySelector('[data-field="language"]').addEventListener("change", (e) => {
          tr.language = e.target.value;
          refreshMuxCommandPreview();
        });
        row.querySelector('[data-field="title"]').addEventListener("input", (e) => {
          tr.title = e.target.value;
          refreshMuxCommandPreview();
        });
        row.querySelector('[data-field="default"]').addEventListener("change", (e) => {
          if (e.target.checked) {
            state.muxSubtitles.forEach((item, i) => {
              item.default = i === idx;
            });
            renderMuxTracks();
          } else {
            tr.default = false;
          }
          refreshMuxCommandPreview();
        });
        sList.appendChild(row);
      });
    }
  }

  function collectMuxOptions() {
    return {
      video_path: state.muxVideo ? state.muxVideo.path : "",
      output_format: state.muxFormat,
      output_name: $("muxOutputName").value.trim(),
      keep_video_audio: $("muxKeepVideoAudio").checked,
      keep_video_subtitles: $("muxKeepVideoSubs").checked,
      audio_mode: $("muxAudioMode").value,
      audio_bitrate: $("muxAudioBitrate").value,
      shortest: $("muxShortest").checked,
      audio_tracks: state.muxAudios.map((t) => ({
        path: t.path,
        language: t.language,
        title: t.title,
        delay_ms: Number(t.delay_ms || 0),
        default: Boolean(t.default),
      })),
      subtitle_tracks: state.muxSubtitles.map((t) => ({
        path: t.path,
        language: t.language,
        title: t.title,
        default: Boolean(t.default),
      })),
    };
  }

  let muxPreviewTimer = null;
  function refreshMuxCommandPreview() {
    clearTimeout(muxPreviewTimer);
    muxPreviewTimer = setTimeout(async () => {
      try {
        const res = await window.pywebview.api.preview_mux_command({
          options: collectMuxOptions(),
          output_dir: $("muxOutputDir").value.trim() || null,
          video_media_info: state.muxVideo?.media || null,
        });
        $("muxCmdPreviewText").textContent = res.command_str;
      } catch (err) {
        $("muxCmdPreviewText").textContent = `参数提示: ${getErrorMessage(err)}`;
      }
    }, 150);
  }

  async function submitMuxTask() {
    if (!state.muxVideo) {
      showToast("请先选择一个主视频文件", "error");
      return;
    }
    const btn = $("btnStartMux");
    btn.disabled = true;
    try {
      await window.pywebview.api.submit_mux_task({
        options: collectMuxOptions(),
        output_dir: $("muxOutputDir").value.trim() || null,
      });
      showToast(`已提交 ${state.muxFormat.toUpperCase()} 封装任务到队列`, "success");
    } catch (err) {
      showToast(`封装提交失败: ${getErrorMessage(err)}`, "error");
    } finally {
      btn.disabled = false;
    }
  }

  // =========================================================================
  // UNIFIED TASK QUEUE RENDERING
  // =========================================================================
  const STATUS_LABELS = {
    queued: { text: "排队中", cls: "" },
    running: { text: "执行中", cls: "blue" },
    completed: { text: "已完成", cls: "green" },
    failed: { text: "失败", cls: "red" },
    cancelled: { text: "已取消", cls: "" },
  };

  const TASK_TYPE_LABELS = {
    video: { text: "视频转码", cls: "blue" },
    audio: { text: "音频压制", cls: "purple" },
    mux: { text: "视频封装", cls: "green" },
  };

  function renderTasks() {
    const container = $("taskQueueList");
    const running = state.tasks.filter((t) => t.status === "running").length;
    const queued = state.tasks.filter((t) => t.status === "queued").length;
    const done = state.tasks.filter((t) => t.status === "completed").length;
    $("queueStats").textContent = `共 ${state.tasks.length} 个任务 · 进行中 ${running} · 排队 ${queued} · 已完成 ${done}`;

    if (state.tasks.length === 0) {
      container.innerHTML = `<div class="empty-queue">暂无任务，请在上方添加素材并点击开始执行。</div>`;
      return;
    }

    container.innerHTML = "";
    for (const t of state.tasks) {
      const st = STATUS_LABELS[t.status] || { text: t.status, cls: "" };
      const typeBadge = TASK_TYPE_LABELS[t.task_type || "video"] || TASK_TYPE_LABELS.video;
      const ratioStr =
        t.status === "completed" && t.input_size_bytes > 0 && t.output_size_bytes > 0
          ? ` (${Math.round(((t.output_size_bytes - t.input_size_bytes) / t.input_size_bytes) * 100)}%)`
          : "";
      const card = document.createElement("div");
      card.className = "task-card";
      card.innerHTML = `
        <div class="task-top">
          <div class="task-name">
            <span class="pill ${typeBadge.cls}">${typeBadge.text}</span>
            <span>${escapeHtml(t.file_name)}</span>
            <span class="pill ${st.cls}">${st.text}</span>
            ${t.pass_label ? `<span class="pill amber">${escapeHtml(t.pass_label)}</span>` : ""}
            ${t.resolved_encoder ? `<span class="pill ${t.is_hardware ? "green" : ""}">${escapeHtml(t.resolved_encoder)}${t.is_hardware ? " ⚡HW" : ""}</span>` : ""}
          </div>
          <div class="task-actions">
            ${t.status === "running" || t.status === "queued" ? `<button class="btn btn-danger btn-sm" data-act="cancel" type="button">取消</button>` : ""}
            ${t.status === "failed" || t.status === "cancelled" ? `<button class="btn btn-secondary btn-sm" data-act="retry" type="button">重试</button>` : ""}
            ${t.status === "completed" ? `<button class="btn btn-primary btn-sm" data-act="open" type="button">打开文件</button>` : ""}
            ${t.status === "completed" ? `<button class="btn btn-secondary btn-sm" data-act="reveal" type="button">打开所在目录</button>` : ""}
            <button class="btn btn-secondary btn-sm" data-act="delete" type="button">移除</button>
          </div>
        </div>
        <div class="task-meta">
          <span>输出: ${escapeHtml(t.output_path)}</span>
          <span>体积: ${formatBytes(t.input_size_bytes)} → ${formatBytes(t.output_size_bytes)}${ratioStr}</span>
          ${t.speed ? `<span>速度: ${escapeHtml(t.speed)}</span>` : ""}
          ${t.fps ? `<span>FPS: ${t.fps}</span>` : ""}
          ${t.status === "running" && t.eta_seconds !== null ? `<span>剩余: ${formatDuration(t.eta_seconds)}</span>` : ""}
        </div>
        <div class="task-progress-row">
          <div class="progress-track">
            <div class="progress-fill" style="width:${t.progress || 0}%"></div>
          </div>
          <div class="task-pct">${(t.progress || 0).toFixed(1)}%</div>
        </div>
        ${t.error ? `<div class="task-error">${escapeHtml(t.error)}</div>` : ""}
      `;

      card.querySelectorAll("[data-act]").forEach((btn) => {
        btn.addEventListener("click", () => handleTaskAction(t, btn.dataset.act));
      });
      container.appendChild(card);
    }
  }

  async function handleTaskAction(task, action) {
    try {
      if (action === "cancel") {
        await window.pywebview.api.cancel_task(task.id);
      } else if (action === "retry") {
        await window.pywebview.api.retry_task(task.id);
      } else if (action === "delete") {
        await window.pywebview.api.remove_task(task.id);
      } else if (action === "reveal") {
        await window.pywebview.api.reveal_in_file_manager(task.output_path);
      } else if (action === "open") {
        await window.pywebview.api.open_output_file(task.output_path);
      }
    } catch (err) {
      showToast(getErrorMessage(err), "error");
    }
  }

  // =========================================================================
  // EVENT BINDINGS (including visual drag-over tracking)
  // =========================================================================
  function bindDragDropVisuals() {
    document.addEventListener("dragover", (e) => {
      e.preventDefault();
      const zone = e.target && e.target.closest ? e.target.closest("[data-drop-zone]") : null;
      const zoneName = zone ? zone.dataset.dropZone : null;
      state.activeDropZone = zoneName;
      clearDragHighlights();
      if (zone && zone.classList.contains("drop-zone")) {
        zone.classList.add("drag-over");
      }
    });

    document.addEventListener("dragleave", (e) => {
      if (!e.relatedTarget || e.relatedTarget === document.documentElement) {
        clearDragHighlights();
      }
    });

    document.addEventListener("drop", () => {
      clearDragHighlights();
    });
  }

  function bindEvents() {
    bindDragDropVisuals();

    // Top-level mode switch
    document.querySelectorAll(".mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchMode(btn.dataset.mode));
    });

    // Video sub-tabs
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
        document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
        tab.classList.add("active");
        $(`tab-${tab.dataset.tab}`).classList.add("active");
      });
    });

    // Video pickers
    $("btnPickLocalFile").addEventListener("click", pickVideoFiles);
    $("btnPickVideosMain").addEventListener("click", pickVideoFiles);
    $("btnPickBatchDir").addEventListener("click", pickBatchDirectory);
    $("btnPickBatchDirMain").addEventListener("click", pickBatchDirectory);
    $("btnPickOutputDir").addEventListener("click", pickOutputDirectory);
    $("btnPickSubtitle").addEventListener("click", pickSubtitleFile);
    $("btnClearSelected").addEventListener("click", () => {
      state.selectedFiles = [];
      state.activeFileIndex = -1;
      renderSelectedFiles();
      refreshCommandPreview();
    });

    const videoOptionIds = [
      "optFormat", "optVideoCodec", "optRateControl", "optHwAccel", "optResolution",
      "optFps", "optEncoderPreset", "optAudioCodec", "optAudioBitrate",
      "optStartTime", "optEndTime", "optSubtitlePath", "optSubtitleStream",
      "optTargetSizeMb", "optVideoBitrate", "optVideoMaxrate", "optVideoBufsize", "optOutputDir",
    ];
    for (const id of videoOptionIds) {
      $(id).addEventListener("change", () => {
        updateFieldVisibility();
        refreshCommandPreview();
      });
      $(id).addEventListener("input", () => refreshCommandPreview());
    }

    $("optCrf").addEventListener("input", (e) => {
      $("crfValueLabel").textContent = e.target.value;
      refreshCommandPreview();
    });

    // Audio mode bindings
    $("btnPickAudioFiles").addEventListener("click", pickAudioFiles);
    $("btnPickAudioMain").addEventListener("click", pickAudioFiles);
    $("btnPickAudioDir").addEventListener("click", pickAudioDirectory);
    $("btnPickAudioDirMain").addEventListener("click", pickAudioDirectory);
    $("btnPickAudOutputDir").addEventListener("click", pickOutputDirectory);
    $("btnClearAudioSelected").addEventListener("click", () => {
      state.audioFiles = [];
      state.activeAudioIndex = -1;
      renderAudioFiles();
      refreshAudioCommandPreview();
    });

    const audioOptionIds = [
      "audFormat", "audBitrate", "audMp3Vbr", "audFlacLevel", "audWavDepth",
      "audSampleRate", "audChannels", "audStreamIndex", "audNormalize",
      "audGainDb", "audStartTime", "audEndTime", "audOutputDir",
    ];
    for (const id of audioOptionIds) {
      $(id).addEventListener("change", () => {
        updateAudioFieldVisibility();
        refreshAudioCommandPreview();
      });
      $(id).addEventListener("input", () => refreshAudioCommandPreview());
    }
    $("btnStartAudioEncode").addEventListener("click", submitAudioEncode);

    // Mux mode bindings
    $("btnPickMuxVideo").addEventListener("click", async () => {
      try {
        const res = await window.pywebview.api.pick_mux_video_file();
        if (res?.file) await setMuxVideo(res.file);
      } catch (err) {
        showToast(`选择主视频失败: ${getErrorMessage(err)}`, "error");
      }
    });
    $("btnPickMuxAudio").addEventListener("click", async () => {
      try {
        const res = await window.pywebview.api.pick_mux_audio_files();
        if (res?.files?.length) addMuxAudios(res.files);
      } catch (err) {
        showToast(`选择外挂音频失败: ${getErrorMessage(err)}`, "error");
      }
    });
    $("btnPickMuxSubtitle").addEventListener("click", async () => {
      try {
        const res = await window.pywebview.api.pick_mux_subtitle_files();
        if (res?.files?.length) addMuxSubtitles(res.files);
      } catch (err) {
        showToast(`选择外挂字幕失败: ${getErrorMessage(err)}`, "error");
      }
    });
    $("btnPickMuxOutputDir").addEventListener("click", pickOutputDirectory);
    $("btnClearMuxAll").addEventListener("click", () => {
      state.muxVideo = null;
      state.muxAudios = [];
      state.muxSubtitles = [];
      renderMuxTracks();
      refreshMuxCommandPreview();
    });

    const muxOptionIds = [
      "muxKeepVideoAudio", "muxKeepVideoSubs", "muxAudioMode",
      "muxAudioBitrate", "muxOutputName", "muxShortest", "muxOutputDir",
    ];
    for (const id of muxOptionIds) {
      $(id).addEventListener("change", () => {
        updateMuxUiState();
        refreshMuxCommandPreview();
      });
      $(id).addEventListener("input", () => refreshMuxCommandPreview());
    }
    $("btnStartMux").addEventListener("click", submitMuxTask);

    // Global settings & queue controls
    $("maxWorkersSelect").addEventListener("change", async (e) => {
      try {
        await window.pywebview.api.update_settings({ max_workers: Number(e.target.value) });
        showToast(`并行任务数已调整为 ${e.target.value}`, "success");
      } catch (err) {
        showToast(getErrorMessage(err), "error");
      }
    });

    const refreshHw = async () => {
      try {
        showToast("正在重新检测硬件编码器...");
        const res = await window.pywebview.api.refresh_hardware();
        state.system.hardware = res.hardware;
        renderHardwareInfo(res.hardware);
        refreshCommandPreview();
        showToast("硬件检测已完成", "success");
      } catch (err) {
        showToast(getErrorMessage(err), "error");
      }
    };
    $("hwBadge").addEventListener("click", refreshHw);
    $("btnRefreshHw").addEventListener("click", refreshHw);

    $("btnStartTranscode").addEventListener("click", submitTranscode);
    $("btnClearFinished").addEventListener("click", async () => {
      try {
        const res = await window.pywebview.api.clear_finished_tasks();
        showToast(`已清理 ${res.cleared} 个任务`, "info");
      } catch (err) {
        showToast(getErrorMessage(err), "error");
      }
    });
  }

  // Wait for pywebview bridge before calling any window.pywebview.api methods
  window.addEventListener("pywebviewready", init);
  if (window.pywebview && window.pywebview.api) {
    init();
  }
})();
