// Treat all skill content, including names, URLs and import errors, as plain text.
function skillManager({read, text, engines}) {
  const $ = id => document.getElementById(id);
  const dialog = $("skillsDialog"), confirm = $("skillsConfirm");
  const library = $("skillsLibrary"), editor = $("skillEditor");
  const prompt = $("skillsPrompt"), link = $("skillsLink"), name = $("skillName"), body = $("skillText");
  const engineIds = Object.keys(engines).filter(id => id !== "off");
  let account = 0, busy = false, stale = false, data = null, draft = null, initial = "";
  let returnScroll = 0, returnFocus = null;

  const choices = ["", ...engineIds].map(id => {
    const label = text("label", ""), input = document.createElement("input");
    input.type = "checkbox";
    input.value = id;
    input.onchange = () => {
      if (!id) choices.forEach(item => { item.checked = false; });
      choices[0].checked = !choices.slice(1).some(item => item.checked);
      update();
    };
    label.append(input, text("span", engines[id] || "全部"));
    $("skillEngines").append(label);
    return input;
  });

  function fields() {
    const selected = choices.filter(c => c.checked && c.value).map(c => c.value);
    return {
      name: draft.builtin ? draft.name : name.value.trim(),
      text: draft.builtin ? draft.text : body.value,
      enabled: $("skillEnabled").checked, scope: $("skillScope").value,
      engines: selected.length === engineIds.length ? [] : selected,
    };
  }

  const promptChanged = () => !!data && prompt.value !== data.prompt;
  const editorChanged = () => !!draft && JSON.stringify(fields()) !== initial;

  function message(value = "", error = false) {
    $("skillsFeedback").hidden = !value;
    $("skillsFeedback").classList.toggle("error", error);
    $("skillsMessage").textContent = value;
    $("skillsReload").hidden = !(error && (stale || !data));
  }

  function update() {
    const disabled = read().disabled;
    $("skillsOpen").disabled = disabled;
    if (!dialog.open) return;
    const locked = busy || disabled;
    $("skillsClose").disabled = busy;
    $("skillsReload").disabled = locked;
    $("skillsBusy").hidden = !disabled;
    $("skillBack").disabled = busy;
    library.disabled = editor.disabled = busy;
    if (!data) return;
    const blocked = locked || stale;
    $("skillsPromptState").textContent = promptChanged() ? "有未保存的改动" : "";
    $("skillsPromptCount").textContent = prompt.value.length + " / 8000";
    $("skillsClear").disabled = !prompt.value;
    $("skillsPromptSave").disabled = blocked || !promptChanged();
    $("skillsFetch").disabled = blocked || !link.value.trim();
    for (const button of library.querySelectorAll(".skills-tools button, #skillsRestore")) {
      button.disabled = blocked || data.skills.length >= 20;
    }
    for (const control of $("skillsList").querySelectorAll("input, .skill-remove")) control.disabled = blocked;
    if (draft) {
      $("skillTextCount").textContent = body.value.length + " / 40000";
      $("skillSave").disabled = blocked || !name.value.trim() || !body.value.trim() ||
        (!!draft.id && !editorChanged());
    }
  }

  function ask(question, action, proceed) {
    $("skillsQuestion").textContent = question;
    $("skillsProceed").textContent = action;
    $("skillsProceed").onclick = () => { confirm.close(); proceed(); };
    confirm.showModal();
  }

  function reset() {
    // An old account's delayed preview must not populate a new account's editor.
    account++;
    data = draft = returnFocus = null;
    stale = busy = false;
    initial = prompt.value = name.value = body.value = link.value = "";
    $("skillsProceed").onclick = null;
    $("skillsList").replaceChildren();
    $("skillSource").textContent = $("skillsQuestion").textContent = "";
    $("skillsLinkPanel").hidden = library.hidden = editor.hidden = $("skillControls").hidden = true;
    $("skillsGithub").setAttribute("aria-expanded", "false");
    message();
    confirm.close();
    dialog.close();
    update();
  }

  function leave() {
    if (busy) return;
    if (promptChanged() || editorChanged()) ask("关闭后将丢弃未保存的改动，确认关闭？", "放弃并关闭", reset);
    else reset();
  }

  // The backend checks revisions on every write, including preview tokens.
  async function request(status, invoke, accept) {
    if (busy || read().disabled) return;
    const identity = account;
    busy = true;
    message(status);
    update();
    try {
      const result = await invoke(window.pywebview.api);
      if (identity !== account) return;
      if (result?.cancelled) return message();
      if (!result?.success) {
        stale = stale || !!result?.stale;
        return message(result?.error || "操作未完成，请重试。", true);
      }
      message();
      accept(result);
    } catch {
      if (identity === account) message("暂时无法连接本机助手，请重试。", true);
    } finally {
      if (identity === account) {
        busy = false;
        update();
      }
    }
  }

  function load() {
    request("正在读取本机设置…", api => api.homework_skills(), result => {
      stale = false;
      prompt.value = result.prompt;
      returnScroll = 0;
      showList(result);
    });
  }

  function change(action, payload, status) {
    if (stale) return;
    return request("正在保存…", api => api.homework_skill_change(data.revision, action, payload), result => {
      // A skill edit does not save or replace the separate global prompt draft.
      if (action === "prompt") prompt.value = result.prompt;
      if (draft?.token && !$("skillsLinkPanel").hidden && draft.source?.startsWith("https://github.com/")) {
        link.value = "";
        $("skillsLinkPanel").hidden = true;
        $("skillsGithub").setAttribute("aria-expanded", "false");
      }
      showList(result);
      message(status);
    });
  }

  function showList(result = data) {
    data = result;
    const scroll = draft ? returnScroll : $("skillsBody").scrollTop;
    draft = null;
    initial = name.value = body.value = $("skillSource").textContent = "";
    editor.hidden = $("skillControls").hidden = true;
    library.hidden = false;
    $("skillsTitle").textContent = "总提示词与 Skills";
    $("skillsRestore").hidden = data.skills.some(skill => skill.builtin);
    const count = data.skills.length;
    $("skillsCount").textContent = "已启用 " + data.skills.filter(skill => skill.enabled).length +
      " / " + count + (count >= 20 ? "（已达上限）" : "");
    const list = $("skillsList");
    list.replaceChildren();
    if (!count) list.append(text("li", "还没有 Skill。可手写、导入或恢复内置的高分实验报告。", "skills-empty"));
    for (const skill of data.skills) {
      const row = text("li", "", "row skill-item");
      const summary = text("button", "", "skill-summary");
      const heading = text("span", skill.name);
      if (skill.builtin) heading.append(text("span", "内置", "skill-badge"));
      const scope = skill.scope === "report" ? "仅撰写报告" : "整个生成流程";
      const providers = skill.engines.map(id => engines[id]).join("、") || "全部引擎";
      summary.append(heading, text("small", scope + " · " + providers));
      summary.onclick = () => edit(skill);
      const toggle = text("label", "", "auto-switch"), input = document.createElement("input");
      input.type = "checkbox";
      input.setAttribute("role", "switch");
      input.setAttribute("aria-label", "启用 " + skill.name);
      input.checked = skill.enabled;
      input.onchange = () => {
        input.checked = skill.enabled;
        change("toggle", {id:skill.id, enabled:!skill.enabled}, skill.enabled ? "已停用 Skill" : "已启用 Skill");
      };
      toggle.append(input);
      const open = text("button", skill.builtin ? "查看设置" : "编辑", "btn-sm btn-secondary");
      open.onclick = summary.onclick;
      const remove = text("button", "删除", "btn-sm skill-remove");
      remove.onclick = () => ask("确认删除「" + skill.name + "」？" +
        (skill.builtin ? "删除后可恢复内置版本。" : "删除后无法恢复。"), "删除",
        () => change("delete", {id:skill.id}, "已删除 Skill"));
      row.append(summary, toggle, open, remove);
      list.append(row);
    }
    $("skillsBody").scrollTop = scroll;
    if (returnFocus?.isConnected && !busy) returnFocus.focus({preventScroll:true});
    returnFocus = null;
    update();
  }

  function edit(skill) {
    returnScroll = $("skillsBody").scrollTop;
    returnFocus = document.activeElement;
    if (!stale) message();
    draft = skill;
    library.hidden = true;
    editor.hidden = $("skillControls").hidden = false;
    $("skillsTitle").textContent = skill.builtin ? "内置 Skill 设置" : skill.id ? "编辑 Skill" :
      skill.token ? "预览并安装 Skill" : "新建 Skill";
    name.value = skill.name || "";
    body.value = skill.text || "";
    body.scrollTop = 0;
    name.readOnly = body.readOnly = !!skill.builtin;
    $("skillSource").textContent = (skill.source || "手写") + (skill.builtin ? " · 内置内容只读，可调整适用范围" : "");
    $("skillScope").value = skill.scope || "report";
    $("skillEnabled").checked = skill.enabled ?? true;
    choices.forEach(c => { c.checked = c.value ? !!skill.engines?.includes(c.value) : !skill.engines?.length; });
    $("skillSave").textContent = skill.token ? "确认安装" : "保存 Skill";
    initial = JSON.stringify(fields());
    $("skillsBody").scrollTop = 0;
    if (!busy) (skill.id ? body : name).focus({preventScroll:true});
    update();
  }

  function back() {
    const leaveEditor = () => {
      if (!stale) message();
      showList();
    };
    if (editorChanged()) ask("放弃当前 Skill 未保存的改动？", "放弃修改", leaveEditor);
    else leaveEditor();
  }

  $("skillsOpen").onclick = () => {
    dialog.showModal();
    load();
  };
  $("skillsClose").onclick = leave;
  dialog.oncancel = event => {
    event.preventDefault();
    if (!busy) draft ? back() : leave();
  };
  $("skillsCancel").onclick = () => confirm.close();
  $("skillsReload").onclick = () => {
    if (promptChanged() || editorChanged()) ask("重新加载将丢弃未保存的改动。请先复制想保留的内容。", "重新加载", load);
    else load();
  };
  $("skillsClear").onclick = () => {
    prompt.value = "";
    update();
    prompt.focus();
  };
  $("skillsPromptSave").onclick = () => change("prompt", {prompt:prompt.value}, "总提示词已保存");
  $("skillsRestore").onclick = () => change("restore", {}, "已恢复高分实验报告");
  $("skillsCreate").onclick = () => edit({});
  $("skillsGithub").onclick = () => {
    const panel = $("skillsLinkPanel");
    panel.hidden = !panel.hidden;
    $("skillsGithub").setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) link.focus();
  };
  for (const [id, kind] of [["skillsFile","file"], ["skillsFolder","folder"], ["skillsFetch","github"]]) {
    $(id).onclick = () => request("正在读取 Skill 内容…", api => api.homework_skill_preview(
      data.revision, kind, kind === "github" ? link.value.trim() : ""), edit);
  }
  link.onkeydown = event => {
    if (event.key === "Enter" && !event.isComposing) $("skillsFetch").click();
  };
  $("skillBack").onclick = back;
  $("skillSave").onclick = () => draft.id ?
    change("edit", {id:draft.id, ...fields()}, "Skill 已保存") :
    change("add", {token:draft.token || "", ...fields()}, draft.token ? "已安装 Skill" : "已添加 Skill");
  dialog.oninput = update;
  dialog.onchange = update;
  return {update, reset};
}
