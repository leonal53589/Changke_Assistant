// The desktop service owns scheduling and recovery. These views never start a job on a poll.
function taskFlow({read, text, action, locate, showSection, jobFor, formatDate, promptJob, jobLabel}) {
  const $ = id => document.getElementById(id);
  const providerBoxes = Array.from($("routeEngines").querySelectorAll("input"));
  const queue = $("queueDialog");
  const statuses = {
    queued:["排队中","running"], running:["生成中","running"], paused:["已暂停","blocked"],
    failed:["未完成","error"], stale:["需重新生成","blocked"], done:["已完成","complete"]
  };
  const active = job => ["queued","running"].includes(job?.status);
  const waiting = job => ["paused","failed"].includes(job?.status);
  let settings = {}, lastQueue = "", lastJob = "";

  const routing = () => ({
    enabled:$("smartRouting").checked,
    engines:providerBoxes.filter(b => b.checked).map(b => b.value)
  });
  const vision = () => ({
    gemini:$("visionGemini").checked, api:$("visionApi").checked, ocr:$("visionOcr").checked
  });
  const lab = () => ({image:$("labImage").value.trim(), repairs:Number($("labRepairs").value)});
  const same = (a,b) => JSON.stringify(a) === JSON.stringify(b);

  let pricing = {};
  const engineField = $("usageEngine"), modelField = $("usageModel");
  const prices = [$("usageInputPrice"), $("usageOutputPrice")];
  const amount = n => n > 0 && n < 0.000001 ? "< ¥0.000001" :
    "¥" + n.toLocaleString("zh-CN", {minimumFractionDigits:2,maximumFractionDigits:6});
  function usageLabel(row) {
    if (!row?.calls) return "暂无调用";
    const missing = (row.unknown_calls || 0) + (row.unpriced_calls || 0);
    const cost = missing < row.calls ? (missing ? "部分估算 " : "估算 ") + amount(row.cost) :
      row.unknown_calls === row.calls ? "用量未知" : "暂无单价";
    return row.calls + " 次 · " + cost;
  }
  function tokenLabel(row) {
    const known = row.calls > row.unknown_calls;
    return [known && ("输入 " + row.input_tokens.toLocaleString("zh-CN") +
      " / 输出 " + row.output_tokens.toLocaleString("zh-CN") + " Token"),
      row.unknown_calls && row.unknown_calls + " 次用量未知",
      row.unpriced_calls && row.unpriced_calls + " 次未设单价"].filter(Boolean).join(" · ");
  }

  function usagePanel(board,disabled) {
    const u = board.usage || {}, rows = u.models || [];
    $("usageStatus").textContent = u.warning ? "记录不完整" : usageLabel(u);
    const summary = $("usageSummary");
    const probes = u.tasks?.find(row=>row.task_id==="probe")?.calls;
    summary.textContent = u.warning || (u.calls ? tokenLabel(u) +
      (probes ? " · 含 " + probes + " 次连接测试" : "") : "首次调用后将在这里显示用量。");
    const snapshot = JSON.stringify(rows);
    if (pricing.snapshot !== snapshot) {
      pricing.snapshot = snapshot;
      const list = $("usageRows");
      list.replaceChildren();
      const engines = new Map(Array.from(engineField.options, opt=>[opt.value,opt.text]));
      for (const row of rows.filter(r=>r.calls)) {
        const entry = text("div","","usage-entry");
        entry.append(text("strong",engines.get(row.engine) + " · " + (row.model || "默认模型")),
          text("span",usageLabel(row)),text("small",tokenLabel(row)));
        list.append(entry);
      }
    }
    if (!pricing.initialized && board.engine) {
      engineField.value = board.engine === "off" ? "codex" : board.engine;
      pricing.initialized = true;
    }
    const engine = engineField.value;
    const current = board[engine+"_model"] || "";
    const ids = Array.from(new Set([current, ...(board[engine+"_models"]||[]).map(m=>m.id),
      ...rows.filter(r=>r.engine===engine).map(r=>r.model), ...(engine==="codex" ? [""] : [])]))
      .filter(id=>id || engine==="codex");
    const options = JSON.stringify([engine,ids]);
    if (pricing.options !== options) {
      const last = modelField.value;
      modelField.replaceChildren(...ids.map(id=>new Option(id || "CLI 默认模型",id)));
      if (!ids.length) modelField.add(new Option("请先配置模型",""));
      else if (pricing.engine === engine && ids.includes(last)) modelField.value = last;
      pricing.options = options;
      pricing.engine = engine;
    }
    const model = modelField.value;
    const row = rows.find(r=>r.engine===engine && r.model===model);
    const rates = [row?.input_price,row?.output_price];
    const saved = JSON.stringify([engine,model,...rates]);
    if (pricing.saved !== saved) {
      prices.forEach((field,i)=>field.value = rates[i] == null ? "" : String(rates[i]));
      pricing.saved = saved;
    }
    const valid = prices.every(field=>/^\d+(?:\.\d{1,6})?$/.test(field.value.trim()) && Number(field.value)<=1000000);
    const dirty = prices.some((field,i)=>field.value.trim() !== String(rates[i] ?? ""));
    for (const field of [modelField,...prices]) field.disabled = disabled || !ids.length;
    $("usageSave").disabled = disabled || !ids.length || !dirty || !valid;
    $("usageClear").disabled = disabled || rates[0] == null;
    $("usageHint").textContent = !ids.length ? "先在引擎设置中保存模型。" :
      dirty && !valid ? "两项单价均需在 0 至 100 万元之间，最多六位小数。" :
      dirty ? "单价尚未保存" : rates[0] == null ? "未设单价时仅记录用量。" : "已按保存的单价估算。";
  }
  function setPrice(clear) {
    return action("usage_price",null,JSON.stringify({
      engine:engineField.value, model:modelField.value,
      input_price:clear ? "" : prices[0].value.trim(), output_price:clear ? "" : prices[1].value.trim()
    }));
  }
  $("usageSave").onclick = () => setPrice(false);
  $("usageClear").onclick = () => setPrice(true);

  function taskUsage(board,task) {
    const row = task && board.usage?.tasks?.find(r=>r.task_id === task.id);
    const container = $("taskRuns");
    let item = container.querySelector(".task-usage");
    if (!row) return item?.remove();
    if (!item) {
      item = text("div","","task-usage");
      container.prepend(item);
    }
    const line = "本题累计 · " + usageLabel(row) + " · " + tokenLabel(row);
    if (item.textContent !== line) item.textContent = line;
  }

  // A background refresh must preserve drafts until the corresponding setting changes.
  function preferences() {
    const {board:b, disabled} = read();
    const route = {enabled:!!b.smart_routing, engines:providerBoxes.map(c=>c.value).filter(k=>b.route_engines?.includes(k))};
    const image = {gemini:!!b.vision?.gemini, api:!!b.vision?.api, ocr:!!b.vision?.ocr};
    const env = {image:b.lab?.image || "", repairs:b.lab?.repairs || 0};
    if (!same(settings.route, route)) {
      $("smartRouting").checked = route.enabled;
      providerBoxes.forEach(c=>c.checked = route.engines.includes(c.value));
    }
    if (!same(settings.image, image)) {
      $("visionGemini").checked = image.gemini;
      $("visionApi").checked = image.api;
      $("visionOcr").checked = image.ocr;
    }
    if (!same(settings.env, env)) {
      $("labImage").value = env.image;
      $("labRepairs").value = String(env.repairs);
    }
    settings = {route, image, env};
    const next = routing(), missing = next.enabled && !next.engines.length;
    for (const control of $("workflowSettings").querySelectorAll("input,select")) control.disabled = disabled;
    usagePanel(b,disabled);
    $("routeEngines").hidden = !next.enabled;
    $("routeNote").textContent = !next.enabled ? "使用默认模型或为本题指定模型。" :
      missing ? "请选择至少一个允许接收资料的引擎。" :
      b.engine === "off" ? "当前仅同步资料，启用生成引擎后路由生效。" :
      same(next,route) && b.route_ready === false ? "所选引擎均未就绪，请检查连接和模型设置。" :
      "自动选择时只会向勾选的引擎发送资料。";
    $("routingStatus").textContent = !same(next, route) ? "待保存" : route.enabled ?
      "已开启 · " + route.engines.length + " 个引擎" : "关闭";
    $("visionStatus").textContent = !same(vision(), image) ? "待保存" :
      [image.gemini && "Gemini", image.api && "兼容 API", image.ocr && "本地 OCR"].filter(Boolean).join(" · ") || "默认";
    const container = !b.lab?.enabled ? "未启用" : !b.lab.ready ? "未就绪" :
      env.image === "local-python" ? "隔离 Python 已启用" : "已配置镜像";
    $("labStatus").textContent = !same(lab(), env) ? "待保存" : container +
      (env.repairs ? " · 最多修复 " + env.repairs + " 次" : "");
    const info = b.lab?.diagnostics, checking = b.lab?.checking;
    $("localLabChoice").hidden = !b.lab?.linux;
    for (const id of ["labLocal","labBuild","labInspect"]) $(id).disabled = disabled;
    $("labStop").hidden = !checking;
    $("labStop").disabled = !b.can_cancel;
    $("labNote").textContent = checking ? b.progress : lab().image !== env.image ?
      "检查通过后请保存自定义镜像，留空检测内置镜像。" : b.lab?.note || "";
    const report = $("labReport");
    report.hidden = !info;
    report.replaceChildren();
    if (info) {
      report.classList.toggle("lab-warning",!info.ready);
      report.append(text("b",info.image + " · " + (info.ready ? "环境可用" : "未就绪")));
      report.append(text("div",info.message || info.error));
      const versions = Object.entries(info.versions || {}).map(([key,v])=>key+" "+v);
      if (versions.length) report.append(text("small",versions.join(" · ")));
      if (info.packages?.length) report.append(text("small","已安装 " + info.packages.join("、")));
      if (info.missing?.length) report.append(text("small","缺少 " + info.missing.join("、")));
    }
    $("saveRouting").disabled = disabled || missing || same(next, route);
    $("saveVision").disabled = disabled || same(vision(), image);
    $("saveLab").disabled = disabled || same(lab(), env);
  }
  $("workflowSettings").oninput = preferences;
  $("saveRouting").onclick = () => action("routing",null,JSON.stringify(routing()));
  $("saveVision").onclick = () => action("vision",null,JSON.stringify(vision()));
  $("labLocal").onclick = () => action("lab_prepare",null,JSON.stringify({...lab(),image:"local-python"}));
  $("labBuild").onclick = () => action("lab_prepare",null,JSON.stringify({...lab(),image:""}));
  $("labInspect").onclick = () => action("lab_check",null,JSON.stringify(lab()));
  $("labStop").onclick = () => action("cancel");
  $("saveLab").onclick = () => action("lab_config",null,JSON.stringify(lab()));

  function describe(job) {
    const [state, tone] = statuses[job.status] || ["未知状态",""];
    const line = text("div","","row job-meta");
    line.append(text("span",state,"task-label " + tone));
    if (job.stage && job.stage !== state) line.append(text("strong",job.stage));
    if (job.attempt > 1) line.append(text("span","第 " + job.attempt + " 次启动"));
    if (job.label) line.append(text("span",jobLabel(job)));
    return line;
  }
  function jobActions(task, job, inQueue) {
    const {board, disabled, locked} = read();
    const row = text("div","","row job-actions");
    function add(label, callback, blocked, primary = false) {
      const btn = text("button",label,"btn-sm " + (primary ? "btn-primary" : "btn-secondary"));
      btn.disabled = blocked;
      btn.onclick = () => {
        if (inQueue) {
          queue.close();
          locate(task.id);
        }
        callback();
      };
      row.append(btn);
    }
    const canGenerate = task.can_generate !== false && !["submitted","inactive","uncertain","submitting"].includes(task.status);
    if (canGenerate && waiting(job) && job.resumable)
      add("从断点继续",()=>promptJob("resume",task,job),disabled,true);
    if (canGenerate && job.can_reuse && !active(job))
      add("复用实验结果",()=>promptJob("reuse",task,job),disabled);
    if (job.id !== board.running_id && (job.status === "queued" || waiting(job)))
      add("移出队列",()=>promptJob("dequeue",task,job),locked);
    if (inQueue) add("查看作业",()=>showSection("runs"),false);
    return row;
  }

  function renderQueue() {
    const {board,disabled,locked} = read();
    const jobs = board.jobs || [];
    const pending = jobs.filter(active).length, attention = jobs.filter(waiting).length;
    $("queueCount").textContent = pending + attention;
    $("queueCount").hidden = !(pending || attention);
    $("queueCount").classList.toggle("attention",!pending && !!attention);
    $("queueOpen").title = "任务队列 · " + pending + " 项运行或等待 · " + attention + " 项需处理";
    if (!queue.open) return;
    const tasks = new Map(board.tasks.map(t=>[t.id,t]));
    const snapshot = JSON.stringify([jobs,board.running_id,disabled,locked,
      jobs.map(j=>{const t=tasks.get(j.id);return t && [t.version,t.title,t.status,t.can_generate];})]);
    if (snapshot === lastQueue) return;
    lastQueue = snapshot;
    $("queueStats").textContent = pending + " 项运行或等待 · " + attention + " 项需处理";
    $("queueHint").textContent = "任务保存在本机，按顺序生成。中断后可在这里继续。";
    const list = $("queueRows");
    list.replaceChildren();
    if (!jobs.length) {
      list.append(text("h3","暂无任务"),text("p","在作业页选择「加入队列」或「批量生成」。含个人材料的作业请单独生成。"));
    }
    const rank = job => job.status === "running" ? 0 : job.status === "queued" ? 1 : waiting(job) ? 2 : 3;
    for (const job of jobs.slice().sort((a,b)=>rank(a)-rank(b))) {
      const task = tasks.get(job.id);
      const item = text("section","","queue-item");
      const time = formatDate(job.updated_at,true);
      item.append(text("small",[task?.course,time].filter(Boolean).join(" · ")),
        text("h3",task?.title || "作业已移出"),describe(job));
      if (job.message) item.append(text("p",job.message));
      if (task) item.append(jobActions(task,job,true));
      list.append(item);
    }
  }

  function render() {
    preferences();
    renderQueue();
    const {board,selected:t, disabled, locked} = read();
    taskUsage(board,t);
    const job = t && jobFor(t), banner = $("jobStatus");
    banner.hidden = !job || job.status === "done" && !job.can_reuse ||
      job.status === "stale" && t.status === "generated" || t?.can_generate === false;
    const key = JSON.stringify([t?.id,t?.version,t?.status,t?.can_generate,job,board.running_id,disabled,locked]);
    if (lastJob === key) return;
    lastJob = key;
    banner.replaceChildren();
    if (!banner.hidden) {
      banner.append(describe(job));
      if (job.message && job.message !== t.last_error && job.message !== t.message) banner.append(text("p",job.message));
      banner.append(jobActions(t,job,false));
    }
  }
  $("queueOpen").onclick = () => {
    lastQueue = "";
    queue.showModal();
    renderQueue();
    $("queueRows").scrollTop = 0;
  };
  function reset() {
    queue.close();
    lastQueue = lastJob = "";
    settings = {};
    pricing = {};
    engineField.value = "codex";
    $("taskRuns").querySelector(".task-usage")?.remove();
    for (const id of ["jobStatus","queueRows","queueStats","queueHint"]) $(id).replaceChildren();
    for (const panel of $("workflowSettings").querySelectorAll("details")) panel.open = false;
    preferences();
  }
  return {render,reset,active,waiting};
}
