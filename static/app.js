(() => {
  const state = {
    initialized: false,
    system: null,
    presetsData: null,
    selectedFiles: [], // [{ path, name, size_bytes, media, base_dir }]
    activeFileIndex: -1,
    tasks: [],
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg, type = "info") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    $("toastContainer").appendChild(el);
    setTimeout(() => el.remove(), 3500);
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

      $("optOutputDir").value = sys.default_output_dir || "";
      $("maxWorkersSelect").value = String(sys.max_workers || 2);

      renderHardwareInfo(sys.hardware);
      renderPresetsAndOptions(presets);
      applyPreset(presets.presets[0]);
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
          <strong>${b.name}</strong>
          <span class="pill ${b.available ? "green" : ""}">${b.available ? "可用" : "不可用"}</span>
        </div>
        <div class="muted">${b.description}</div>
        <div class="muted" style="margin-top:4px;">${encList || "当前平台/GPU 未检测到可用编码器"}</div>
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

  // --- Presets & Form Options ---
  function renderPresetsAndOptions(data) {
    const fillSelect = (id, items, labelKey = "label") => {
      const sel = $(id);
      sel.innerHTML = "";
      for (const item of items) {
        const o = document.createElement("option");
        o.value = item.id;
        o.textContent = item[labelKey];
        sel.appendChild(o);
      }
    };
    fillSelect("optFormat", data.formats);
    fillSelect("optVideoCodec", data.video_codecs);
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
        <div class="preset-name">${preset.name}</div>
        <div class="preset-desc">${preset.description}</div>
      `;
      btn.addEventListener("click", () => applyPreset(preset));
      pGrid.appendChild(btn);
    }
  }

  function applyPreset(preset) {
    document.querySelectorAll(".preset-card").forEach((el) => {
      el.classList.toggle("active", el.dataset.presetId === preset.id);
    });
    const o = preset.options || {};
    if (o.output_format) $("optFormat").value = o.output_format;
    if (o.video_codec) $("optVideoCodec").value = o.video_codec;
    if (o.audio_codec) $("optAudioCodec").value = o.audio_codec;
    if (o.audio_bitrate) $("optAudioBitrate").value = o.audio_bitrate;
    if (o.resolution) $("optResolution").value = o.resolution;
    if (o.crf !== undefined) {
      $("optCrf").value = String(o.crf);
      $("crfValueLabel").textContent = String(o.crf);
    }
    if (o.encoder_preset) $("optEncoderPreset").value = o.encoder_preset;
    if (o.hw_accel) $("optHwAccel").value = o.hw_accel;
    $("optFps").value = o.fps ? String(o.fps) : "";

    updateFieldVisibility();
    refreshCommandPreview();
  }

  function updateFieldVisibility() {
    const fmt = $("optFormat").value;
    const isAudioOnly = ["mp3", "m4a", "wav", "flac"].includes(fmt);
    const isGif = fmt === "gif";

    document.querySelectorAll(".video-only-field").forEach((el) => {
      el.classList.toggle("hidden", isAudioOnly || isGif);
    });
    document.querySelectorAll(".video-gif-field").forEach((el) => {
      el.classList.toggle("hidden", isAudioOnly);
    });
    document.querySelectorAll(".audio-bitrate-field").forEach((el) => {
      const hideBitrate =
        isGif ||
        fmt === "wav" ||
        fmt === "flac" ||
        (!isAudioOnly && ["none", "copy"].includes($("optAudioCodec").value));
      el.classList.toggle("hidden", hideBitrate);
    });
  }

  function collectOptions() {
    return {
      output_format: $("optFormat").value,
      video_codec: $("optVideoCodec").value,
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
      video_bitrate: $("optVideoBitrate").value.trim(),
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
        pill.textContent = m.is_hardware
          ? `硬件加速: ${m.resolved_encoder} (${m.resolved_backend})`
          : `编码器: ${m.resolved_encoder || "自动"} (CPU)`;
        pill.className = `pill ${m.is_hardware ? "green" : "blue"}`;
      } catch (err) {
        $("cmdPreviewText").textContent = `参数提示: ${getErrorMessage(err)}`;
      }
    }, 150);
  }

  // --- Native OS File & Folder Dialogs ---
  async function pickVideoFiles() {
    try {
      const res = await window.pywebview.api.pick_video_files();
      if (res && res.files && res.files.length > 0) {
        addSelectedFiles(res.files);
      }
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
      if (res && res.path) {
        $("optOutputDir").value = res.path;
        refreshCommandPreview();
        showToast(`输出目录已设置为: ${res.path}`, "success");
      }
    } catch (err) {
      showToast(`选择输出目录失败: ${getErrorMessage(err)}`, "error");
    }
  }

  async function pickSubtitleFile() {
    try {
      const res = await window.pywebview.api.pick_subtitle_file();
      if (res && res.path) {
        $("optSubtitlePath").value = res.path;
        refreshCommandPreview();
      }
    } catch (err) {
      showToast(`选择字幕失败: ${getErrorMessage(err)}`, "error");
    }
  }

  // --- Selected Files & Inspector ---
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
          base_dir: baseDir,
        });
        existing.add(f.path);
        added++;
      }
    }
    if (state.activeFileIndex < 0 && state.selectedFiles.length > 0) {
      state.activeFileIndex = 0;
    }
    renderSelectedFiles();
    if (state.activeFileIndex >= 0) {
      inspectFile(state.activeFileIndex);
    }
    refreshCommandPreview();
    if (added > 0) {
      showToast(`已添加 ${added} 个视频文件`, "success");
    }
  }

  function renderSelectedFiles() {
    const list = $("selectedFileList");
    $("selectedCount").textContent = String(state.selectedFiles.length);
    if (state.selectedFiles.length === 0) {
      list.innerHTML = `<li class="empty-hint">尚未添加视频文件</li>`;
      $("mediaInspector").classList.add("hidden");
      return;
    }

    list.innerHTML = "";
    state.selectedFiles.forEach((f, idx) => {
      const li = document.createElement("li");
      li.className = `file-item ${idx === state.activeFileIndex ? "active" : ""}`;
      li.innerHTML = `
        <div class="file-item-main">
          <div class="file-item-name" title="${f.path}">${f.name}</div>
          <div class="file-item-meta">${formatBytes(f.size_bytes)} · ${f.path}</div>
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
      <div class="inspector-kv"><span>视频编码</span><strong>${v.codec || "-"} ${v.pix_fmt ? `(${v.pix_fmt})` : ""}</strong></div>
      <div class="inspector-kv"><span>时长 / 体积</span><strong>${formatDuration(m.duration)} · ${formatBytes(m.size_bytes)}</strong></div>
      <div class="inspector-kv"><span>音频轨道</span><strong>${a ? `${a.codec} · ${a.channels}ch · ${Math.round((a.bit_rate || 0) / 1000)}k` : "无音轨"}</strong></div>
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

  // --- Submit Tasks ---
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
      showToast(`已提交 ${total} 个转码任务到队列`, "success");
    } catch (err) {
      showToast(`提交失败: ${getErrorMessage(err)}`, "error");
    } finally {
      btn.disabled = false;
    }
  }

  // --- Task Queue Rendering ---
  const STATUS_LABELS = {
    queued: { text: "排队中", cls: "" },
    running: { text: "转码中", cls: "blue" },
    completed: { text: "已完成", cls: "green" },
    failed: { text: "失败", cls: "red" },
    cancelled: { text: "已取消", cls: "" },
  };

  function renderTasks() {
    const container = $("taskQueueList");
    const running = state.tasks.filter((t) => t.status === "running").length;
    const queued = state.tasks.filter((t) => t.status === "queued").length;
    const done = state.tasks.filter((t) => t.status === "completed").length;
    $("queueStats").textContent = `共 ${state.tasks.length} 个任务 · 进行中 ${running} · 排队 ${queued} · 已完成 ${done}`;

    if (state.tasks.length === 0) {
      container.innerHTML = `<div class="empty-queue">暂无转码任务，请在上方添加视频并点击「开始转码」。</div>`;
      return;
    }

    container.innerHTML = "";
    for (const t of state.tasks) {
      const st = STATUS_LABELS[t.status] || { text: t.status, cls: "" };
      const ratioStr =
        t.status === "completed" && t.input_size_bytes > 0 && t.output_size_bytes > 0
          ? ` (${Math.round(((t.output_size_bytes - t.input_size_bytes) / t.input_size_bytes) * 100)}%)`
          : "";
      const card = document.createElement("div");
      card.className = "task-card";
      card.innerHTML = `
        <div class="task-top">
          <div class="task-name">
            <span>${t.file_name}</span>
            <span class="pill ${st.cls}">${st.text}</span>
            ${t.resolved_encoder ? `<span class="pill ${t.is_hardware ? "green" : ""}">${t.resolved_encoder}${t.is_hardware ? " ⚡HW" : ""}</span>` : ""}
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
          <span>输出: ${t.output_path}</span>
          <span>体积: ${formatBytes(t.input_size_bytes)} → ${formatBytes(t.output_size_bytes)}${ratioStr}</span>
          ${t.speed ? `<span>速度: ${t.speed}</span>` : ""}
          ${t.fps ? `<span>FPS: ${t.fps}</span>` : ""}
          ${t.status === "running" && t.eta_seconds !== null ? `<span>剩余: ${formatDuration(t.eta_seconds)}</span>` : ""}
        </div>
        <div class="task-progress-row">
          <div class="progress-track">
            <div class="progress-fill" style="width:${t.progress || 0}%"></div>
          </div>
          <div class="task-pct">${(t.progress || 0).toFixed(1)}%</div>
        </div>
        ${t.error ? `<div class="task-error">${t.error}</div>` : ""}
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

  // --- Event Bindings ---
  function bindEvents() {
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
        document.querySelectorAll(".tab-content").forEach((c) => c.classList.remove("active"));
        tab.classList.add("active");
        $(`tab-${tab.dataset.tab}`).classList.add("active");
      });
    });

    // Native file/folder picker buttons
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

    const optionIds = [
      "optFormat", "optVideoCodec", "optHwAccel", "optResolution",
      "optFps", "optEncoderPreset", "optAudioCodec", "optAudioBitrate",
      "optStartTime", "optEndTime", "optSubtitlePath", "optSubtitleStream",
      "optTargetSizeMb", "optVideoBitrate", "optOutputDir",
    ];
    for (const id of optionIds) {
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
