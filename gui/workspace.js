// All paths sent back to Python are opaque indexes into this task + version.
// File selection itself is handled by the platform's native file picker.
function studentWorkspace({read, text, icon, formatDate, action, taskAI, engines, selectOptions, effortLabel, showSection}) {
  const $ = id => document.getElementById(id);
  const dlg = $("workDialog"), body = $("workBody"), apply = $("workApply"), hint = $("workHint");
  const nameOf = path => path.split(/[\\/]/).pop();
  const listIDs = {materials:"taskInputs", personal:"personalFiles", files:"taskOutputs"};
  const choices = {inherit:"跟随默认", manual:"仅手动", auto:"自动生成"};
  const tones = {image:/^(png|jpe?g|webp|gif)$/i, doc:/^(docx?|md|txt)$/i, data:/^(csv|tsv|xlsx?|json)$/i, pdf:/^pdf$/i};
  let modalTask, courseSnapshot, request = 0, invalid = false, saving = false, bases = [];
  let repaint = () => {};
  function button(label, handler, cls="btn-secondary btn-sm") {
    const b = text("button", label, cls);
    b.onclick = handler;
    return b;
  }
  function shortPath(path, group) {
    // Keep nested project paths distinguishable, without exposing snapshot IDs.
    const parts = path.split(/[\\/]/);
    return group === "personal" && parts.length > 2 ? parts.slice(2).join("/") : parts.pop();
  }
  function fileLabel(path, group) {
    const wrap = text("span", "", "file-identity"), name = nameOf(path);
    const ext = /\.([a-z0-9]{1,6})$/i.exec(name)?.[1] || "";
    const type = Object.keys(tones).find(k => tones[k].test(ext)) || "code";
    const label = shortPath(path, group);
    wrap.append(text("b", ext.toUpperCase() || "文件", "file-ext " + type), text("span", label));
    wrap.title = label;
    return wrap;
  }
  function error(message) {
    if (!dlg.open) return;
    hint.textContent = message;
    hint.classList.add("work-alert");
  }
  function clearModal() {
    request++;
    modalTask = null;
    apply.onclick = null;
    for (const node of [body, hint, $("workTarget"), $("workTitle")]) node.replaceChildren();
  }
  dlg.addEventListener("close", () => { if (!dlg.open) clearModal(); });
  function stale() {
    const {selected:current,board} = read();
    const selected = $("modelHelp").open ? board.tasks.find(t=>t.id === modalTask?.id) : current;
    return !modalTask || !selected || selected.id !== modalTask.id || selected.version !== modalTask.version;
  }
  function checkModal() {
    if (!dlg.open) return;
    if (stale()) {
      dlg.close();
      clearModal();
      if (!saving) showToast("作业已更新，请重新打开。");
    } else apply.disabled = read().disabled || invalid || saving;
  }
  function dialog(title, label, confirm, selected = read().selected) {
    clearModal();
    modalTask = selected;
    invalid = saving = false;
    dlg.classList.toggle("preview-dialog", !confirm);
    body.scrollTop = 0;
    $("workTitle").textContent = title;
    $("workTarget").textContent = selected.course + " · " + selected.title;
    hint.className = "";
    $("workDismiss").textContent = confirm ? "取消" : "关闭";
    apply.hidden = !confirm;
    apply.textContent = label;
    apply.disabled = read().disabled;
    if (confirm) apply.onclick = async () => {
      if (read().disabled || invalid || saving || stale()) return checkModal();
      const token = request;
      apply.disabled = saving = true;
      try {
        const result = await confirm(selected);
        if (token === request && result !== false) dlg.close();
      } catch {
        if (token === request) error("操作失败，请刷新后重试。");
      } finally {
        if (token === request) {
          saving = false;
          checkModal();
        }
      }
    };
    dlg.showModal();
    // WebKit restores a previous scroll offset when the same dialog is reused.
    body.scrollTop = 0;
  }
  function formRow(label, id, container) {
    const select = text("select", "");
    select.id = id;
    const wrap = text("label", label);
    wrap.append(select);
    container.append(wrap);
    return select;
  }

  $("taskAI").onclick = () => {
    const {selected:t, board:b} = read();
    const saved = t.ai_override;
    dialog("本题模型", "保存选择", task => action("task_ai", task, JSON.stringify(!engine.value ? {} :
      {engine:engine.value, model:engine.value === "api" ? "" : model.value,
        effort:engine.value === "api" ? "" : effort.value})));
    const fields = text("div","","model-fields task-model-fields");
    const engine = formRow("本题使用", "overrideEngine", fields);
    const model = formRow("模型", "overrideModel", fields);
    const effort = formRow("推理强度", "overrideEffort", fields);
    const note = text("p", "", "work-explain");
    selectOptions(engine, [["", "跟随全局设置"], ...["codex","deepseek","gemini","api"].map(k =>
      [k,engines[k] + (b[k+"_ready"] ? "" : "（未连接）")])], saved?.engine || "");
    function change(resetModel, resetEffort) {
      const key = engine.value, hasChoices = !!key && key !== "api";
      const catalog = b[key + "_models"] || [];
      const items = catalog.map(m => [m.id, m.name || m.id]);
      if (key === "codex") items.unshift(["","Codex 默认"]);
      const current = saved?.engine === key ? saved : {model:b[key+"_model"], effort:b[key+"_effort"]};
      const id = resetModel ? current.model || "" : model.value;
      const m = catalog.find(item => item.id === id);
      model.parentElement.hidden = effort.parentElement.hidden = !hasChoices;
      const modelValid = selectOptions(model, items, id);
      const levels = (m?.efforts || []).filter(Boolean).map(x=>[x, effortLabel(x)]);
      const defaultLevel = m?.default_effort ? "默认 · " + effortLabel(m.default_effort) : "模型默认";
      const level = resetModel ? current.effort || "" : resetEffort ? "" : effort.value;
      const levelValid = selectOptions(effort, [["",defaultLevel], ...levels], level);
      effort.disabled = !levels.length && !level;
      invalid = !!key && (!b[key+"_ready"] || (hasChoices && (!modelValid || !levelValid)));
      note.classList.toggle("work-alert", invalid);
      note.textContent = !key ? "跟随全局设置。当前为 " + (b.model || engines[b.engine] || "仅同步") + "。" :
        !b[key+"_ready"] ? (b[key+"_status"] || engines[key] + " 尚未连接。") + " 请先在「AI 设置」中连接。" :
        invalid ? "该模型或推理强度已不可用，请重新选择。" :
        key === "api" ? "使用兼容 API 的环境配置，当前模型为 " + b.api_model + "。" :
        "仅影响本题后续生成，包括批量和按课程自动生成。已经生成的文件保持不变。";
      checkModal();
    }
    body.append(fields, note);
    hint.textContent = "只修改本题设置";
    engine.onchange = () => change(true);
    model.onchange = () => change(false, true);
    effort.onchange = () => change(false);
    change(true);
  };

  function policyDialog(t) {
    const {board:b} = read();
    let mode = t.course_policy || "inherit";
    dialog("课程生成策略", "保存策略", task => action("course_policy", task, mode),t);
    $("workTarget").textContent = t.course + " · 此课程的所有作业";
    const descriptions = {
      inherit:"使用「AI 设置」中的默认策略，目前为" + (b.auto_generate ? "自动生成。" : "手动生成。"),
      manual:"同步作业和材料，仅在你单独或批量生成时调用模型。",
      auto:"从下次同步起，自动处理这门课中符合条件的待生成作业。"
    };
    for (const [value,label] of Object.entries(choices)) {
      const line = text("label", "", "check-line policy-choice");
      const radio = text("input","");
      radio.type = "radio";
      radio.name = "course-policy";
      radio.value = value;
      radio.checked = mode === value;
      radio.disabled = value === "auto" && b.engine === "off";
      radio.onchange = () => { mode = value; update(); };
      const copy = text("span","");
      copy.append(text("b", label), text("small",descriptions[value]));
      line.append(radio,copy);
      body.append(line);
    }
    const notice = text("p","","policy-note");
    function update() {
      const auto = mode === "auto" || (mode === "inherit" && b.auto_generate);
      notice.textContent = b.engine === "off" ? "当前仅同步资料。要自动生成，请先在「AI 设置」中启用引擎。" :
        auto ? "自动生成会将课程相关的作业要求、附件、课件节选和选填署名发送给各题使用的引擎，可能产生费用。含个人材料的作业会跳过。" :
        "此处只控制自动生成。自动同步的开关仍对全部课程生效。";
      hint.textContent = auto ? "可能消耗模型额度" : "保存时不会启动生成";
    }
    body.append(notice);
    update();
  }
  $("coursePolicy").onclick = () => policyDialog(read().selected);
  $("pauseCourses").onclick = () => action("auto_generate_off");
  $("courseToggle").onclick = () => {
    const rows = $("courseRows");
    rows.hidden = !rows.hidden;
    $("courseToggle").setAttribute("aria-expanded", String(!rows.hidden));
  };
  function policies(disabled) {
    const {board} = read(), rows = $("courseRows");
    const auto = Object.values(board.course_policies || {}).filter(v=>v === "auto").length;
    const pause = $("pauseCourses");
    pause.hidden = !auto && !board.auto_generate;
    pause.disabled = disabled;
    const courses = new Map();
    for (const t of board.tasks) {
      const key = String(t.course_id || t.id.split("-")[0]);
      if (!courses.has(key)) courses.set(key,t);
    }
    // Avoid dropping keyboard focus when the background poll returns the same courses.
    const snapshot = JSON.stringify([auto, ...Array.from(courses.values(),
      t=>[t.id,t.version,t.course,t.course_policy])]);
    if (courseSnapshot !== snapshot) {
      courseSnapshot = snapshot;
      $("courseSettings").hidden = !courses.size && !auto;
      $("courseToggle").textContent = "课程策略 · " + courses.size + " 门" +
        (auto ? " · " + auto + " 门已单独开启自动生成" : "");
      const entries = [];
      for (const t of courses.values()) {
        const line = text("div","","row");
        const mode = t.course_policy || "inherit";
        const edit = button(choices[mode],()=>policyDialog(t));
        edit.setAttribute("aria-label",t.course + " · " + choices[mode]);
        if (mode === "auto") edit.classList.add("automatic");
        line.append(text("span",t.course),edit);
        entries.push(line);
      }
      rows.replaceChildren(...entries);
      if (!courses.size) {
        rows.hidden = true;
        $("courseToggle").setAttribute("aria-expanded","false");
      }
    }
    for (const btn of rows.querySelectorAll("button")) btn.disabled = disabled;
    checkModal();
  }

  function preview(task, group, index) {
    const path = task[group][index];
    dialog(nameOf(path), "", null);
    const tools = text("div","","row preview-tools");
    const pages = text("span",""), previous = button("上一页",()=>load(page-1));
    const next = button("下一页",()=>load(page+1));
    const zoomOut = button("−",()=>zoom(-.2)), zoomIn = button("+",()=>zoom(.2));
    const scaleLabel = text("span", "100%");
    zoomOut.setAttribute("aria-label", "缩小预览");
    zoomIn.setAttribute("aria-label", "放大预览");
    tools.append(previous,pages,next,zoomOut,scaleLabel,zoomIn);
    const viewport = text("div","","scroll file-viewport");
    const pageBody = text("div","","file-page");
    viewport.append(pageBody);
    body.append(tools,viewport);
    let page = 1, total = 1, scale = 1;
    function zoom(by) {
      scale = Math.round((scale+by)*10)/10;
      zoomOut.disabled = scale <= .6;
      zoomIn.disabled = scale >= 2;
      scaleLabel.textContent = Math.round(scale*100)+"%";
      pageBody.style.setProperty("--file-scale",scale);
    }
    function addBlock(block) {
      if (block.kind === "image") {
        const img = document.createElement("img");
        if (!/^data:image\/(?:png|jpeg);base64,[a-z0-9+/]+=*$/i.test(block.image || "")) {
          pageBody.append(text("p", "图片格式不支持。"));
          return;
        }
        img.alt = nameOf(path);
        img.src = block.image;
        pageBody.append(img);
      } else if (block.kind === "table") {
        const table = text("table","");
        for (const row of block.rows || []) {
          const tr = table.insertRow();
          for (const cell of row) tr.insertCell().textContent = cell;
        }
        pageBody.append(table);
      } else pageBody.append(text(block.kind === "code" ? "pre" : "p", block.text || ""));
    }
    async function load(number) {
      const token = ++request;
      previous.disabled = next.disabled = true;
      hint.className = "";
      hint.textContent = "正在读取…";
      if (number === 1 && !pageBody.children.length) tools.hidden = true;
      try {
        const result = await window.pywebview.api.homework_preview(task.id, task.version, group, index, number);
        if (request !== token || !dlg.open || stale()) return;
        if (!result?.success) {
          error(result?.error || "预览不可用，请在本机打开原文件。");
          return;
        }
        pageBody.replaceChildren();
        pageBody.classList.toggle("sheet-text", result.kind === "text");
        pageBody.classList.toggle("sheet-image", result.kind === "image" || !!result.image);
        if (result.kind === "docx" && result.blocks?.length) {
          for (const block of result.blocks) addBlock(block);
        } else if (result.image) addBlock({kind:"image",image:result.image});
        else addBlock({kind:result.kind === "text" ? "code" : "text",text:result.text});
        viewport.scrollTop = viewport.scrollLeft = 0;
        page = result.page || number;
        total = result.pages || 1;
        pages.textContent = page+" / "+total;
        previous.hidden = pages.hidden = next.hidden = total <= 1;
        tools.hidden = false;
        const label = result.kind === "docx" ? "Word 内容预览，排版以原件为准。" :
          result.kind === "pdf" && !result.image ? "PDF 文字预览，版式以原件为准。" : "预览不会修改文件。";
        hint.textContent = [result.warning || label, result.truncated ? "内容较长，仅展示部分。" : ""].join(" ");
      } catch {
        if (request === token) error("无法读取预览，请重新打开文件。");
      } finally {
        if (request === token) {
          previous.disabled = page <= 1;
          next.disabled = page >= total;
        }
      }
    }
    load(1);
  }

  function fileList(task, group, fallback) {
    const list = $(listIDs[group]);
    const rows = (task[group] || []).map((path, index) => {
      const row = text("li","","row");
      const see = button("预览",()=>preview(task,group,index),"btn-sm file-view");
      see.setAttribute("aria-haspopup","dialog");
      row.append(fileLabel(path, group),see);
      const folders = path.split(/[\\/]/).slice(0,-1);
      if (task.folder && folders.length) {
        row.append(button("定位",()=>window.pywebview.api.open_folder([task.folder,...folders].join("/")), "btn-sm"));
      }
      if (group === "personal") {
        const remove = button("移除",()=>{
          dialog("移除个人材料", "移除", t=>action("remove_personal",t,String(index)));
          body.append(fileLabel(path,group),text("p","后续生成不再使用这份材料。原始文件和已有的交付版本会保留。"));
        }, "btn-sm remove-personal");
        row.append(remove);
      }
      return row;
    });
    list.replaceChildren(...rows);
    if (!rows.length) list.append(text("li", fallback, "no-files"));
  }

  function chooseFiles(revise) {
    const t = read().selected;
    const selected = new Set(revise ? bases : t.files.map((_,i)=>i));
    const ordered = () => t.files.map((_, i)=>i).filter(i=>selected.has(i));
    dialog(revise ? "基于现有文件修改" : "选择最终交付文件", revise ? "使用所选" : "另存为定稿", task => {
      if (!revise) return action("select_final",task,JSON.stringify(ordered()));
      bases = ordered();
      $("confirmTranscript").checked = false;
      repaint();
      return true;
    });
    const explain = revise ? "生成时会将勾选文件的当前内容交给模型，包括你在本机保存的修改。全部取消后，将从作业要求和材料重新开始。" :
      "仅将勾选的文件按本机最新内容另存为一个版本，保留当前版本。定稿不会上传至畅课。";
    body.append(text("p",explain));
    function update() {
      invalid = !revise && !selected.size;
      hint.textContent = "已选 " + selected.size + " / " + t.files.length + " 个文件";
      checkModal();
    }
    t.files.forEach((path,i)=>{
      const row = text("label","","check-line");
      const box = text("input","");
      box.type = "checkbox";
      box.checked = selected.has(i);
      box.onchange = () => { if (box.checked) selected.add(i); else selected.delete(i); update(); };
      row.append(box,fileLabel(path,"files"));
      body.append(row);
    });
    update();
  }
  $("revisionFiles").onclick = () => chooseFiles(true);
  $("chooseFinal").onclick = () => chooseFiles(false);
  $("addPersonal").onclick = () => action("import",read().selected,"personal");
  $("addProject").onclick = () => action("import",read().selected,"project");
  $("addFinal").onclick = () => {
    dialog("导入最终文件", "选择文件", t=>action("import",t,"final"));
    body.append(text("p","请一次选全需要交付的文件，最多 32 个，共 32 MiB。将以所选本地文件替换交付清单并另存新版本，保留原文件。"),
      text("p","此操作不会调用模型或提交到畅课。"));
  };

  function analysis(task) {
    const {steps=[], missing=[], formats=[]} = task.analysis || {};
    const root = $("taskAnalysis");
    root.replaceChildren();
    $("missingCount").hidden = !missing.length;
    $("missingCount").textContent = missing.length;
    $("missingCount").title = "有 " + missing.length + " 项待核对";
    if (missing.length) {
      const box = text("section","","missing-box");
      const line = text("div","","row");
      line.append(icon("M12 7v6M12 16v1M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0"),text("h3","待核对 · "+missing.length));
      if (task.kind === "homework") line.append(button("查看材料",()=>showSection("materials"),"btn-sm"));
      const list = text("ul","");
      list.append(...missing.map(item=>text("li",item)));
      box.append(line,list);
      root.append(box);
    }
    if (!steps.length && !formats.length) return;
    const title = text("div","","row brief-title");
    title.append(text("h3","要求拆解"));
    for (const fmt of formats) title.append(text("b",fmt));
    root.append(title);
    if (steps.length) {
      const list = text("ol","","brief-steps");
      list.append(...steps.map(item=>text("li",item)));
      root.append(list);
    }
    root.append(text("p","自动摘取可读取的要求，请对照原文和附件。","work-explain"));
  }

  function runLog(task) {
    const root = $("taskRuns"), runs = task.runs || [];
    const names = {check:"验证命令",command:"命令",experiment:"隔离 Python 实验",unavailable:"未能启动"};
    const artifacts = task.analysis?.artifacts || [];
    root.replaceChildren();
    if (!runs.length) {
      root.append(text("h3","本版没有执行记录"), text("p",
        "这里仅展示实际执行的命令和输出。模型撰写的实验结论不会作为运行记录。","work-explain"));
    } else {
      const title = text("div","","row run-label");
      const checks = runs.filter(run=>["check","experiment","unavailable"].includes(run.kind));
      const latest = checks[checks.length-1];
      const status = !latest ? "仅有普通命令" : latest.kind === "unavailable" ? "未能启动" :
        latest.kind === "experiment" ? latest.verified ? "实验正常结束" : "实验未正常结束" :
        latest.verified ? "验证命令成功" : "验证命令未通过";
      title.append(text("h3","执行记录 · " + runs.length),
        text("span", task.files_changed ? "原版记录" : status,
          latest?.verified && !task.files_changed ? "task-label complete" : "task-label blocked"));
      root.append(title, text("p","记录对应生成当时的文件，手动编辑后需重新运行。退出码 0 表示命令正常结束，请结合原始数据核对结果。","work-explain"));
      runs.forEach((log,i)=>{
        const item = text("details","","run-entry");
        item.open = log === (latest || runs[runs.length-1]);
        const header = text("summary","");
        const type = names[log.kind] || "命令";
        const stamp = formatDate(log.at,true);
        const src = log.source === "codex" ? "Codex · " : "";
        header.append(text("b",(i+1)+". "+src+type),text("time",stamp),
          text("span",Number.isInteger(log.exit_code) ? "退出码 "+log.exit_code : "无退出码",
            "task-label " + (task.files_changed ? "" : log.exit_code === 0 ? "complete" : "blocked")));
        const stream = text("pre","");
        if (log.command) stream.append(text("code",log.command));
        stream.append(text("span",log.output || (log.kind === "command" ? "普通命令仅保留摘要和退出码。" : "无输出")));
        if (log.truncated) stream.append(text("small","日志较长，已截取部分内容。"));
        item.append(header,stream);
        root.append(item);
      });
    }
    if (artifacts.length) {
      root.append(text("h3",task.files_changed ? "当前本机文件" : "本版结果文件","artifacts-title"));
      const list = text("div","","result-links");
      for (const name of artifacts) {
        const idx = task.files.findIndex(p=>nameOf(p)===name);
        if (idx < 0) list.append(text("span",name,"task-label"));
        else list.append(button(name,()=>preview(task,"files",idx)));
      }
      root.append(list);
    }
  }

  function render(task, changed) {
    if (changed) bases = task.files.map((_,i)=>i);
    const count = (id,total) => { $(id).textContent = total; $(id).hidden = total === 0; };
    count("fileTotal",task.files.length);
    count("runCount",task.runs?.length || 0);
    count("materialCount",task.materials.length + (task.personal?.length || 0));
    $("outputHeading").textContent = task.finalized && !task.files_changed ? "最终清单" : "本版文件";
    $("deliveryHint").textContent = task.finalized && !task.files_changed ?
      "已在本机定稿。若手动改动过文件，请重新选择定稿。提交状态以畅课回执为准。" :
      "可选择生成结果或导入手改后的成品。定稿会另存新版本，不会上传到畅课。";
    $("personalHint").textContent = (task.personal?.length ? "已在本机保存副本，源文件保持不变。" :
      "添加代码、数据、图片或文档的副本。工程请先解压。最多 32 个文件，单个 8 MiB，共 16 MiB。") +
      "有个人材料时，自动和批量生成会跳过这份作业。仅在你单独生成时将个人材料发送给所选模型。";
    analysis(task);
    runLog(task);
    fileList(task,"files","暂无交付文件");
    fileList(task,"materials","暂无作业附件");
    fileList(task,"personal","尚未添加个人材料");
    checkModal();
  }

  function controls(editable, revising, rerender) {
    const {selected:t,disabled} = read();
    const ai = taskAI(t), mode = t.course_policy || "inherit";
    repaint = rerender;
    const model = $("taskAI");
    model.hidden = !editable;
    model.disabled = disabled;
    const prefix = t.ai_override ? "本题模型" : "默认模型";
    model.querySelector("span").textContent = prefix + " · " + (ai.label || engines[ai.engine] || "选择引擎");
    model.title = "选择本题模型和推理强度 · " + (ai.error || ai.label || engines[ai.engine]);
    model.classList.toggle("custom",!!t.ai_override);
    const policy = $("coursePolicy");
    policy.disabled = disabled;
    policy.querySelector("span").textContent = "课程策略 · " + choices[mode];
    policy.title = "为「" + t.course + "」设置自动生成策略";
    policy.classList.toggle("custom",mode !== "inherit");
    $("revisionOptions").hidden = !revising;
    $("revisionFiles").textContent = bases.length ? "基于现有文件 · "+bases.length+" / "+t.files.length : "不使用现有文件";
    $("revisionOptions").querySelector("span").textContent = bases.length ?
      "读取所选文件的最新内容，另存为新版本。" : "从题目与材料重新生成。";
    for (const id of ["addPersonal","addProject","addFinal","chooseFinal"]) {
      const btn = $(id), final = id === "addFinal" || id === "chooseFinal";
      btn.hidden = !editable || id === "chooseFinal" && !t.files.length;
      btn.disabled = disabled || final && (t.status === "error" || !!t.sync_error);
    }
    for (const btn of $("personalFiles").querySelectorAll(".remove-personal")) {
      btn.hidden = !editable;
      btn.disabled = disabled;
    }
    $("personalHint").hidden = $("deliveryHint").hidden = !editable;
    checkModal();
  }
  function reset() {
    if (dlg.open) dlg.close();
    clearModal();
    bases = [];
    for (const id of ["taskAnalysis","taskRuns","personalFiles","taskInputs","taskOutputs"]) $(id).replaceChildren();
    for (const id of ["taskAI","coursePolicy"]) {
      $(id).querySelector("span").textContent = "";
      $(id).removeAttribute("title");
    }
  }
  return { render, controls, policies, reset, error, baseFiles:()=>bases.slice() };
}
