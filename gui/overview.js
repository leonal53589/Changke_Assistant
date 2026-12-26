// The only inputs to this view are local display metadata. Keep all LMS text inert.
const overview = (() => {
  const api = () => window.pywebview.api;
  function el(tag, content, cls = "") {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (content !== undefined) node.textContent = content;
    return node;
  }
  const pad = n => String(n).padStart(2, "0");
  const ymd = date => date.toISOString().slice(0, 10);
  const dateOf = day => new Date(day + "T00:00:00Z");
  const shortTime = t => t?.slice(5,16).replace("T"," ").replaceAll("-","/") || "";
  const goto = page => document.querySelector('[aria-controls="' + page + '"]').click();
  let data, month, selectedDay = "", focus = "all", snapshot = "";
  let visibleTasks = [], catalog = [], chosen = new Set();
  function reset() {
    data = month = null;
    snapshot = selectedDay = "";
    focus = "all";
    visibleTasks = catalog = [];
    chosen.clear();
    ui("homeNav").disabled = true;
    ui("fileSearch").value = "";
    ui("manageApply").onclick = null;
    for (const id of ["homeDate","homeError","scanErrors","fileSummary","manageHint"]) ui(id).textContent = "";
    for (const id of ["manage", "filePicker"]) ui(id).close();
    for (const id of ["agendaRows","changeRows","metrics","monthDates","manageBody","fileRows"]) ui(id).replaceChildren();
  }
  function displayCalendar(tasks) {
    const yearMonth = ymd(month).slice(0,7);
    ui("monthTitle").textContent = month.getUTCFullYear() + " 年 " + (month.getUTCMonth()+1) + " 月";
    const dates = ui("monthDates");
    const counts = new Map();
    for (const {plan} of tasks) if (!plan.optional) counts.set(plan.day, (counts.get(plan.day) || 0) + 1);
    const days = new Date(Date.UTC(month.getUTCFullYear(), month.getUTCMonth()+1, 0)).getUTCDate();
    const buttons = [];
    for (let i = 0; i < (month.getUTCDay()+6)%7; i++) buttons.push(el("span"));
    for (let d = 1; d <= days; d++) {
      const iso = yearMonth + "-" + pad(d);
      const count = counts.get(iso) || 0;
      const button = el("button", d, iso === data.today ? "today" : "");
      button.setAttribute("aria-pressed", selectedDay === iso);
      button.title = iso + " · " + count + " 项截止";
      button.setAttribute("aria-label", button.title);
      if (count) button.append(el("i", "", count > 1 ? "multiple" : ""));
      button.onclick = () => {
        selectedDay = iso === selectedDay ? "" : iso;
        focus = "all";
        draw(true);
      };
      buttons.push(button);
    }
    dates.replaceChildren(...buttons);
  }
  function showCourse(id) {
    goto("downloads");
    if (!state.courses.some(c => c.course_id === id) || state.isDownloading || state.scanning) return;
    ui("semester").value = "";
    ui("searchInput").value = String(id);
    ui("onlySelected").checked = false;
    filterCourses();
  }
  function draw(force = false) {
    if (!data) return;
    const tasks = data.tasks.filter(t => t.plan?.active);
    const news = data.updates || [];
    const latest = state.courses.find(c => c.semester)?.semester;
    const count = latest ? state.courses.filter(c => c.semester === latest).length : state.courses.length;
    const version = JSON.stringify([data.today,tasks.map(t=>[t.version,t.plan,t.title,t.status,t.last_error,t.platform_status]),news,count,latest]);
    if (!force && version === snapshot) return;
    snapshot = version;
    const required = tasks.filter(t => !t.plan.optional);
    const sets = {
      all: required, week: required.filter(t=>t.plan.upcoming),
      attention: required.filter(t=>t.last_error || ["blocked","error","uncertain"].includes(t.status))
    };
    const heads = {all:"近期截止", week:"今天至未来 7 天", attention:"需要处理"};
    const metrics = [
      ["all","必做待办",required.length, "另有 " + (tasks.length - required.length) + " 项选做或免交"],
      ["week","未来 7 天",sets.week.length, "含今天 · 北京时间"],
      ["attention","需要处理",sets.attention.length,sets.attention.length ? "查看缺少的材料或异常" : "当前没有异常"],
      ["courses",latest ? "最近学期" : "我的课程",count,latest || "查看课程资料"]
    ];
    ui("metrics").replaceChildren(...metrics.map(([key,label,n,note]) => {
      const btn = el("button", undefined,"metric panel " + key);
      const top = el("span",label);
      top.append(el("strong",n));
      btn.append(top,el("small",note));
      btn.onclick = () => {
        if (key === "courses") {
          goto("downloads");
          if (latest && !state.isDownloading && !state.scanning) {
            ui("semester").value = latest;
            ui("searchInput").value = "";
            ui("onlySelected").checked = false;
            filterCourses();
          }
          return;
        }
        selectedDay = "";
        focus = key === focus ? "all" : key;
        draw(true);
      };
      btn.setAttribute("aria-pressed",key === focus && !selectedDay);
      return btn;
    }));
    ui("agendaTitle").textContent = selectedDay || heads[focus];
    ui("allDates").hidden = !selectedDay && focus === "all";
    visibleTasks = selectedDay ? required.filter(t => t.plan.day === selectedDay) : sets[focus];
    const agenda = [];
    const sorted = [...visibleTasks].sort((a,b)=>
      Number(a.plan.overdue)-Number(b.plan.overdue) ||
      (a.plan.day || "9999").localeCompare(b.plan.day || "9999") || a.plan.time.localeCompare(b.plan.time));
    for (const task of sorted) {
      const plan = task.plan;
      const row = el("button",undefined,"agenda-item");
      const near = plan.days !== null && plan.days >= 0 && plan.days <= 2;
      const date = el("span",undefined,"agenda-date" + (near || plan.overdue ? " urgent":""));
      const day = !plan.day ? "待定" : near ? ["今天","明天","后天"][plan.days] :
        (plan.day.slice(0,4) === data.today.slice(0,4) ? plan.day.slice(5) : plan.day).replaceAll("-","/");
      date.append(el("b",day),el("small",plan.time));
      const copy = el("span",undefined,"agenda-copy");
      copy.append(el("b",task.title),el("small",task.course));
      const tags = el("span",undefined,"agenda-tags");
      const labels = [...plan.tags];
      if (plan.same_day>1) labels.push("同日 " + plan.same_day + " 项");
      if (plan.overdue) labels.unshift("已截止");
      else if (task.status === "error" || task.last_error) labels.unshift("需处理");
      else if (task.files_changed) labels.unshift("文件有变动");
      else if (task.status === "generated") labels.unshift("已生成");
      else if (task.status === "uncertain") labels.unshift("待核实");
      else if (task.status === "blocked") labels.unshift("待补充");
      for (const label of labels.slice(0,2)) tags.append(el("span",label));
      row.append(date,copy,tags,el("span","›","go-arrow"));
      row.title = [task.title,plan.day,plan.time,...labels].join("  ");
      row.onclick = () => homework.locate(task.id);
      agenda.push(row);
    }
    if (!agenda.length) agenda.push(el("p",data.busy ? "正在同步待办…" :
      selectedDay ? "当天没有截止事项" : "当前没有需要处理的事项","quiet"));
    const optional = tasks.filter(t=>t.plan.optional);
    if (!selectedDay && focus === "all" && optional.length) {
      const details = el("details", undefined, "optional");
      details.append(el("summary","选做与免交 · " + optional.length + "  项"));
      for (const t of optional) {
        const row = el("button",t.title);
        row.onclick = () => homework.locate(t.id);
        details.append(row);
      }
      agenda.push(details);
    }
    ui("agendaRows").replaceChildren(...agenda);
    displayCalendar(tasks);
    const changes = news.map(item=>{
      const button = el("button",undefined,"change");
      const detail = item.detail.replace(/\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)/g,
        iso => new Date(iso).toLocaleString("zh-CN",{timeZone:"Asia/Shanghai",month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit"}));
      button.append(el("b",item.title),el("small",detail + " · " + shortTime(item.at)));
      button.title = [item.course,item.title,detail].join(" · ");
      button.onclick = () => item.task_id ? homework.locate(item.task_id) : showCourse(item.course_id);
      return button;
    });
    ui("changeRows").replaceChildren(...(changes.length ? changes :
      [el("p","下次同步发现新作业、改期或课件更新时，会显示在这里。","quiet")]));
  }
  function render(board) {
    const first = !data;
    data = board;
    data.today ||= ymd(new Date(Date.now() + 28800000));
    month ||= dateOf(data.today.slice(0,7) + "-01");
    ui("homeNav").disabled = false;
    const day = dateOf(data.today);
    ui("homeDate").textContent = day.toLocaleDateString("zh-CN",{timeZone:"UTC",month:"long",day:"numeric",weekday:"long"})
      + "   ·   " + (data.busy ? data.progress || "正在同步" : data.last_sync ? "上次同步 " + shortTime(data.last_sync) : "等待首次同步");
    ui("homeSync").disabled = !!data.busy;
    ui("homeSync").querySelector("span").textContent = data.ai_ready && data.auto_generate ? "同步并生成" : "立即同步";
    ui("homeError").textContent = data.error || (data.reminder_warning ? "桌面通知不可用，请检查系统权限或导出日历。" : "");
    ui("homeError").hidden = !ui("homeError").textContent;
    if (data.notice) showToast(data.notice);
    draw(first);
    if (first && !ui("tasks").hidden) goto("overview");
  }
  for (const [id,delta] of [["prevMonth",-1],["nextMonth",1],["today",0]]) {
    ui(id).onclick = () => {
      if (delta) month.setUTCMonth(month.getUTCMonth()+delta);
      else month = dateOf(data.today.slice(0,7)+"-01");
      selectedDay = delta ? "" : data.today;
      focus = "all";
      draw(true);
    };
  }
  ui("homeSync").onclick = () => ui("taskSync").click();
  ui("showTasks").onclick = () => goto("tasks");
  ui("allDates").onclick = () => { selectedDay = ""; focus = "all"; draw(true); };
  ui("exportCalendar").onclick = async () => {
    try {
      const result = await api().export_calendar();
      if (result.count || result.error) showToast(result.error || "已导出 " + result.count + " 项截止时间，可导入系统日历。");
    } catch { showToast("无法导出日历，请检查目录权限。"); }
  };
  for (const btn of document.querySelectorAll("[data-close]")) btn.onclick = () => btn.closest("dialog").close();
  function manage(title, label, execute) {
    const dlg = ui("manage"), apply = ui("manageApply"), body = ui("manageBody");
    ui("manageTitle").textContent = title;
    body.replaceChildren();
    ui("manageHint").textContent = "";
    apply.textContent = label;
    apply.disabled = false;
    apply.onclick = async () => {
      apply.disabled = true;
      try {
        if (await execute() !== false) dlg.close();
      } catch { ui("manageHint").textContent = "操作失败，请稍后重试。"; }
      finally { apply.disabled = false; }
    };
    dlg.showModal();
    return body;
  }
  function settings() {
    const toggle = el("input");
    toggle.type = "checkbox";
    toggle.checked = !!data.reminders;
    const body = manage("截止与更新提醒", "保存设置", async () => {
      if (!await api().set_reminders(toggle.checked)) {
        ui("manageHint").textContent = "设置未保存，请重试。";
        return false;
      }
      data.reminders = toggle.checked;
      showToast("已保存提醒设置");
    });
    const row = el("label",undefined,"check-line");
    row.append(toggle,el("b","开启桌面通知"));
    body.append(row, el("p","工作台运行期间，截止前 72 小时、24 小时各提醒一次。改期后按新时间计算。课程更新只显示数量，锁屏不显示题目。"),
      el("p","退出应用后可用系统日历提醒。导出的 ICS 文件包含课程名、作业名和未来的截止时间，选做、免交与已交项除外。改期后请重新导出并在日历中核对。"));
  }
  ui("homePrefs").onclick = settings;
  function account() {
    const body = manage("账号与隐私", "退出并清除本机登录", async () => {
      const result = await api().logout();
      if (result.error || !result.success) {
        ui("manageHint").textContent = result.error || "无法退出。";
        return false;
      }
      homework.disconnect();
      goto("tasks");
      resetProgress();
      setCourses([]);
      updateAuthUI(false);
      controlDownloads();
      homework.connect(false);
    });
    const again = el("button","重新认证","btn-secondary");
    again.onclick = () => { ui("manage").close(); triggerLogin(); };
    const exportButton = el("button","导出运行环境","btn-secondary");
    exportButton.onclick = async () => {
      ui("manageHint").textContent = await api().export_diagnostics() ? "已保存运行环境信息" : "未导出，请检查文件名或目录。";
    };
    body.append(el("h3",ui("authText").textContent), el("p","退出时清除助手保存的畅课登录信息和本次输入的模型密钥。课程资料、作业文件与历史版本会保留在本机。"),
      again, el("h3","环境诊断"),el("p","仅导出系统类型、架构、软件和依赖版本，不包含账号、路径、文件名或日志。"),exportButton);
  }
  function batch(tasks, model, execute) {
    const body = manage("选择要生成的作业","生成所选", () => execute(Object.fromEntries(
      rows.filter(([box])=>box.checked).map(([,t])=>[t.id,t.version]))));
    const rows = [];
    const update = () => {
      const checked = rows.filter(([box])=>box.checked).length;
      ui("manageHint").textContent = "已选 " + checked + " 项 · 生成后保存在本机";
      ui("manageApply").disabled = !checked;
    };
    body.append(el("p","仅列出当前筛选范围内待生成且没有排队或中断记录的作业。按每项的模型设置发送任务、附件内容、相关课件和选填的署名，可能产生费用。含个人材料的作业须单独生成。"));
    for (const t of tasks) {
      const row = el("label",undefined,"check-line"), box = el("input"), text = el("span");
      box.type = "checkbox";
      const reason = t.personal?.length ? "含个人材料，请单独生成" :
        !t.effective_ai.ready ? "引擎未就绪，请检查本题模型" :
        t.requiresText ? "含图片，请逐项补充说明或更换引擎" : "";
      box.disabled = !!reason;
      box.checked = !box.disabled;
      box.onchange = update;
      const vision = t.has_images && !reason ? {native:"发送筛选后的图片",ocr:"发送 OCR 识别文字"}[t.effective_ai.vision] : "";
      const engine = t.effective_ai.engine === "api" ? "兼容 API · " : "";
      text.append(el("b",t.title),el("small",[t.course,engine + (t.effective_ai.label || model),vision].filter(Boolean).join(" · ")),
        el("small",reason || (t.materials.length ? t.materials.map(name => name.split(/[\\/]/).pop()).join("、") : "无附件")));
      row.append(box,text);
      body.append(row);
      rows.push([box,t]);
    }
    if (!tasks.length) body.append(el("p","暂无可生成的任务，可调整筛选范围或先同步。"));
    update();
  }
  function history(task, restore) {
    let version;
    const body = manage("历史版本","恢复所选版本",()=>restore(version));
    ui("manageApply").disabled = true;
    for (const v of task.history) {
      const row = el("label",undefined,"check-line"), box = el("input"), text = el("span");
      box.type = "radio";
      box.name = "version";
      box.onchange = () => { version=v.version; ui("manageApply").disabled=false; };
      text.append(el("b",shortTime(v.updated_at) + "  ·  " + (v.model || "历史文件")),
        el("small",(v.files || []).map(p=>p.split(/[\\/]/).pop()).join("、")));
      row.append(box,text);
      body.append(row);
    }
    body.append(el("p","只可恢复要求和材料仍相符的版本。恢复会保留当前文件，不会更改畅课上的提交记录。"));
  }
  function submitFiles(task, execute) {
    const body = manage("提交我的作业", "确认提交", execute);
    body.append(el("h3", task.title), el("p", task.course + " · " + ui("authText").textContent),
      el("p", "将用当前账号上传以下文件并正式提交到荔园畅课。"));
    const files = el("ul", undefined, "submission-files");
    for (const path of task.files) files.append(el("li",path.split(/[\\/]/).pop()));
    body.append(files);
    ui("manageHint").textContent = task.files.length + " 个文件 · 版本 " + task.version.slice(0,8);
  }
  function autoPrompt(model, execute) {
    const body = manage("开启同步后自动生成","开启并生成",execute);
    body.append(el("p","开启后将立即同步。跟随默认设置和指定自动生成的课程，会在同步时处理符合条件的作业。仅手动的课程及含个人材料的作业会跳过。"),
      el("p","默认使用 " + model + "。指定本题模型时按本题设置处理。引擎会收到作业正文、附件内容、相关课件和选填的署名，可能产生费用。"));
  }
  const states = {new:"新文件",updated:"有更新",conflict:"同名另存",downloaded:"已下载",restricted:"未开放"};
  const enabled = item => item.allowed && item.status !== "restricted";
  const suffix = item => /\.([\da-z]{1,10})$/i.exec(item.file_name)?.[1].toUpperCase() || "其他";
  function size(bytes) {
    if (!bytes) return "大小未知";
    const index = Math.min(3,Math.max(0,Math.floor(Math.log(bytes) / Math.log(1024))));
    return +(bytes / 1024 ** index).toFixed(1) + " " + ["B","KiB","MiB","GiB"][index];
  }
  function recommendations() {
    chosen = new Set(catalog.filter(f => enabled(f) && ["new","updated"].includes(f.status) &&
      f.file_size > 0 && f.file_size <= 50 * 1024 * 1024 &&
      /^(PDF|DOCX?|PPTX?|XLSX?|MD|TXT|CSV|RTF|ODT)$/.test(suffix(f))).map(f=>f.token));
    fileList();
  }
  function filteredFiles() {
    const keyword = ui("fileSearch").value.trim().toLowerCase();
    const type = ui("fileType").value, status = ui("fileState").value;
    return catalog.filter(f => (!status || f.status === status) && (!type || type === suffix(f)) &&
      [f.course, f.file_name, f.relative_dir].join(" ").toLowerCase().includes(keyword));
  }
  function fileSummary(files) {
    const selected = catalog.filter(f=>chosen.has(f.token));
    const bytes = selected.reduce((n,f)=>n+(Number(f.file_size)||0),0);
    const unknown = selected.filter(f=>!f.file_size).length;
    const hidden = chosen.size - files.filter(f=>chosen.has(f.token)).length;
    ui("fileSummary").textContent = "已选 " + chosen.size + " 个" + (bytes ? " · " + size(bytes) : "") +
      (unknown ? " · " + unknown + " 个大小未知" : "") + (hidden ? " · 含筛选外 " + hidden + " 个" : "");
    ui("fileConfirm").disabled = !chosen.size;
  }
  function fileList() {
    const files = filteredFiles();
    ui("fileCount").textContent = files.length + " / " + catalog.length + " 个文件";
    const rows = files.map(f=>{
      const row = el(enabled(f) ? "label" : "div",undefined,"check-line " + f.status);
      const box = el("input"), text = el("span");
      box.type="checkbox";
      box.checked = chosen.has(f.token);
      box.disabled = !enabled(f);
      box.onchange = () => {
        if (box.checked) chosen.add(f.token);
        else chosen.delete(f.token);
        fileSummary(files);
      };
      const path = [f.course, f.category === "homework" ? "作业" : "课件", f.relative_dir, f.reason].filter(Boolean).join(" · ");
      text.append(el("b",f.file_name),el("small",path));
      row.title = f.file_name + "\n" + path;
      row.append(box,text,el("small",size(f.file_size)),el("em",states[f.status] || "待核对"));
      if (!enabled(f) && f.course_id) {
        const open = el("button","去畅课 ↗","btn-sm");
        open.onclick = async event => {
          event.preventDefault();
          if (!await api().open_course(f.course_id, f.category)) open.textContent = "打开失败";
        };
        row.append(open);
      }
      return row;
    });
    ui("fileRows").replaceChildren(...(rows.length ? rows : [el("p","没有匹配的文件","quiet")]));
    ui("fileAll").disabled = !files.some(enabled);
    fileSummary(files);
  }
  ui("fileSearch").oninput = ui("fileState").onchange = ui("fileType").onchange = fileList;
  ui("selectRecommended").onclick = recommendations;
  ui("selectRecommended").title = "从全部清单选中新增和更新的常用文档，单个文件不超过 50 MiB";
  ui("fileClear").onclick = () => { chosen.clear(); fileList(); };
  ui("fileAll").onclick = () => { filteredFiles().filter(enabled).forEach(f=>chosen.add(f.token)); fileList(); };
  async function pickFiles() {
    resetProgress();
    state.scanning = true;
    controlDownloads();
    const status = ui("overallStatusText");
    status.textContent = "正在读取文件清单";
    try {
      const result = await api().preview_download([...state.selectedIds],state.downloadDir,state.scope);
      if (state.stopping || result.cancelled) { status.textContent = "已停止读取"; return; }
      if (result.error) { showToast(result.error); status.textContent = result.error; return; }
      catalog = result.items;
      const errors = result.errors || [];
      ui("scanErrors").hidden = !errors.length;
      ui("scanErrors").textContent = errors.length ? "部分清单读取失败，请重新同步：" + errors.join("、") : "";
      ui("fileSearch").value = ui("fileState").value = "";
      ui("fileType").replaceChildren(new Option("全部类型",""),
        ...[...new Set(catalog.map(suffix))].sort().map(v=>new Option(v,v)));
      recommendations();
      status.textContent = "清单共 " + catalog.length + " 个文件";
      ui("filePicker").showModal();
    } catch { status.textContent = "读取清单失败，请重试。"; }
    finally { state.scanning = state.stopping = false; controlDownloads(); }
  }
  ui("fileConfirm").onclick = async () => {
    if (state.isDownloading || !chosen.size) return;
    state.isDownloading = true;
    ui("filePicker").close();
    resetProgress();
    controlDownloads();
    ui("overallStatusText").textContent = "正在准备下载";
    let error;
    try { error = (await api().start_download([...chosen]))?.error; }
    catch { error = "无法启动下载，请重试。"; }
    if (error) {
      state.isDownloading = state.stopping = false;
      ui("overallStatusText").textContent = error;
      controlDownloads();
      showToast(error);
    }
  };
  return { reset, render, draw, batch, history, submitFiles, autoPrompt, pickFiles, account };
})();
