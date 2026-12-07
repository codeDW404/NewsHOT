let csrf = "";
let currentRun = null;
let pollTimer = null;

const $ = (id) => document.getElementById(id);

/* 首次拉取状态前禁用写操作，避免令牌尚未就绪时提交 */
$("generate").disabled = true;
$("save-settings").disabled = true;

/* 主题：跟随系统，允许手动切换并记住选择 */
const THEME_KEY = "newhot-theme";
try {
  const saved = localStorage.getItem(THEME_KEY);
  document.documentElement.dataset.theme = saved || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
} catch (_) {
  document.documentElement.dataset.theme = "light";
}
$("theme-toggle").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem(THEME_KEY, next); } catch (_) { /* 隐私模式下忽略 */ }
});

const dateText = new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "long", day: "numeric", weekday: "long" }).format(new Date());
$("today").textContent = dateText;

const STATUS_LABEL = { running: "生成中", success: "已完成", failed: "失败", pending: "排队中", idle: "空闲" };
const statusLabel = (s) => STATUS_LABEL[s] || s;

const emptyState = (text) => {
  const box = document.createElement("div");
  box.className = "empty";
  box.textContent = text;
  return box;
};

const api = async (path, options = {}, allowTokenRefresh = true) => {
  const makeHeaders = () => {
    const headers = { ...(options.headers || {}) };
    if (csrf) headers["X-CSRF-Token"] = csrf;
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    return headers;
  };
  const response = await fetch(path, { ...options, headers: makeHeaders() });
  const data = await response.json().catch(() => ({}));
  if (response.status === 403 && data.detail === "无效的操作令牌，请刷新页面" && allowTokenRefresh) {
    try {
      const fresh = await fetch("/api/state", { cache: "no-store" }).then((r) => r.json());
      if (fresh.csrf_token) {
        csrf = fresh.csrf_token;
        return await api(path, options, false);
      }
    } catch (_) { /* 无法刷新令牌时沿用原来的错误提示 */ }
  }
  if (!response.ok) throw new Error(data.detail || `请求失败：${response.status}`);
  return data;
};

function setStatus(text, cls = "") {
  const el = $("run-status");
  el.textContent = text;
  el.className = `badge ${cls}`;
  el.setAttribute("aria-label", `任务状态：${text}`);
  const progress = $("progress");
  if (cls === "running") {
    progress.className = "progress running";
  } else if (progress.classList.contains("running")) {
    progress.className = "progress done";
    setTimeout(() => { progress.className = "progress"; }, 500);
  }
}

function renderSources(sources) {
  const enabled = sources.filter((s) => s.enabled).length;
  $("source-count").textContent = `${enabled} / ${sources.length}`;
  $("source-count").title = `已勾选 ${enabled} / ${sources.length}`;

  const box = $("sources");
  box.textContent = "";
  sources.forEach((source) => {
    const row = document.createElement("label");
    row.className = `source${source.enabled ? "" : " off"}`;
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = source.enabled;
    input.addEventListener("change", async () => {
      try {
        await api(`/api/sources/${source.id}`, {
          method: "PUT", body: JSON.stringify({ enabled: input.checked }),
        });
        await refresh();
      } catch (error) {
        input.checked = !input.checked;
        $("settings-message").textContent = error.message;
      }
    });
    const info = document.createElement("div");
    const name = document.createElement("div");
    name.className = "name";
    name.textContent = source.name;
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = `${source.channels.join(" · ")} · 权重 ${source.weight}`;
    info.append(name, meta);
    row.append(input, info);
    box.append(row);
  });
}

function fillSettings(settings) {
  const map = {
    "set-hours": settings.lookback_hours,
    "set-top": settings.top_n,
    "set-domestic": settings.domestic_count,
    "set-international": settings.international_count,
    "set-weather-mode": settings["weather.mode"],
    "set-city": settings["weather.fixed_city"],
    "set-schedule-time": settings["scheduler.time"],
  };
  Object.entries(map).forEach(([id, value]) => { $(id).value = value ?? ""; });
  $("set-translate").checked = settings["translator.enabled"];
  $("set-audio").checked = settings["audio.enabled"];
  $("set-auto-play").checked = settings["audio.auto_play"] !== false;
  $("set-schedule").checked = settings["scheduler.enabled"];
}

function fillAutostart(info) {
  const el = $("set-autostart");
  const supported = !!(info && info.supported);
  el.checked = !!(info && info.enabled);
  el.disabled = !supported;
  el.title = supported ? "登录后后台静默启动，不弹浏览器" : "仅 Windows 支持开机自启动";
}

function renderRuns(runs) {
  const box = $("runs");
  box.textContent = "";
  if (!runs.length) {
    box.append(emptyState("还没有运行记录。生成一期节目后，会出现在这里。"));
    return;
  }
  runs.forEach((run) => {
    const row = document.createElement("div");
    row.className = "run-row";
    const cells = [String(run.id), run.trigger, run.started_at, run.status];
    cells.forEach((text, index) => {
      const cell = document.createElement("span");
      cell.textContent = index === 3 ? statusLabel(text) : text;
      if (index === 3) cell.className = `status badge ${run.status}`;
      row.append(cell);
    });
    box.append(row);
  });
}

function renderFiles(files) {
  const box = $("files");
  box.textContent = "";
  if (!files.length) {
    box.append(emptyState("还没有成品文件。脚本和 MP3 生成后会列在这里。"));
    return;
  }
  files.slice(0, 12).forEach((name) => {
    const row = document.createElement("div");
    row.className = "file-row";
    const label = document.createElement("span");
    label.textContent = name;
    label.title = name;
    const link = document.createElement("a");
    link.href = `/api/files/${encodeURIComponent(name)}`;
    link.textContent = name.endsWith(".mp3") ? "下载 ↓" : "查看 ↗";
    if (!name.endsWith(".mp3")) link.target = "_blank";
    row.append(label, link);
    box.append(row);
  });
}

function formatNewsTime(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit", minute: "2-digit",
  }).format(date);
}

function renderNews(data) {
  const box = $("news-groups");
  box.textContent = "";
  $("news-meta").textContent = data.date ? `${data.date} · ${data.count} 条` : "暂无数据";
  if (!data.items || !data.items.length) {
    box.append(emptyState("还没有入选新闻。生成一期节目后，这里会直接显示新闻列表。"));
    return;
  }
  ["国内", "国际"].forEach((region) => {
    const group = data.items.filter((item) => item.region === region);
    if (!group.length) return;
    const heading = document.createElement("div");
    heading.className = "news-heading";
    heading.textContent = `${region}新闻 · ${group.length}`;
    box.append(heading);
    const list = document.createElement("div");
    list.className = "news-list";
    group.forEach((item, index) => {
      const row = document.createElement("article");
      row.className = "news-item";
      const no = document.createElement("span");
      no.className = "news-no num";
      no.textContent = String(index + 1).padStart(2, "0");
      const body = document.createElement("div");
      body.className = "news-body";
      const title = document.createElement("div");
      title.className = "news-title";
      if (item.url) {
        const link = document.createElement("a");
        link.href = item.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = item.title || "未命名新闻";
        title.append(link);
      } else {
        title.textContent = item.title || "未命名新闻";
      }
      const meta = document.createElement("div");
      meta.className = "news-meta-line";
      [item.source, item.category, formatNewsTime(item.published)].filter(Boolean).forEach((text) => {
        const tag = document.createElement("span");
        tag.textContent = text;
        meta.append(tag);
      });
      body.append(title, meta);
      if (item.summary) {
        const summary = document.createElement("p");
        summary.className = "news-summary";
        summary.textContent = item.summary;
        body.append(summary);
      }
      row.append(no, body);
      list.append(row);
    });
    box.append(list);
  });
}

function setAudioSource(path) {
  if (!path) return;
  const name = String(path).split(/[\\/]/).pop();
  if (!name) return;
  const src = `/api/files/${encodeURIComponent(name)}`;
  const player = $("audio-player");
  if (player.dataset.src !== src) {
    player.src = src;
    player.dataset.src = src;
    player.load();
  }
  $("audio-hint").textContent = `${name} 已载入，默认已用本机播放器播放，可在此重听。`;
}

function renderRun(run) {
  if (!run) return;
  $("log").textContent = run.log || "任务已创建，等待输出…";
  const logBox = $("log");
  logBox.scrollTop = logBox.scrollHeight;
  setStatus(`${statusLabel(run.status)} #${run.id}`, run.status);
  if (run.status === "success" && run.result && run.result.audio_path) {
    setAudioSource(run.result.audio_path);
  }
  if (run.status === "running") {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      try { renderRun(await api(`/api/runs/${run.id}`)); } catch (_) { clearInterval(pollTimer); }
    }, 2000);
  } else if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
    refresh();
  }
}

async function refresh() {
  const state = await api("/api/state");
  csrf = state.csrf_token;
  renderSources(state.sources);
  fillSettings(state.settings);
  fillAutostart(state.autostart);
  renderRuns(state.runs);
  renderFiles(state.files);
  try { renderNews(await api("/api/news")); } catch (_) { /* 新闻列表失败不影响其他区块 */ }
  $("generate").disabled = !!state.current_run_id;
  $("save-settings").disabled = false;
  if (state.current_run_id) {
    currentRun = state.runs.find((r) => r.id === state.current_run_id);
    if (currentRun && currentRun.status === "running") renderRun(currentRun);
    else setStatus("空闲");
  } else {
    setStatus("空闲");
  }
}

$("generate").addEventListener("click", async () => {
  const payload = {
    hours: Number($("run-hours").value) || 24,
    top_n: Number($("run-top").value) || 20,
    demo: $("run-demo").checked,
    audio: $("run-audio").checked,
    translate: $("run-translate").checked,
  };
  if ($("run-city").value.trim()) payload.city = $("run-city").value.trim();
  if ($("run-tag").value.trim()) payload.tag = $("run-tag").value.trim();
  $("run-message").textContent = "任务已提交…";
  try {
    const data = await api("/api/run", {
      method: "POST", body: JSON.stringify(payload),
      headers: { "Idempotency-Key": `${Date.now()}-${Math.random().toString(36).slice(2)}` },
    });
    $("run-message").textContent = `任务 #${data.run_id} 已启动`;
    $("generate").disabled = true;
    renderRun(await api(`/api/runs/${data.run_id}`));
  } catch (error) {
    $("run-message").textContent = error.message;
  }
});

$("save-settings").addEventListener("click", async () => {
  const payload = {
    lookback_hours: Number($("set-hours").value) || 24,
    top_n: Number($("set-top").value) || 20,
    domestic_count: Number($("set-domestic").value) || 10,
    international_count: Number($("set-international").value) || 10,
    "weather.mode": $("set-weather-mode").value,
    "weather.fixed_city": $("set-city").value.trim() || "北京",
    "scheduler.time": $("set-schedule-time").value.trim() || "07:00",
    "translator.enabled": $("set-translate").checked,
    "audio.enabled": $("set-audio").checked,
    "audio.auto_play": $("set-auto-play").checked,
    "scheduler.enabled": $("set-schedule").checked,
  };
  try {
    await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
    $("settings-message").textContent = "已保存";
    await refresh();
  } catch (error) {
    $("settings-message").textContent = error.message;
  }
});

$("set-autostart").addEventListener("change", async (event) => {
  const el = event.target;
  const next = el.checked;
  try {
    const result = await api("/api/autostart", {
      method: "PUT", body: JSON.stringify({ enabled: next }),
    });
    el.checked = result.enabled;
    $("autostart-message").textContent = next
      ? "已开启：登录后自动后台运行"
      : "已关闭开机自启动";
  } catch (error) {
    el.checked = !next;
    $("autostart-message").textContent = error.message;
  }
});

$("refresh").addEventListener("click", () => refresh().catch((e) => setStatus(e.message, "failed")));

/* 回到顶部：滚过一屏后出现 */
const backTop = $("back-top");
backTop.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));
const onScroll = () => backTop.classList.toggle("shown", window.scrollY > window.innerHeight * 1.2);
window.addEventListener("scroll", onScroll, { passive: true });
onScroll();

/* 侧栏与移动标签的当前分区跟随滚动 */
const navLinks = Array.from(document.querySelectorAll("[data-nav]"));
const sectionIds = ["stage", "news", "sources", "settings", "archive"];
const sections = sectionIds.map((id) =>
  id === "sources" ? document.getElementById("sources-panel") : document.getElementById(id)
);
const onSectionScroll = () => {
  const marker = window.scrollY + window.innerHeight * 0.3;
  let active = "stage";
  sections.forEach((section, index) => {
    if (section && section.offsetTop <= marker) active = sectionIds[index];
  });
  navLinks.forEach((link) => link.classList.toggle("is-active", link.dataset.nav === active));
};
window.addEventListener("scroll", onSectionScroll, { passive: true });
onSectionScroll();

refresh().catch((error) => setStatus(error.message, "failed"));
