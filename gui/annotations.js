// The report tab may show a Markdown summary. Only offsets in the actual
// document are ever sent to Python. Keep drafts in this login session only.
function reportAnnotations({read, text, refresh, showSection}) {
  const $ = id => document.getElementById("annotation" + id);
  const dialog = $("Dialog"), paper = $("Text"), list = $("List"), picker = $("File");
  const preview = document.getElementById("taskPreview"), popup = $("Popup");
  const drafts = new Map(), latest = new Map();
  const chars = value => Array.from(value).length;
  const key = (task, doc) => JSON.stringify([task.id, task.version, doc.index, doc.member]);
  const current = task => task && task.id === read().selected?.id && task.version === read().selected.version;
  const eligible = (task, path) => task?.kind === "homework" && task.can_generate !== false &&
    ["generated", "blocked"].includes(task.status) && !task.files_changed && /\.(docx|md|txt|pdf|zip)$/i.test(path);
  let active = null;

  function rangeIn(root) {
    const sel = window.getSelection();
    if (!root || !sel?.rangeCount || sel.isCollapsed) return null;
    const range = sel.getRangeAt(0);
    return root.contains(range.commonAncestorContainer) && range.toString().trim() ? range : null;
  }
  function selection(root) {
    const range = rangeIn(root);
    if (!range) return null;
    const prefix = document.createRange();
    prefix.selectNodeContents(root);
    prefix.setEnd(range.startContainer, range.startOffset);
    const lead = prefix.toString(), raw = range.toString(), quote = raw.trim();
    const start = chars(lead) + chars(raw) - chars(raw.trimStart());
    return {start, end:start + chars(quote), quote};
  }

  // Never guess which occurrence to edit if the preview and file differ.
  function matchPreview(root) {
    const sel = selection(root);
    if (!sel) return null;
    const {start, end, quote} = sel, content = Array.from(root.textContent);
    return raw => {
      if (raw === content.join("")) return {start,end,quote};
      for (const radius of [48, 16, 5, 0]) {
        const from = Math.max(0, start - radius);
        const part = content.slice(from, end + radius).join("");
        const pos = raw.indexOf(part);
        if (pos < 0 || pos !== raw.lastIndexOf(part)) continue;
        const offset = chars(raw.slice(0, pos)) + start - from;
        return {start:offset, end:offset + chars(quote), quote};
      }
      return null;
    };
  }

  function selectionTools() {
    const root = dialog.open ? paper : preview;
    const sel = rangeIn(root);
    const canAdd = active?.draft && !active.review && !active.busy;
    $("Add").disabled = !canAdd || !sel;
    popup.hidden = true;
    if (!sel || (dialog.open ? !canAdd : $("Open").hidden || preview.closest("[hidden]"))) return;
    const box = sel.getBoundingClientRect();
    if (!box.width) return;
    const parent = dialog.open ? dialog : document.body;
    if (popup.parentNode !== parent) parent.append(popup);
    const bounds = parent.getBoundingClientRect();
    popup.hidden = false;
    popup.style.left = Math.max(bounds.left+6, Math.min(box.left, bounds.right-popup.offsetWidth-6)) + "px";
    popup.style.top = (box.top - bounds.top > popup.offsetHeight + 6 ?
      box.top-popup.offsetHeight-5 : Math.min(box.bottom+5, bounds.bottom-popup.offsetHeight-6)) + "px";
  }
  document.addEventListener("selectionchange", selectionTools);
  document.addEventListener("scroll", () => { popup.hidden = true; }, true);
  for (const btn of [popup, $("Open"), $("Add")]) btn.onmousedown = e => e.preventDefault();
  $("Open").onclick = () => open(read().selected, -1, preview);
  $("Add").onclick = () => add(selection(paper));
  popup.onclick = () => dialog.open ? $("Add").click() : $("Open").click();

  function notice(message = "", warn = false) {
    $("Status").textContent = message;
    $("Status").classList.toggle("annotation-alert", warn);
  }
  function close() {
    active = null;
    popup.hidden = true;
    dialog.close();
    for (const el of [picker, paper, list, $("Model")]) el.replaceChildren();
    picker.title = $("Model").title = "";
    notice();
  }
  const locked = () => active?.busy === "send" || active?.busy === "save";
  $("Close").onclick = () => { if (!locked()) close(); };
  dialog.oncancel = e => {
    e.preventDefault();
    $("Close").click();
  };

  function update() {
    const task = read().selected;
    $("Open").hidden = !task?.files.some(file => eligible(task, file));
    if (!active) return;
    if (active.busy === "save" && active.task.id === task?.id) return;
    if (!current(active.task) || $("Open").hidden) {
      close();
      showToast("作业已更新，请重新打开报告。");
      return;
    }
    controls(true);
  }
  function controls(polling = false) {
    const {doc, draft, busy, review} = active;
    const notes = draft?.notes || [];
    const invalid = notes.some(n => !n.note.trim() || chars(n.note.trim()) > 1000);
    const total = notes.reduce((sum, n) => sum + chars(n.note.trim()) + n.end - n.start, 0);
    picker.disabled = !!busy;
    $("Close").disabled = locked();
    $("Toggle").hidden = !draft?.token;
    $("Toggle").textContent = review ? "返回批注" : "查看建议";
    $("Toggle").disabled = !!busy;
    $("Add").hidden = !!busy || review;
    $("Help").textContent = review ? "点击高亮查看对应建议" : "选中要改的词句，添加批注";
    $("Count").textContent = (review ? "修改建议" : "我的批注") + " · " + notes.length;
    $("Cancel").hidden = busy !== "send";
    $("Send").hidden = review || busy === "send";
    $("Send").disabled = !!busy || !doc?.ready || !notes.length || invalid ||
      total > 16000 || read().disabled || !!draft?.token;
    $("Send").textContent = notes.length ? "发送 " + notes.length + " 条批注" : "发送批注";
    $("Accept").hidden = !review;
    $("Accept").disabled = !!busy || read().disabled || !draft?.accepted?.size;
    $("Accept").textContent = busy === "save" ? "保存中…" : "另存为新版本";
    $("Privacy").textContent = review ? "仅应用勾选的建议，原文件保留在本机。" :
      "仅发送选文、附近文字和批注，可能计费。跳过写作 Skill 和实验运行。";
    for (const el of list.querySelectorAll("button, textarea, input")) el.disabled = !!busy;
    if (polling) return;  // In particular, preserve a server error through refresh.
    if (busy === "send") notice("正在生成建议，原文件尚未改动。");
    else if (busy === "save") notice("正在另存为新版本…");
    else if (review) notice(draft.edits.some(e => e.replacement !== notes[e.id-1].quote) ?
      "已选 " + draft.accepted.size + " / " + notes.length + " 条建议" :
      "建议均与原文相同，可返回批注调整要求。");
    else if (!busy && doc) {
      if (!doc.ready) notice(doc.error || "请在 AI 设置中配置可用的模型。", true);
      else if (total > 16000) notice("选文与批注共 " + total + " 字，请精简到 16000 字以内。", true);
      else if (invalid) notice("请为每处选文填写修改要求，每条最多 1000 字。", true);
      else if (draft.token) notice("已有建议，修改批注后需要重新请求。");
      else notice(notes.length ? "所有批注将一次发送，可逐条选择采用。" : "先选中原文，再点「添加批注」。");
    }
  }

  async function open(task, index = -1, source = null, member = "") {
    if (!current(task) || locked()) return;
    const initial = matchPreview(source);
    const previous = latest.get(task.id);
    if (!initial && previous?.version === task.version && (index === -1 || index === previous.index && !member)) {
      index = previous.index;
      member = previous.member;
    }
    if (source && source !== preview) document.getElementById("workDialog").close();
    const s = active = {task, busy:"load", review:false, documents:active?.documents};
    popup.hidden = true;
    $("Add").disabled = true;
    $("Model").textContent = "";
    if (!dialog.open) {
      picker.replaceChildren();
      dialog.showModal();
    }
    list.replaceChildren();
    paper.replaceChildren();
    controls();
    notice("正在读取报告…");
    let doc;
    try {
      doc = await window.pywebview.api.homework_annotation_document(task.id, task.version, index, member);
    } catch {}
    if (active !== s || !current(task)) return;
    s.busy = "";
    if (!doc?.success) {
      picker.hidden = !picker.options.length;
      controls();
      notice(doc?.error || "读取失败，请重新打开报告。", true);
      return;
    }
    s.doc = doc;
    s.documents = doc.documents;
    picker.hidden = false;
    picker.replaceChildren(...doc.documents.map((d, i) => new Option(d.name, i)));
    picker.selectedIndex = doc.documents.findIndex(d => d.index === doc.index && d.member === doc.member);
    picker.title = doc.name;
    $("Model").textContent = $("Model").title = doc.model || "未选择模型";
    const id = key(task, doc);
    let draft = drafts.get(id);
    if (!draft || draft.digest !== doc.digest) {
      // Changing the model invalidates suggestions but not the user's instructions.
      const notes = draft?.notes || [], raw = Array.from(doc.text);
      const anchored = notes.every(n => raw.slice(n.start, n.end).join("") === n.quote);
      draft = {notes:anchored ? notes : [], digest:doc.digest};
      drafts.set(id, draft);
    }
    s.draft = draft;
    latest.set(task.id, {version:task.version, index:doc.index, member:doc.member});
    s.review = !!draft.token;
    render();
    $("Scroll").scrollTop = list.scrollTop = 0;
    if (initial && !s.review) add(initial(doc.text));
  }
  picker.onchange = () => {
    const d = active.documents?.[picker.selectedIndex];
    if (d) open(active.task, d.index, null, d.member);
  };

  function add(sel) {
    if (!active?.draft || active.busy || active.review) return;
    const {doc, draft} = active;
    if (!sel || Array.from(doc.text).slice(sel.start, sel.end).join("") !== sel.quote) {
      return notice("预览与原文无法唯一对应，请在报告原文中重新选择。", true);
    }
    const {start, end, quote} = sel;
    if (/[\n\r\t]/.test(quote) || end - start > 2000) return notice("请在同一段内选择不超过 2000 字的内容。", true);
    const overlap = draft.notes.findIndex(n => n.start < end && start < n.end);
    if (overlap >= 0) {
      locate(overlap);
      return notice("选文与第 " + (overlap+1) + " 条批注重叠，请编辑原批注或另选一处。", true);
    }
    if (draft.notes.length >= 32) return notice("一次最多发送 32 条批注。", true);
    draft.token = null;
    draft.notes.push({start,end,quote,note:""});
    window.getSelection().removeAllRanges();
    popup.hidden = true;
    render();
    locate(draft.notes.length - 1);
    list.lastElementChild.querySelector("textarea").focus();
  }

  function locate(i) {
    const mark = paper.querySelector('[data-note="' + i + '"]');
    const card = list.children[i];
    for (const item of dialog.querySelectorAll(".annotation-current")) item.classList.remove("annotation-current");
    for (const node of [mark,card]) {
      node.classList.add("annotation-current");
      node.scrollIntoView({block:"nearest"});
    }
  }
  function cardFor(note, i) {
    const {draft, review} = active;
    const card = text("div", "", "annotation-card"), head = text("div", "", "row");
    const jump = text("button", "批注 " + (i+1), "btn-sm annotation-jump");
    jump.title = "定位到原文";
    jump.onclick = () => locate(i);
    head.append(jump);
    card.append(head, text("p", note.quote, "annotation-quote"));
    if (review) {
      const replacement = draft.edits.find(edit => edit.id === i+1).replacement;
      if (replacement === note.quote) {
        head.append(text("span", "无需修改"));
        card.append(text("p", note.note, "annotation-instruction"));
        return card;
      }
      const label = text("label", "采用", "row"), check = document.createElement("input");
      check.type = "checkbox";
      check.checked = draft.accepted.has(i+1);
      check.setAttribute("aria-label", "采用第 " + (i+1) + " 条建议");
      check.onchange = () => {
        if (check.checked) draft.accepted.add(i+1);
        else draft.accepted.delete(i+1);
        controls();
      };
      label.prepend(check);
      head.append(label);
      card.append(text("p", replacement || "删除选中的文字", replacement ? "annotation-after" : "annotation-delete"),
        text("p", note.note, "annotation-instruction"));
    } else {
      const remove = text("button", "移除", "btn-sm");
      remove.setAttribute("aria-label", "移除第 " + (i+1) + " 条批注");
      remove.onclick = () => {
        draft.notes.splice(i,1);
        draft.token = null;
        render();
      };
      const input = text("textarea", "");
      input.value = note.note;
      input.rows = 3;
      input.placeholder = "描述修改要求，或直接写出替换文字";
      input.setAttribute("aria-label", "第 " + (i+1) + " 条修改要求");
      input.oninput = () => {
        note.note = input.value;
        draft.token = null;
        controls();
      };
      input.onfocus = () => locate(i);
      head.append(remove);
      card.append(input);
    }
    return card;
  }
  function render() {
    const {doc, draft, review} = active;
    const raw = Array.from(doc.text), parts = [];
    let start = 0;
    for (const n of [...draft.notes].sort((a,b) => a.start-b.start)) {
      const i = draft.notes.indexOf(n);
      const mark = text("mark", n.quote);
      mark.dataset.note = i;
      mark.dataset.number = i+1;
      mark.title = "批注 " + (i+1);
      mark.onclick = () => { if (window.getSelection().isCollapsed) locate(i); };
      parts.push(raw.slice(start, n.start).join(""), mark);
      start = n.end;
    }
    parts.push(raw.slice(start).join(""));
    paper.replaceChildren(...parts);
    list.classList.toggle("annotation-review", review);
    list.replaceChildren(...draft.notes.map(cardFor));
    if (!draft.notes.length) {
      list.append(text("p", "还没有批注", "annotation-empty"),
        text("p", "可以标记多处文字，再一次发给 AI。例如选中「效果很好」，要求改为具体的实验结果。"));
    }
    $("Add").disabled = true;
    controls();
  }
  $("Toggle").onclick = () => {
    active.review = !active.review;
    render();
    list.scrollTop = 0;
  };

  async function request(save) {
    const s = active;
    if (!s?.draft || s.busy || !current(s.task) || read().disabled) return;
    const {task,doc,draft} = s, api = window.pywebview.api;
    s.busy = save ? "save" : "send";
    $("Cancel").disabled = false;
    popup.hidden = true;
    controls();
    let result;
    try {
      result = save ? await api.homework_accept_annotations(task.id,task.version,draft.token,[...draft.accepted]) :
        await api.homework_suggest(task.id, task.version, JSON.stringify({
          index:doc.index, member:doc.member, digest:doc.digest,
          comments:draft.notes.map(n => ({...n, note:n.note.trim()}))
        }));
    } catch {}
    if (s !== active) return;
    s.busy = "";
    if (result?.success && save) {
      drafts.delete(key(task, doc));
      close();
      showSection("report");
      showToast("已另存为新版本，原文件保留在本机。");
    } else if (result?.success) {
      draft.edits = result.edits;
      draft.token = result.token;
      draft.accepted = new Set(draft.edits.filter(e => e.replacement !== draft.notes[e.id-1].quote).map(e => e.id));
      s.review = true;
      render();
      list.scrollTop = 0;
    } else if (save && result?.expired) {
      draft.token = null;
      s.review = false;
      render();
      notice("建议已失效，修改要求已保留。请重新发送批注。", true);
    } else {
      controls();
      notice(result?.error || "操作结果未知，请先核对最新状态，避免重复请求。", true);
    }
    refresh();
  }
  $("Send").onclick = () => request(false);
  $("Accept").onclick = () => request(true);
  $("Cancel").onclick = async () => {
    const s = active;
    $("Cancel").disabled = true;
    notice("正在取消请求…");
    try {
      const result = await window.pywebview.api.homework_action("cancel", "", "", "");
      if (result.success) return;
    } catch {}
    if (active === s && s.busy === "send") {
      $("Cancel").disabled = false;
      notice("未能取消，请稍后重试。", true);
    }
  };

  return {open, eligible, update, reset() { drafts.clear(); latest.clear(); close(); }};
}
