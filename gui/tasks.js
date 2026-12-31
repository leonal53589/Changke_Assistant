// All assignment content, including model output, is rendered as plain text.
const homework = (() => {
  const byId = id => document.getElementById(id);
  const statuses = {
    pending: ["待同步", ""],
    ready: ["待生成", "running"],
    generated: ["已生成", "generated"],
    blocked: ["待补充", "blocked"],
    error: ["处理失败", "error"],
    submitting: ["提交中", "running"],
    submitted: ["已提交", "complete"],
    uncertain: ["待核实", "error"],
    inactive: ["已移出", ""],
  };
  const filters = {
    active: task => !filters.archive(task),
    generated: task => task.status === "generated",
    attention: task => filters.active(task) && (!!task.last_error || task.files_changed ||
      flow.waiting(jobFor(task)) || ["blocked", "error", "uncertain"].includes(task.status)),
    archive: task => ["submitted", "inactive"].includes(task.status),
  };
  const emptyBoard = () => ({ tasks: [], busy: false, last_sync: "", ai_ready: false });
  let board = emptyBoard();
  let filter = "active", selected = null, section = "", editing = false;
  let refreshTimer, generation = 0, sending = false, loaded = false;
  const drafts = new Map(), pending = new Map();
  const canTranscribe = (task, indices = []) => ["gemini","antigravity","deepseek","api"].includes(taskAI(task).engine) &&
    (task.has_images || indices.some(i => task.scanned_files?.includes(task.files[i]) ||
      /\.(png|jpe?g|webp|gif|bmp|tiff?)$/i.test(task.files[i])));
  const needsText = (task, indices) => canTranscribe(task,indices) &&
    !["native","ocr"].includes(taskAI(task).vision);
  const jobFor = task => board.jobs?.find(job=>job.id === task.id);
  const jobLabel = job => job.engine === "api" ? "兼容 API · " + job.label : job.label;
  const engineSummary = () => [engines[currentEngine()], board[currentEngine()+"_model"]].filter(Boolean).join(" · ");
  const engines = { codex: "Codex CLI", antigravity: "Antigravity CLI", gemini: "Gemini CLI",
    deepseek: "DeepSeek API", api: "兼容 API", off: "仅同步" };
  const running = task => board.busy && board.running_id === task.id;
  const effortNames = new Map(Object.entries({
    off: "关闭", none: "关闭", minimal: "最低", low: "低", medium: "中", high: "高",
    xhigh: "超高", max: "最高", ultra: "极高", persistent: "持续"
  }));
  const modelDrafts = new Map();
  const modelEngines = Object.keys(engines).filter(key => key !== "off");
  const apiEfforts = ["minimal","low","medium","high","xhigh"];
  const keyEngines = ["deepseek", "gemini"];
  const currentEngine = () => board.engine || (board.ai_ready ? "api" : "off");
  const routeLabel = () => board.smart_routing && currentEngine() !== "off" ?
    "智能路由（" + (board.route_engines || []).map(k=>engines[k]).join("、") + "）" : "";
  const canAutomate = () => routeLabel() ? board.route_ready ?? board.ai_ready : board.ai_ready;
  const taskAI = task => task.effective_ai || {
    engine:currentEngine(), ready:board.ai_ready, label:engineSummary(),
  };
  const hasDraft = () => modelDrafts.has(currentEngine());
  let displayedEngine = "";
  const courseColors = ["#7c7ae4", "#3eaa95", "#ed9567", "#528dce", "#d782a1", "#a986de", "#37a4c7", "#c19b52"];
  const courseColor = new Map();
  const read = () => ({board, selected, disabled:!loaded || sending || board.busy,
    locked:!loaded || sending || board.accept_queue === false});
  const annotations = reportAnnotations({read, text, refresh, showSection});
  const skills = skillManager({read, text, engines});
  const workspace = studentWorkspace({
    read, text, icon, formatDate, action, taskAI, engines, selectOptions, effortLabel, showSection, jobFor, jobLabel, apiEfforts,
    annotations
  });
  const flow = taskFlow({read, text, action, locate, showSection, jobFor, jobLabel, formatDate, promptJob:workspace.promptJob});

  for (const tab of document.querySelectorAll("header nav button")) {
    tab.onclick = () => {
      for (const other of document.querySelectorAll("header nav button")) {
        other.setAttribute("aria-pressed", other === tab);
        byId(other.getAttribute("aria-controls")).hidden = other !== tab;
      }
    };
  }

  function text(tag, value, className = "") {
    const el = document.createElement(tag);
    el.className = className;
    el.textContent = value;
    return el;
  }

  function icon(pathData) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", pathData);
    svg.append(path);
    svg.setAttribute("class", "icon");
    svg.setAttribute("viewBox", "0 0 24 24");
    return svg;
  }

  const dateFormat = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false
  });
  function timestamp(value) {
    if (!value) return NaN;
    const iso = value.replace(" ", "T");
    return Date.parse(iso.includes("T") && !/(?:Z|[+-]\d\d:?\d\d)$/i.test(iso) ? iso + "+08:00" : iso);
  }
  function formatDate(value, short = false) {
    const time = timestamp(value);
    if (isNaN(time)) return "";
    const full = dateFormat.format(time);
    return short ? full.slice(5) : full;
  }

  function deadline(task, el, compact = false) {
    const formatted = formatDate(task.due_at, compact);
    const remaining = timestamp(task.due_at) - Date.now();
    const active = filters.active(task);
    const expired = active && remaining <= 0;
    const soon = active && remaining > 0 && remaining <= 86400000;
    el.textContent = !formatted ? "未设截止时间" : expired ? `已截止 · ${formatted}` :
      compact ? formatted : `${formatted} 截止`;
    el.className = expired ? "task-overdue" : soon ? "task-due-soon" : "";
    el.title = formatted ? formatDate(task.due_at) + " 截止（北京时间）" : "";
    if (compact && formatted) el.prepend(icon("M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2"));
  }

  function badge(task, target) {
    const job = jobFor(task);
    const [label, color] = running(task) ? ["生成中", "running"] :
      job?.status === "queued" ? ["排队中","running"] :
      flow.waiting(job) && job.resumable ? ["可继续","blocked"] :
      task.status === "generated" && task.files_changed ? ["文件有变动", "blocked"] :
      task.status === "blocked" && task.can_generate === false
      ? ["仅查看", ""] : statuses[task.status] || ["待核实", "error"];
    target.className = "task-label " + color;
    target.textContent = label;
  }

  function taskRow(task) {
    const row = text("button", "", "task-row");
    if (!courseColor.has(task.course)) courseColor.set(task.course, courseColors[courseColor.size % courseColors.length]);
    row.style.setProperty("--course-color", courseColor.get(task.course));
    row.setAttribute("aria-current", task.id === selected?.id);
    const title = text("span", task.title);
    const status = text("span", "");
    const due = text("time", "");
    badge(task, status);
    deadline(task, due, true);
    const top = text("span", ""), bottom = text("span", "");
    top.append(title, status);
    bottom.append(text("span", task.course), due);
    row.append(top, bottom);
    row.title = task.title;
    row.onclick = () => {
      for (const entry of byId("taskList").children) entry.setAttribute("aria-current", row === entry);
      showDetail(task);
    };
    return row;
  }

  function matchingTasks() {
    const course = byId("taskCourse").value;
    const query = byId("taskSearch").value.trim().toLowerCase();
    return board.tasks.filter(task =>
      (!course || task.course === course) && (task.title + " " + task.course).toLowerCase().includes(query));
  }

  function renderList(resetScroll = false) {
    const course = byId("taskCourse").value, query = byId("taskSearch").value.trim();
    const matching = matchingTasks();
    for (const tab of byId("taskFilter").children) {
      tab.setAttribute("aria-pressed", tab.dataset.filter === filter);
      tab.firstElementChild.textContent = matching.filter(filters[tab.dataset.filter]).length;
    }
    const tasks = matching.filter(filters[filter]);
    const list = byId("taskList");
    const scroll = resetScroll ? 0 : list.scrollTop;
    const previous = tasks.find(task => task.id === selected?.id);
    showDetail(previous || tasks[0] || null);
    list.replaceChildren(...tasks.map(taskRow));
    list.scrollTop = scroll;
    if (!tasks.length) {
      const searching = course || query;
      const blank = !board.tasks.length && !board.last_sync;
      const title = searching ? "没有匹配的作业" : blank ? board.busy ? "正在同步作业…" : "等待同步" :
        { active: "暂无待办作业", generated: "还没有生成作业", attention: "暂无异常作业", archive: "暂无归档记录" }[filter];
      list.append(text("div", title, "empty-state"));
      byId("taskEmpty").querySelector("h2").textContent = title;
      byId("taskEmpty").querySelector("p").textContent = searching ? "请更换课程或搜索词。" :
        filter === "archive" ? "已提交或已移出待办的作业会保留在这里。" :
        filter === "generated" ? "从「待办」中选择一份作业，生成的文件可以在这里找到。" :
        filter !== "active" ? "切换到「待办」查看其他作业。" :
        board.busy ? "同步完成后将在这里显示作业要求和资料。" : "点击「立即同步」从荔园畅课获取最新待办。";
    }
  }

  function showSection(name) {
    section = name;
    for (const tab of document.querySelectorAll("[data-section]")) {
      tab.setAttribute("aria-pressed", tab.dataset.section === section);
    }
    for (const [name, id] of Object.entries({
      report:"taskReport", requirements:"taskBrief", materials:"taskMaterials", files:"taskFiles", runs:"taskRuns",
    })) byId(id).hidden = section !== name;
    byId("taskContent").scrollTop = 0;
  }

  // Keep all platform and model text inert, including links in Markdown.
  function renderDocument(source) {
    const preview = byId("taskPreview");
    if (preview.source === source) return;
    preview.source = source;
    const parts = [], lines = source.split(/\r?\n/);
    let paragraph = [], code = false;
    function flush() {
      if (!paragraph.length) return;
      parts.push(text(code ? "pre" : "p", paragraph.join("\n")));
      paragraph = [];
    }
    for (const line of lines) {
      const heading = line.match(/^(#{1,4})\s+(.+)$/);
      if (line.startsWith("```")) {
        flush();
        code = !code;
      } else if (code) {
        paragraph.push(line);
      } else if (heading) {
        flush();
        parts.push(text(heading[1].length < 3 ? "h3" : "h4", heading[2]));
      } else if (!line.trim()) {
        flush();
      } else paragraph.push(line);
    }
    flush();
    preview.replaceChildren(...parts);
  }

  function showDetail(task) {
    const sameTask = selected && task && selected.id === task.id;
    const changed = !selected || !task || selected.id !== task.id ||
      selected.version !== task.version || selected.status !== task.status;
    if (changed && byId("taskActions").contains(document.activeElement)) document.activeElement.blur();
    selected = task;
    byId("taskEmpty").hidden = !!task;
    byId("taskDetail").hidden = !task;
    if (!task) {
      workspace.reset();
      return renderRun();
    }
    byId("taskCourseName").textContent = task.course;
    byId("taskTitle").textContent = task.title;
    deadline(task, byId("taskDue"));
    badge(task, byId("taskStatus"));
    const platform = {submitted:"已提交", pending:"未查到提交", draft:"有草稿", unverified:"待核实"};
    byId("platformBar").hidden = task.kind !== "homework";
    byId("platformStatus").textContent = "畅课 · " + (platform[task.platform_status] || "未核对");
    byId("platformStatus").title = task.platform_checked_at ? "核对时间 " + formatDate(task.platform_checked_at) : "";
    byId("historyOpen").hidden = !task.history?.length || task.can_generate === false || !["generated","blocked"].includes(task.status);
    byId("lastFailure").textContent = task.last_error || "";
    byId("lastFailure").hidden = !task.last_error || task.message === task.last_error;
    const message = byId("taskMessage");
    const routine = ["资料已同步，等待 AI 生成。", "资料已同步，等待生成。", "作业文件已生成，可查看或继续修改。"];
    message.textContent = routine.includes(task.message) ? "" : task.message || "";
    message.hidden = !message.textContent;
    message.className = "task-notice " + (statuses[task.status]?.[1] || "");
    byId("taskRequirements").textContent = task.description || "平台未提供文字说明，请查阅作业附件。";
    byId("fileChange").hidden = !task.files_changed;
    byId("fileChange").textContent = "本版文件已更改或缺失，原执行记录仅供参考。" +
      (filters.active(task) && task.can_generate !== false ? "请在「交付文件」重新定稿，或重新生成。" : "");
    renderDocument(task.preview || "暂无报告可预览。");
    const version = byId("taskVersion");
    version.hidden = !task.model && (!task.version || !task.files.length);
    version.textContent = [task.model || engines[task.engine], task.version && "版本 " + task.version.slice(0, 8),
      formatDate(task.updated_at)].filter(Boolean).join("  ·  ");
    version.title = task.version || "";
    byId("taskChecks").hidden = !task.checks.length;
    byId("taskChecks").querySelector("summary").textContent = "生成提示（" + task.checks.length + "）";
    byId("taskChecks").querySelector("ul").replaceChildren(...task.checks.map(c => text("li", c)));
    byId("taskFolder").hidden = !task.folder;
    byId("taskFolder").title = task.folder || "";
    workspace.render(task, changed);
    if (changed) {
      byId("generationNotice").open = false;
      const initial = task.finalized ? "files" : task.preview || task.checks.length ? "report" :
        !task.description && task.materials.length ? "materials" : "requirements";
      showSection(sameTask && ["materials","files","runs"].includes(section) ? section : initial);
      byId("taskChecks").open = task.status !== "generated";
      editing = false;
      byId("confirmTranscript").checked = false;
      byId("taskFeedback").value = drafts.get(task.id) || "";
    }
    renderControls();
  }

  function effortLabel(value) {
    return effortNames.has(value) ? effortNames.get(value) + " · " + value : value;
  }

  // A poll or re-detection must not reset a draft or close a native selection menu.
  function selectOptions(select, options, value) {
    const valid = options.some(([id]) => id === value);
    if (!valid) options.push([value, value + "（不可用）"]);
    const changed = options.length !== select.length || options.some(([id, label], i) =>
      select.options[i].value !== id || select.options[i].text !== label);
    if (changed) {
      select.replaceChildren(...options.map(([id, label]) => new Option(label, id)));
      if (!valid) select.lastElementChild.disabled = true;
    }
    if (select.value !== value) select.value = value;
    return valid;
  }

  function renderModelSettings(active, disabled) {
    const panel = byId("codexSettings");
    panel.hidden = !modelEngines.includes(active);
    if (panel.hidden) return;
    const models = board[active + "_models"] || [];
    const codex = active === "codex", api = active === "api";
    const saved = { model: (api ? board.api_custom_model : board[active + "_model"]) || "", effort: board[active + "_effort"] || "" };
    const draft = modelDrafts.get(active);
    if (draft?.model.trim() === saved.model && draft.effort === saved.effort) modelDrafts.delete(active);
    const {model, effort} = draft || saved;
    const current = api ? {efforts:apiEfforts} : models.find(m => m.id === model);
    const modelSelect = byId("codexModel"), effortSelect = byId("codexEffort");
    const apiInput = byId("apiModel");
    modelSelect.hidden = api;
    apiInput.hidden = !api;
    if (api) {
      apiInput.placeholder = board.api_env_model ? "默认 · " + board.api_env_model : "请输入服务支持的模型名";
      if (apiInput.value !== model) apiInput.value = model;
    }
    const options = models.map(m => [m.id, m.name || m.id]);
    if (codex) options.unshift(["", "Codex 默认"]);
    const modelValid = api ? !!(model.trim() || board.api_env_model) : selectOptions(modelSelect, options, model);
    const defaultLabel = api ? "模型默认" : !model ? "先选择具体模型" :
      current?.default_effort ? "默认 · " + effortLabel(current.default_effort) : "模型默认";
    const effortValid = selectOptions(effortSelect, [["", defaultLabel],
      ...(current?.efforts || []).filter(Boolean).map(level => [level, effortLabel(level)])], effort);
    const invalid = !modelValid || !effortValid;
    const note = byId("codexModelsNote");
    note.textContent = api && !modelValid ? "请填写服务支持的模型名，或配置环境变量 CHANGKE_AI_MODEL。" :
      invalid ? "所选模型或强度不可用，请重新选择。" : api ?
      "仅在服务支持 reasoning_effort 时指定推理强度。默认不发送此参数。" : board[active + "_models_note"] || "";
    note.hidden = !note.textContent;
    note.classList.toggle("invalid", invalid);
    const locked = disabled || (codex && !board.codex_ready);
    apiInput.disabled = modelSelect.disabled = locked;
    modelSelect.title = model || "跟随 Codex 默认设置";
    effortSelect.disabled = locked || !current || (!current.efforts?.length && !effort);
    byId("modelReset").hidden = !hasDraft();
    byId("modelReset").disabled = disabled;
    byId("codexSave").disabled = locked || invalid || (!hasDraft() && !(board[active + "_ready"] && !board.ai_ready));
    byId("codexCurrent").textContent = (hasDraft() ? "尚未保存 · 当前 " : "当前 · ") +
      (saved.model || api && board.api_env_model ? (saved.model || board.api_env_model) + " · " +
        (saved.effort || "模型默认") : codex ? "Codex 默认" : "需重选");
  }

  function clearKeyInput() {
    byId("providerKey").value = "";
    byId("keyResult").textContent = "";
    byId("keyResult").hidden = true;
  }

  function renderEngine(disabled) {
    const info = byId("modelInfo"), active = currentEngine();
    const engine = engines[active] || "生成引擎";
    const ready = board[active + "_ready"];
    const chosen = board[active + "_model"], effort = board[active + "_effort"];
    if (active !== displayedEngine) {
      displayedEngine = active;
      clearKeyInput();
    }
    renderModelSettings(active, disabled);
    const details = chosen ? " · " + chosen + (effort ? " · " + (effortNames.get(effort) || effort) : "") : "";
    const mode = active === "off" ? "" : hasDraft() ? " · 待保存" : !canAutomate() ?
      routeLabel() ? " · 无可用引擎" : ready ? " · 需重选" : " · 未连接" : board.auto_generate ? " · 自动" : "";
    info.querySelector("span").textContent = routeLabel() ? "智能路由" + mode :
      engine + mode + (board.ai_ready ? details : "");
    info.title = [routeLabel(), engine + details + mode, "打开 AI 设置"].filter(Boolean).join(" · ");
    info.classList.toggle("off", !canAutomate());
    info.classList.toggle("muted", active === "off");
    byId("engineOpen").disabled = !loaded;
    byId("engineStatus").parentElement.classList.toggle("off", !ready);
    byId("engineStatus").parentElement.classList.toggle("muted", active === "off");
    byId("engineStatus").textContent = active === "off" ? "仅同步课程和待办，已有作业文件与历史版本会保留。" :
      active === "api" && board.api_available && !ready ? "已配置 API 地址，请填写模型名。" :
      board[active + "_status"] || (ready ? board[active + "_model"] || "已连接" : "未连接");
    if (ready && active !== "off") {
      byId("engineStatus").textContent += board.test_result ? " · 测试已通过" : " · 未在线验证";
    }
    for (const item of document.querySelectorAll("#engineOptions input")) {
      item.checked = item.value === active;
      item.disabled = disabled || (item.value === "api" && !(board.api_available || board.api_ready));
    }
    const keyVisible = keyEngines.includes(active);
    byId("providerKeyPanel").hidden = !keyVisible;
    if (keyVisible) {
      const gemini = active === "gemini";
      const label = (gemini ? "Gemini" : "DeepSeek") + " API Key";
      const input = byId("providerKey");
      input.setAttribute("aria-label", label);
      input.placeholder = "输入 " + label + (gemini ? "（可选）" : "");
      input.disabled = disabled;
      byId("keyNote").textContent = (gemini ? "默认复用 Gemini CLI 的 Google 登录。清除后恢复此方式。" : "") +
        "输入的密钥仅本次运行有效，退出即清除。";
      byId("keyApply").disabled = disabled || !input.value.trim();
      byId("keyClear").disabled = disabled;
    }
    byId("engineDetect").hidden = !["codex", "gemini", "antigravity"].includes(active);
    byId("engineDetect").disabled = disabled;
    const cancelTest = !!(board.testing && board.can_cancel);
    byId("cancelTest").hidden = !cancelTest;
    byId("cancelTest").disabled = !loaded || sending;
    byId("engineTest").hidden = active === "off" || cancelTest;
    byId("engineTest").disabled = disabled || hasDraft() || !board.ai_ready || !!byId("providerKey").value;
    const result = byId("testResult");
    const working = board.busy && !board.running_id && !board.queue_total;
    result.textContent = working ? board.progress || "正在处理…" : board.test_result || "";
    result.hidden = !result.textContent || active === "off";
    byId("engineGuide").textContent = active === "codex" && !ready ? "安装 Codex CLI 后，在终端运行 codex login 登录，再点「重新检测」。" :
      active === "antigravity" ? (ready ?
        "通过 agy 使用 Google 登录。仅发送文本，含图片的题目请开启本地 OCR 或补充转录。测试连接会消耗模型额度。" :
        "安装 Antigravity CLI 后，在终端执行 agy login，再点「重新检测」。可用 agy login --status 查看登录状态。") :
      active === "gemini" && !ready ? "在终端运行 gemini 完成登录，再点「重新检测」。" :
      active === "api" ? "通过环境变量 CHANGKE_AI_BASE_URL 和 CHANGKE_AI_KEY 配置地址与密钥，重启后生效。模型名留空时使用 CHANGKE_AI_MODEL。" : "";
    byId("autoGenerate").disabled = disabled || ((!canAutomate() || hasDraft() || !!byId("providerKey").value) && !board.auto_generate);
    byId("autoGenerate").checked = !!board.auto_generate;
  }

  // The key is passed only to its dedicated RPC. Never retain raw input or echo backend errors.
  async function setKey(clear) {
    const engine = currentEngine();
    if (!keyEngines.includes(engine) || sending || !loaded || board.busy) return;
    const input = byId("providerKey");
    if (!clear && !input.value.trim()) return;
    const current = ++generation;
    clearTimeout(refreshTimer);
    sending = true;
    actionError = "";
    renderControls();
    const result = byId("keyResult");
    let success = false;
    try {
      const api = window.pywebview.api;
      const value = clear ? "" : input.value.trim();
      input.value = "";
      const response = engine === "gemini" ? await api.set_gemini_key(value) : await api.set_deepseek_key(value);
      success = response?.success === true;
    } catch {
      success = false;
    } finally {
      if (current === generation) {
        sending = false;
        if (byId("modelHelp").open && displayedEngine === engine) {
          result.textContent = success ? clear ? "已清除本次运行输入的密钥。" : "密钥已应用，可测试连接。" :
            clear ? "清除密钥失败，请重试。" : "密钥未应用，请检查格式后重试。";
          result.classList.toggle("error", !success);
          result.hidden = false;
        }
        refresh();
      }
    }
  }

  function renderRun() {
    const visible = board.busy && (board.can_cancel || board.running_id || board.queue_total);
    byId("taskRun").hidden = !visible;
    if (!visible) return;
    const task = board.tasks.find(t => t.id === board.running_id);
    byId("queuePosition").textContent = board.queue_total && board.queue_index
      ? `正在生成 ${board.queue_index} / ${board.queue_total}` : "正在处理";
    const progress = board.progress || "准备作业资料";
    const title = task && !progress.includes(task.title) ? task.title + " · " : "";
    byId("runProgress").textContent = title + progress;
    byId("runProgress").title = title + progress;
    byId("locateRun").hidden = !task || task.id === selected?.id;
    byId("cancelRun").hidden = !board.can_cancel;
    byId("cancelRun").disabled = sending || !loaded;
  }

  function canSubmit(task) {
    return task?.kind === "homework" && task.status === "generated" && task.can_generate !== false &&
      !!task.version && !!task.files.length && !task.files_changed && !task.sync_error && !task.plan?.overdue &&
      !["draft","submitted","unverified"].includes(task.platform_status);
  }

  function renderControls() {
    const disabled = !loaded || sending || board.busy;
    annotations.update();
    skills.update();
    renderEngine(disabled);
    workspace.policies(disabled);
    renderRun();
    flow.render();
    const preventStart = hasDraft();
    const auto = currentEngine() !== "off" && (board.auto_generate ||
      Object.values(board.course_policies || {}).includes("auto"));
    byId("taskAuto").disabled = disabled || (preventStart && auto && !board.auto);
    byId("taskAuto").checked = !!board.auto;
    byId("taskSync").disabled = disabled || (preventStart && auto);
    byId("homeSync").disabled = byId("taskSync").disabled;
    byId("checkReceipt").disabled = byId("historyOpen").disabled = disabled;
    const batch = canAutomate() || board.tasks.some(t=>t.effective_ai?.ready);
    byId("taskBatch").hidden = !batch;
    byId("taskBatch").disabled = disabled || preventStart;
    byId("taskSync").classList.toggle("busy", board.busy && byId("taskRun").hidden);
    byId("taskSync").classList.toggle("btn-primary", !batch);
    byId("taskSync").classList.toggle("btn-secondary", batch);
    byId("taskSync").querySelector("span").textContent = auto ? "同步并生成" : "立即同步";
    byId("homeSync").querySelector("span").textContent = byId("taskSync").querySelector("span").textContent;
    if (!selected) return;
    const generated = selected.status === "generated";
    const editable = selected.kind === "homework" && selected.can_generate !== false &&
      ["ready", "blocked", "error", "generated"].includes(selected.status);
    const ai = taskAI(selected), generate = editable && ai.ready;
    const unsaved = preventStart && !selected.ai_override;
    if (!generate) editing = false;
    byId("taskActions").hidden = !editable;
    byId("taskFeedback").hidden = !editing || !generate;
    byId("taskEdit").hidden = !generate;
    byId("taskEdit").textContent = editing ? "取消" : selected.files.length ? "继续修改" : "补充说明";
    byId("taskGenerate").hidden = !generate || (generated && !editing);
    const notice = byId("generationNotice");
    notice.hidden = byId("taskGenerate").hidden;
    const names = selected.materials.map(v=>v.split(/[\\/]/).pop());
    const personal = selected.personal || [], revision = editing && selected.files.length;
    const revisions = revision ? workspace.baseFiles() : [];
    const inputs = personal.length ? "及 " + personal.length + " 份个人材料" : "";
    notice.querySelector("summary").textContent = engines[ai.engine] + " 将接收作业资料" + inputs + "，可能产生费用 · 查看范围";
    const namesOf = items => items.map(path=>path.split(/[\\/]/).pop()).join("、");
    const canType = canTranscribe(selected, revisions);
    const transcribing = canType && editing && byId("confirmTranscript").checked;
    const imageNotice = transcribing ? "仅发送文字转录，不发送原图。" :
      ai.vision === "native" ? "将发送筛选后的图片供模型读取。" :
      ai.vision === "ocr" ? "将发送本地 OCR 提取的文字。" : "";
    notice.querySelector("p").textContent = [selected.course + " · " + selected.title,ai.label,ai.reason,
      "发送作业要求、相关课件节选、补充要求、配置的署名及本题附件内容。",
      imageNotice,
      names.length ? "作业附件：" + names.join("、") : "本题无附件。",
      personal.length ? "个人材料：" + namesOf(personal) : "",
      revisions.length ? "参考现有文件：" + namesOf(revisions.map(i=>selected.files[i])) : "",
      selected.plan?.tags?.length ? "需核实：" + selected.plan.tags.join("、") : "",
      names.some(n => /\.doc$/i.test(n)) ? "旧版 Word 文档可能无法保留原排版，请核对模板。" : ""].filter(Boolean).join("\n");
    const engineLabel = ai.engine === "api" ? "用 API 生成" :
      modelEngines.includes(ai.engine) ? "用 " + engines[ai.engine].split(" ")[0] + " 生成" : "生成作业";
    const job = jobFor(selected);
    byId("taskGenerate").textContent = running(selected) ? "正在生成…" : job?.status === "queued" ? "等待生成" :
      flow.waiting(job) ? "从头生成" : selected.status === "ready" ? engineLabel : "重新生成";
    const showFilesAction = generated && editable && !editing;
    const direct = board.live === true && canSubmit(selected);
    byId("taskSubmit").hidden = !showFilesAction || !direct;
    byId("goSubmit").hidden = !showFilesAction || direct || !!selected.files_changed;
    byId("reviewFiles").hidden = !showFilesAction || !selected.files_changed;
    byId("platformOpen").hidden = !byId("goSubmit").hidden;
    for (const button of byId("taskActions").querySelectorAll("button")) button.disabled = disabled;
    const transcript = generate && (needsText(selected, revisions) || transcribing);
    byId("transcriptRow").hidden = !editing || !canType;
    const enqueued = flow.active(job) || running(selected);
    const enqueue = byId("enqueueTask");
    enqueue.hidden = !generate || editing || selected.status !== "ready" || !!personal.length || transcript ||
      enqueued || flow.waiting(job);
    enqueue.disabled = read().locked || unsaved;
    enqueue.className = board.busy ? "btn-primary" : "btn-secondary";
    if (!enqueue.hidden && board.busy && !read().locked) byId("taskGenerate").hidden = true;
    byId("taskGenerate").className = flow.waiting(job) ? "btn-secondary" : "btn-primary";
    workspace.controls(editable, !!revision, renderControls);
    byId("taskGenerate").disabled = disabled || unsaved || enqueued ||
      (transcript && !(editing && byId("confirmTranscript").checked && byId("taskFeedback").value.trim()));
    byId("taskFeedback").disabled = sending;
    const hint = byId("actionHint");
    hint.classList.toggle("live", showFilesAction && direct);
    hint.textContent = unsaved && (editing || !generated) ? "请先保存或撤销 AI 设置更改。" :
      transcript && (editing || !generated) ? "请勾选并补充图中文字，或在 AI 设置中开启读图。" :
      enqueued ? "可在队列查看进度。" :
      flow.waiting(job) && (editing || !generated) ? "从头生成将替换已有进度。" :
      board.busy && !enqueue.hidden && !read().locked ? "加入后将按顺序自动生成。" :
      canType && imageNotice && !generated ? imageNotice :
      revision ? revisions.length ? "参考已选内容修改。" : "重新从要求和材料生成。" :
      editing ? "新版本会单独保存。" :
      generated && selected.files_changed ? "文件有变动，请重新定稿或生成。" :
      generated ? direct ? "确认提交后会上传到畅课。" : selected.files.length + " 个文件已保存在本机。" :
      !ai.ready ? ai.error || "请在 AI 设置中连接生成引擎，或为本题指定模型。" :
      "生成后可预览、修改和查看文件。";
  }

  function renderBoard(data) {
    const tasksChanged = !loaded || !data.tasks.length || board.running_id !== data.running_id ||
      JSON.stringify(board.tasks) !== JSON.stringify(data.tasks) || JSON.stringify(board.jobs) !== JSON.stringify(data.jobs);
    loaded = true;
    board = data;
    overview.render(data);
    if (!board.busy) {
      for (const t of board.tasks) {
        const started = pending.get(t.id);
        if (started && started.version !== t.version && !t.last_error && t.files?.length &&
            drafts.get(t.id) === started.draft) drafts.delete(t.id);
      }
      pending.clear();
    }
    byId("taskWelcome").hidden = true;
    byId("taskBoard").hidden = false;
    byId("taskMode").hidden = !board.live;
    const progress = byId("taskProgress");
    progress.textContent = board.busy && !board.can_cancel && !board.running_id && !board.queue_total
      ? board.progress || "处理作业中…" :
      board.last_sync ? "上次同步 " + formatDate(board.last_sync, true) : "尚未同步";
    progress.title = progress.textContent;
    if (tasksChanged) {
      const picker = byId("taskCourse"), course = picker.value;
      const names = [...new Set(board.tasks.map(task => task.course))];
      picker.replaceChildren(new Option("全部课程", ""), ...names.map(name => new Option(name, name)));
      if (names.includes(course)) picker.value = course;
      const next = board.tasks.find(task => task.id === selected?.id);
      if (next && filters[filter](selected) && !filters[filter](next)) {
        filter = filters.archive(next) ? "archive" : "active";
      }
      renderList();
    }
    renderControls();
  }

  let actionError = "";
  function showError(error) {
    for (const id of ["taskError", "engineError","homeError"]) {
      const notice = byId(id);
      const next = error || actionError || board.error ||
        (id === "homeError" && board.reminder_warning ? "桌面通知不可用，请检查系统权限或导出日历。" : "");
      if (notice.textContent !== next && next && id === "engineError" && byId("modelHelp").open) {
        byId("modelHelp").querySelector(".engine-body").scrollTop = 0;
      }
      notice.textContent = next;
      notice.hidden = !notice.textContent;
    }
  }

  // Ignore in-flight responses from an earlier login or action.
  async function refresh() {
    const current = ++generation;
    clearTimeout(refreshTimer);
    try {
      const data = await window.pywebview.api.homework_state();
      if (current !== generation) return;
      renderBoard(data);
      showError();
    } catch {
      if (current !== generation) return;
      loaded = false;
      renderControls();
      const message = "无法获取作业状态，正在重试。请检查网络和登录状态。";
      if (byId("taskBoard").hidden) welcome("无法载入作业", message, true);
      else showError(message);
    } finally {
      if (current === generation) refreshTimer = setTimeout(refresh, board.busy ? 1200 : 6000);
    }
  }

  async function action(name, task = null, feedback = "") {
    if (sending || !loaded || (board.busy && !["cancel","enqueue","dequeue"].includes(name))) return;
    const current = ++generation;
    clearTimeout(refreshTimer);
    sending = true;
    actionError = "";
    renderControls();
    try {
      const api = window.pywebview.api;
      const response = name === "import" ? await api.homework_import(task.id, task.version, feedback) :
        name.endsWith("_settings") ? await api.homework_action(name,
          name === "api_settings" ? byId("apiModel").value.trim() : byId("codexModel").value, byId("codexEffort").value, "") :
        await api.homework_action(name, task?.id || "", task?.version || "", feedback);
      if (current !== generation) return;
      if (response.cancelled) return false;
      if (!response.success) {
        actionError = response.error || "操作失败，请稍后重试。";
        workspace.error(actionError);
        if (byId("manage").open) byId("manageHint").textContent = actionError;
        return false;
      } else if (name === "auto_generate_on") {
        byId("modelHelp").close();
      } else if (["generate","generate_text","revise"].includes(name) && feedback) {
        pending.set(task.id, {version:task.version, draft:drafts.get(task.id)});
      }
      return true;
    } catch {
      if (current === generation) {
        actionError = "操作结果未知。请先核对最新状态，避免重复操作。";
        workspace.error(actionError);
        if (byId("manage").open) byId("manageHint").textContent = actionError;
      }
      return false;
    } finally {
      if (current === generation) {
        sending = false;
        showError();
        refresh();
      }
    }
  }

  byId("taskCourse").onchange = byId("taskSearch").oninput = () => renderList(true);
  for (const button of byId("taskFilter").children) {
    button.onclick = () => { filter = button.dataset.filter; renderList(true); };
  }
  for (const button of document.querySelectorAll("[data-section]")) {
    button.onclick = () => showSection(button.dataset.section);
  }
  byId("taskFolder").onclick = () => window.pywebview.api.open_folder(selected.folder);
  byId("reviewFiles").onclick = () => showSection("files");
  byId("taskSync").onclick = () => action("sync");
  byId("enqueueTask").onclick = () => action("enqueue", selected);
  byId("taskBatch").onclick = () => {
    const tasks = matchingTasks().filter(filters[filter])
      .filter(t => t.status === "ready" && t.kind === "homework" && t.can_generate !== false &&
        !flow.active(jobFor(t)) && !flow.waiting(jobFor(t)))
      .map(t=>({...t, requiresText:needsText(t), effective_ai:taskAI(t)}));
    overview.batch(tasks,engineSummary(),items => action("prepare_selected",{id:items}));
  };
  byId("goSubmit").onclick = byId("platformOpen").onclick = async () => {
    const id = Number(selected.course_id || selected.id.split("-")[0]);
    if (!await window.pywebview.api.open_course(id)) showToast("无法打开课程页，请刷新课程列表。");
  };
  byId("checkReceipt").onclick = () => action("reconcile",selected);
  byId("historyOpen").onclick = () => {
    const task = selected;
    overview.history(task,version=>action("restore",task,version));
  };
  byId("cancelTest").onclick = byId("cancelRun").onclick = () => action("cancel");
  byId("locateRun").onclick = () => {
    const task = board.tasks.find(t => t.id === board.running_id);
    if (!task) return;
    byId("taskCourse").value = byId("taskSearch").value = "";
    filter = "active";
    showDetail(task);
    renderList();
    byId("taskList").querySelector('[aria-current="true"]')?.scrollIntoView({block: "nearest"});
  };
  byId("taskAuto").onchange = e => action(e.target.checked ? "auto_on" : "auto_off");
  byId("engineOpen").onclick = byId("modelInfo").onclick = () => byId("modelHelp").showModal();
  byId("modelHelp").onclose = () => {
    clearKeyInput();
    renderControls();
  };
  byId("engineClose").onclick = () => byId("modelHelp").close();
  byId("engineDetect").onclick = () => action("detect");
  byId("engineTest").onclick = () => {
    byId("keyResult").hidden = true;
    action("test_engine");
  };
  byId("providerKey").oninput = () => {
    byId("keyResult").hidden = true;
    renderEngine(!loaded || board.busy || sending);
  };
  byId("keyApply").onclick = () => setKey(false);
  byId("keyClear").onclick = () => setKey(true);
  byId("engineOptions").onchange = e => {
    if (e.target.name === "engine") {
      clearKeyInput();
      action("engine_" + e.target.value);
    }
  };
  byId("apiModel").oninput = byId("codexModel").onchange = byId("codexEffort").onchange = e => {
    modelDrafts.set(currentEngine(), {
      model: currentEngine() === "api" ? byId("apiModel").value : byId("codexModel").value,
      effort: e.target.id === "codexModel" ? "" : byId("codexEffort").value
    });
    renderControls();
  };
  byId("modelReset").onclick = () => {
    modelDrafts.delete(currentEngine());
    renderControls();
  };
  byId("codexSave").onclick = () => action(currentEngine() + "_settings");

  byId("autoGenerate").onchange = e => {
    if (!e.target.checked) return action("auto_generate_off");
    e.target.checked = false;
    overview.autoPrompt(routeLabel() || engineSummary(),()=>action("auto_generate_on"));
  };
  byId("taskEdit").onclick = () => {
    editing = !editing;
    byId("confirmTranscript").checked = false;
    renderControls();
    if (editing) byId("taskFeedback").focus();
  };
  byId("taskFeedback").oninput = e => {
    drafts.set(selected.id, e.target.value);
    if (!byId("transcriptRow").hidden) renderControls();
  };
  byId("confirmTranscript").onchange = renderControls;
  byId("taskGenerate").onclick = () => {
    const feedback = editing ? byId("taskFeedback").value.trim() : "";
    const transcribed = !byId("transcriptRow").hidden && byId("confirmTranscript").checked;
    if (editing && selected.files.length) {
      const indices = workspace.baseFiles();
      return action("revise", selected, JSON.stringify({
        feedback, indices, transcribed
      }));
    }
    return action(transcribed ? "generate_text" : "generate", selected, feedback);
  };
  byId("taskSubmit").onclick = () => {
    const task = selected;
    if (board.live !== true || !canSubmit(task) || editing || sending || board.busy) return;
    overview.submitFiles(task, () => {
      if (!loaded || sending || board.busy || board.live !== true || !canSubmit(selected) ||
          task.id !== selected.id || task.version !== selected.version ||
          JSON.stringify(task.files) !== JSON.stringify(selected.files)) {
        showToast("作业状态已变化，请重新选择版本。");
        return;
      }
      return action("submit", task);
    });
  };

  function welcome(title, message, login) {
    byId("taskBoard").hidden = true;
    byId("taskWelcome").hidden = false;
    byId("welcomeTitle").textContent = title;
    byId("welcomeMessage").textContent = message;
    byId("welcomeLogin").hidden = !login;
    byId("rememberLabel").hidden = !login;
  }

  function disconnect() {
    generation++;
    clearTimeout(refreshTimer);
    board = emptyBoard();
    sending = loaded = editing = false;
    selected = null;
    filter = "active";
    actionError = "";
    overview.reset();
    annotations.reset();
    skills.reset();
    workspace.reset();
    workspace.policies(true);
    flow.reset();
    byId("apiModel").value = "";
    drafts.clear();
    pending.clear();
    for (const id of ["taskPreview","taskTitle","taskList","taskRequirements","taskCourse","taskCourseName",
        "taskMessage","taskVersion","lastFailure","taskDue","runProgress"]) {
      byId(id).replaceChildren();
      byId(id).removeAttribute("title");
    }
    delete byId("taskPreview").source;
    byId("taskFolder").removeAttribute("title");
    byId("generationNotice").querySelector("p").replaceChildren();
    byId("taskChecks").querySelector("ul").replaceChildren();
    modelDrafts.clear();
    courseColor.clear();
    clearKeyInput();
    byId("engineOpen").disabled = true;
    byId("modelHelp").close();
    byId("taskSearch").value = byId("taskFeedback").value = byId("taskCourse").value = "";
    welcome("正在登录", "请在浏览器中完成统一身份认证。", false);
  }

  function connect(loggedIn, error) {
    if (loggedIn) {
      welcome("正在载入作业…", "正在读取本地记录和同步状态。", false);
      refresh();
    } else {
      welcome("登录荔园畅课", error || "连接深圳大学账号，查看截止时间、下载课程资料，生成和修改自己的作业。", true);
    }
  }

  function locate(id) {
    const task = board.tasks.find(t => t.id === id);
    if (!task) return showToast("该任务已不在本机记录中。");
    document.querySelector('[aria-controls="tasks"]').click();
    byId("taskCourse").value = byId("taskSearch").value = "";
    filter = filters.archive(task) ? "archive" : "active";
    showDetail(task);
    renderList();
    byId("taskList").querySelector('[aria-current="true"]')?.scrollIntoView({block:"nearest"});
  }
  return { connect, disconnect, locate };
})();
