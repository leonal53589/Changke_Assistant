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
    const container = !b.lab?.enabled ? "未配置镜像" : !b.lab.ready ? "未就绪" : "已配置镜像";
    $("labStatus").textContent = !same(lab(), env) ? "待保存" : container +
      (env.repairs ? " · 最多修复 " + env.repairs + " 次" : "");
    $("labNote").textContent = lab().image !== env.image ? "保存后将检查本地运行环境。" : b.lab?.note || "";
    $("saveRouting").disabled = disabled || missing || same(next, route);
    $("saveVision").disabled = disabled || same(vision(), image);
    $("saveLab").disabled = disabled || same(lab(), env);
  }
  $("workflowSettings").oninput = preferences;
  $("saveRouting").onclick = () => action("routing",null,JSON.stringify(routing()));
  $("saveVision").onclick = () => action("vision",null,JSON.stringify(vision()));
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
    for (const id of ["jobStatus","queueRows","queueStats","queueHint"]) $(id).replaceChildren();
    for (const panel of $("workflowSettings").querySelectorAll("details")) panel.open = false;
    preferences();
  }
  return {render,reset,active,waiting};
}
