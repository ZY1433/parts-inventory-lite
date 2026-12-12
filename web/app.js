"use strict";

const $ = selector => document.querySelector(selector);
const stockIcons = { 电阻: "resistor", 电容: "capacitor", 芯片: "chip", 模块: "module", 连接器: "connector", 其他: "other" };
const pageSize = 12;
const format = new Intl.NumberFormat("zh-CN").format;
const filters = [$("#search"), $("#package"), $("#location")];
const partForm = $("#part-form");
let state, editing, adjusting, noticeTimer;
let category = "", view = "all", page = 1;

function node(tag, content, className) {
  const el = document.createElement(tag);
  if (content != null) el.textContent = content;
  if (className) el.className = className;
  return el;
}

function icon(id) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "/icons.svg#" + id);
  svg.append(use);
  return svg;
}

function iconButton(id, label, action) {
  const button = node("button", null, "icon");
  button.type = "button";
  button.setAttribute("aria-label", label);
  button.title = label;
  button.append(icon(id));
  button.onclick = action;
  return button;
}

function notify(message) {
  clearTimeout(noticeTimer);
  $("#notice").textContent = message;
  $("#notice").hidden = false;
  noticeTimer = setTimeout(() => { $("#notice").hidden = true; }, 3000);
}

for (const el of document.querySelectorAll("[data-icon]")) el.prepend(icon(el.dataset.icon));
for (const el of document.querySelectorAll("[data-close]")) el.onclick = () => el.closest("dialog").close();
for (const dialog of document.querySelectorAll("dialog")) {
  const error = node("p");
  error.setAttribute("role", "alert");
  dialog.append(error);
  dialog.querySelector(".title").append(iconButton("close", "关闭窗口", () => dialog.close()));
  dialog.onclose = () => { error.textContent = ""; };
  dialog.oncancel = event => { if (dialog.hasAttribute("aria-busy")) event.preventDefault(); };
}

async function run(task, dialog) {
  const error = dialog?.querySelector("[role=alert]");
  const controls = dialog ? [...dialog.querySelectorAll("button:enabled, input:enabled, textarea:enabled, select:enabled")] : [];
  const focused = document.activeElement;
  if (dialog) {
    if (dialog.hasAttribute("aria-busy")) return;
    dialog.setAttribute("aria-busy", "true");
    error.textContent = "";
    for (const control of controls) control.disabled = true;
  }
  try {
    await task();
  } catch (err) {
    const message = err instanceof TypeError ? "连接本机服务失败，请检查服务后重试。" : err.message;
    if (dialog?.open) {
      error.textContent = message;
      error.scrollIntoView({block: "nearest"});
    } else notify(message);
  } finally {
    if (dialog) {
      dialog.removeAttribute("aria-busy");
      for (const control of controls) control.disabled = false;
      if (dialog.open && controls.includes(focused)) focused.focus({preventScroll: true});
    }
  }
}

async function api(path, body) {
  const headers = {"X-Inventory": "1"};
  const options = {headers};
  if (body !== undefined) {
    const file = body instanceof File;
    if (file && body.size > 8 * 1024 * 1024) throw new Error("请选择不超过 8 MiB 的文件。");
    headers["Content-Type"] = file ? "application/octet-stream" : "application/json";
    options.method = "POST";
    options.body = file ? body : JSON.stringify(body);
  }
  const response = await fetch("/api/" + path, options);
  if (path === "export" && response.ok) return response.blob();
  const data = await response.json();
  if (response.status === 409) await refresh();
  if (!response.ok) throw new Error(data.error || "操作失败，请重试。");
  return data;
}

function optionsFor(control, values) {
  control.replaceChildren(...values.map(value => new Option(value, value)));
}

async function refresh() {
  try {
    state = await api("state");
  } catch {
    $("#status").className = "";
    $("#load-error").hidden = false;
    $("#load-error").textContent = "无法读取最新库存，请检查本机服务并刷新页面。";
    $("#summary").textContent = "库存未同步";
    return false;
  }
  $("#status").className = "ready";
  $("#load-error").hidden = true;
  if (!partForm.elements.category.length) {
    optionsFor(partForm.elements.category, state.categories);
    optionsFor(partForm.elements.source, state.sources);
  }
  for (const key of ["package", "location"]) {
    optionsFor($("#" + key + "s"), [...new Set(state.items.map(item => item[key]).filter(Boolean))].sort());
  }
  $("#export").disabled = !state.items.length;
  $("#send").disabled = !state.ai_ready;
  $("#setup").hidden = state.ai_ready;
  $("#hint").textContent = "库存 ≤ " + state.threshold + " 件计入低库存，含缺货。点击数量可批量增减。";
  drawNav();
  render();
  return true;
}

function filterButton(id, title, count, active, click) {
  const button = node("button", title);
  button.prepend(icon(id === "all" ? "parts" : id === "out" ? "empty" : id));
  button.append(node("span", format(count)));
  button.id = id;
  button.setAttribute("aria-pressed", active);
  button.onclick = () => {
    click();
    drawNav();
    $("#toggle").setAttribute("aria-expanded", "false");
    firstPage();
    if ($("#toggle").offsetWidth) $("#toggle").focus();
    else $("#" + id).focus({preventScroll: true});
  };
  return button;
}

function drawNav() {
  const items = state.items;
  $("#stock").replaceChildren(
    filterButton("all", "全部元件", items.length, view === "all" && !category, () => {
      view = "all";
      category = "";
      for (const input of filters) input.value = "";
    }),
    filterButton("low", "低库存", items.filter(p => p.quantity <= state.threshold).length, view === "low",
      () => { view = view === "low" ? "all" : "low"; }),
    filterButton("out", "已缺货", items.filter(p => p.quantity === 0).length, view === "out",
      () => { view = view === "out" ? "all" : "out"; })
  );
  $("#categories").replaceChildren(...state.categories.map(name =>
    filterButton(stockIcons[name], name, items.filter(p => p.category === name).length,
      category === name, () => { category = category === name ? "" : name; })
  ));
}

function matching() {
  const [q, pkg, place] = filters.map(input => input.value.trim().toLowerCase());
  const has = (value, term) => (value || "").toLowerCase().includes(term);
  const result = state.items.filter(p =>
    (!category || p.category === category) &&
    (view !== "low" || p.quantity <= state.threshold) &&
    (view !== "out" || p.quantity === 0) &&
    has(p.package, pkg) && has(p.location, place) &&
    (!q || [p.name, p.spec, p.category, p.package, p.location, p.notes, p.source, p.purchase_date]
      .some(value => has(value, q)))
  );
  switch ($("#sort").value) {
    case "newest": return result.sort((a,b) => b.id - a.id);
    case "asc": return result.sort((a,b) => a.quantity - b.quantity);
    case "desc": return result.sort((a,b) => b.quantity - a.quantity);
    case "name": return result.sort((a,b) => a.name.localeCompare(b.name, "zh-CN", {numeric:true}));
    default: return result;
  }
}

function rowFor(part) {
  const {id, name, spec, quantity, location} = part;
  const row = node("tr");
  const cell = child => {
    const td = node("td");
    td.append(child);
    row.append(td);
  };
  const open = node("button", null, "part");
  open.onclick = () => edit(part);
  open.title = ["#" + id, part.source, part.purchase_date, part.notes].filter(Boolean).join(" · ");
  const symbol = stockIcons[part.category] || "other";
  const mark = node("span", null, "type " + symbol);
  mark.append(icon(symbol));
  const label = node("span");
  label.append(node("strong", name));
  if (spec) label.append(node("small", spec));
  open.append(mark, label);
  cell(open);
  cell(part.category);
  cell(part.package ? node("span", part.package, "pkg") : "–");
  cell(location || "未填写");

  const stepper = node("div", null, "stepper");
  const amount = node("button", format(quantity), "amount");
  amount.title = "批量调整数量";
  amount.setAttribute("aria-label", name + " 库存 " + quantity + " 件，调整数量");
  amount.onclick = () => {
    adjusting = part;
    $("#adjust p").textContent = [name, spec, "当前 " + format(quantity) + " 件"].filter(Boolean).join(" · ");
    $("#delta").value = 1;
    $("#adjust").showModal();
    $("#delta").select();
  };
  const minus = iconButton("minus", name + " 减少 1 件", () => adjust(id, -1));
  const plus = iconButton("plus", name + " 增加 1 件", () => adjust(id, 1));
  minus.disabled = !quantity;
  stepper.append(minus, amount, plus);
  cell(stepper);
  const status = quantity === 0 ? "out" : quantity <= state.threshold ? "low" : "ok";
  cell(node("span", {out:"已缺货", low:"低库存", ok:"充足"}[status], "state " + status));
  const pencil = iconButton("edit", "编辑 " + name, open.onclick);
  pencil.classList.add("edit");
  cell(pencil);
  return row;
}

function render() {
  if (!state) return;
  const parts = matching();
  const total = parts.reduce((sum,p) => sum + p.quantity, 0);
  const max = Math.max(1, Math.ceil(parts.length / pageSize));
  page = Math.min(page, max);
  const start = (page - 1) * pageSize;
  const slice = parts.slice(start, start + pageSize);
  $("#heading").textContent = [category, {low:"低库存", out:"已缺货"}[view]].filter(Boolean).join(" · ") || "全部元件";
  $("#summary").replaceChildren("共 ", node("b", format(parts.length)), " 种元件 · 库存 ", node("b", format(total)), " 件");
  const labels = filters.map((el,i) => el.value.trim() && ["关键词 ", "封装 ", "位置 "][i] + el.value.trim()).filter(Boolean);
  $("#filters").hidden = !labels.length;
  $("#filters span").textContent = labels.join("  /  ");
  $("tbody").replaceChildren(...slice.map(rowFor));
  $("footer").hidden = !parts.length;
  $("#range").textContent = "第 " + (start + 1) + "–" + (start + slice.length) + " 条，共 " + parts.length + " 条";
  $("#page").textContent = page + " / " + max;
  $("#prev").disabled = page === 1;
  $("#next").disabled = page === max;
  $("#blank").hidden = !!parts.length;
  const empty = !state.items.length;
  $("#blank h2").textContent = empty ? "还没有元件" : "没有匹配的元件";
  $("#blank p").textContent = empty ? "添加第一个元件，或从 CSV 导入已有库存。" : "试试其他关键词，或清除当前筛选。";
  $("#start").textContent = empty ? "新增元件" : "查看全部元件";
  $("#start").onclick = () => empty ? edit() : $("#all").click();
}

function firstPage() {
  page = 1;
  render();
}

$("#toggle").onclick = event => {
  const toggle = event.currentTarget;
  toggle.setAttribute("aria-expanded", toggle.getAttribute("aria-expanded") !== "true");
};
for (const input of filters) input.oninput = firstPage;
$("#sort").onchange = firstPage;
$("#reset").onclick = () => {
  for (const input of filters) input.value = "";
  firstPage();
  $("#search").focus();
};
for (const [id,offset] of [["prev",-1],["next",1]]) {
  $("#" + id).onclick = () => {
    page += offset;
    render();
    window.scrollTo(0,0);
  };
}

function today() {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0,10);
}

function edit(part) {
  editing = part;
  partForm.reset();
  const date = partForm.elements.purchase_date;
  date.type = "date";
  // 保留旧 CSV 中日期控件无法识别的文本。
  if (part?.purchase_date) {
    date.value = part.purchase_date;
    if (!date.value) date.type = "text";
  }
  $("#edit-title").textContent = part ? "编辑元件 #" + part.id : "新增元件";
  $("#save").textContent = part ? "保存修改" : "新增元件";
  $("#remove").hidden = !part;
  $("#timestamps").hidden = !part;
  if (part) {
    for (const input of partForm.elements) if (input.name) input.value = part[input.name] ?? "";
    $("#timestamps").textContent = "创建于 " + part.created_at + " · 更新于 " + part.updated_at;
  } else {
    if (category) partForm.elements.category.value = category;
    partForm.elements.purchase_date.value = today();
  }
  $("#editor").showModal();
}

$("#add").onclick = () => edit();
partForm.onsubmit = event => {
  event.preventDefault();
  const item = Object.fromEntries(new FormData(partForm));
  item.quantity = partForm.elements.quantity.valueAsNumber;
  run(async () => {
    if (editing) await api("update", {id: editing.id, item, original: editing});
    else await api("add", {items: [item]});
    $("#editor").close();
    await refresh();
    notify(editing ? "修改已保存" : "已新增元件");
  }, $("#editor"));
};

$("#remove").onclick = () => {
  $("#confirm p").textContent = "将删除「" + editing.name + "」及其库存 " + format(editing.quantity) + " 件，删除后无法恢复。";
  $("#confirm").showModal();
};
$("#delete").onclick = () => run(async () => {
  await api("delete", {id: editing.id, original: editing, confirmed: true});
  $("#confirm").close();
  $("#editor").close();
  await refresh();
  notify("元件已删除");
}, $("#confirm"));

// 连点加减时依次写入，避免较早的查询结果覆盖最新数量。
let changes = Promise.resolve();
function adjust(id, delta, dialog = null) {
  changes = changes.then(() => run(async () => {
    await api("adjust", {id, delta});
    dialog?.close();
    if (!await refresh()) return;
    const current = state.items.find(p => p.id === id);
    if (current) notify("库存已调整为 " + format(current.quantity) + " 件");
  }, dialog));
}
$("#adjust-form").onsubmit = event => {
  event.preventDefault();
  adjust(adjusting.id, $("#delta").valueAsNumber * Number(event.submitter.value), $("#adjust"));
};

$("#transfer").onclick = () => {
  $("#import-form").reset();
  $("#files").showModal();
};
$("#export").onclick = () => run(async () => {
  const link = node("a");
  link.href = URL.createObjectURL(await api("export"));
  link.download = "电子元件库存_" + today() + ".csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}, $("#files"));
$("#import-form").onsubmit = event => {
  event.preventDefault();
  run(async () => {
    const {count} = await api("csv", $("#csv").files[0]);
    $("#files").close();
    await refresh();
    notify("已导入 " + count + " 条记录");
  }, $("#files"));
};

// 对话、待确认的建议和 BOM 只保存在当前页面。
const ai = $("#ai");
const conversation = $("#conversation");
let historyText = [], bomRows = [], proposals = [];
let previousSharing = false;

function detach() {
  bomRows = [];
  $("#preview").hidden = true;
  $("#preview .scroll").replaceChildren();
  $("#bom").value = "";
}

function propose(items) {
  proposals = items;
  $("#proposal").hidden = !items.length;
  $("#suggestions").replaceChildren(...items.map(p => {
    const fields = [p.category, p.name, p.spec, p.package, format(p.quantity) + " 件",
      p.location, p.source, p.purchase_date, p.link, p.notes];
    return node("div", fields.filter(Boolean).join(" · "));
  }));
}

function record(role, content) {
  const entry = node("div", content, role);
  entry.prepend(node("b", {user: "我", assistant: "DeepSeek", local: "本机"}[role]));
  conversation.append(entry);
  conversation.scrollTop = conversation.scrollHeight;
}

$("#assistant").onclick = () => ai.showModal();
ai.addEventListener("close", () => { $("#share").checked = false; });
$("#clear").onclick = () => {
  conversation.replaceChildren();
  historyText = [];
  propose([]);
  detach();
  $("#chat").reset();
  ai.querySelector("[role=alert]").textContent = "";
};
$("#detach").onclick = detach;
$("#bom").onchange = () => {
  const file = $("#bom").files[0];
  detach();
  if (!file) return;
  run(async () => {
    const {rows, total} = await api("bom", file);
    bomRows = rows;
    const table = node("table");
    for (const values of [["Comment", "Designator", "Footprint"], ...rows.map(r => [r.Comment, r.Designator, r.Footprint])]) {
      const row = table.insertRow();
      for (const value of values) row.append(node(row.rowIndex ? "td" : "th", value));
    }
    $("#preview .scroll").replaceChildren(table);
    $("#preview span").textContent = "共 " + total + " 行，下次发送附带前 " + rows.length + " 行";
    $("#preview").hidden = false;
  }, ai);
};

$("#chat").onsubmit = event => {
  event.preventDefault();
  const text = $("#question").value.trim();
  const share = $("#share").checked;
  const history = previousSharing === share ? historyText.slice(-12) : [];
  run(async () => {
    if (!text) throw new Error("请填写问题或订单文本。");
    if (proposals.length) throw new Error("请先确认或放弃上次的入库建议。");
    $("#share").checked = false;
    $("#send").textContent = "正在请求…";
    try {
      const {answer, items} = await api("chat", {text, history, bom: bomRows, share_inventory: share});
      record("user", text + (bomRows.length ? "\n附带 BOM " + bomRows.length + " 行" : ""));
      record("assistant", answer);
      previousSharing = share;
      historyText = [...history, {role:"user",content:text}, {role:"assistant",content:answer}];
      propose(items);
      $("#question").value = "";
      detach();
      ai.scrollTop = 0;
    } finally {
      $("#send").textContent = "发送给 DeepSeek";
    }
  }, ai);
};

$("#discard").onclick = () => propose([]);
$("#accept").onclick = () => run(async () => {
  const {count} = await api("add", {items: proposals});
  propose([]);
  record("local", "已确认入库 " + count + " 条。");
  await refresh();
}, ai);

refresh();
