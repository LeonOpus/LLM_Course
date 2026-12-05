"use strict";

const element = (id) => document.getElementById(id);
const ui = {
  account: element("account"),
  identity: element("identity-context"),
  service: element("service-state"),
  serviceLabel: element("service-label"),
  serviceDetails: element("service-details"),
  retry: element("retry-services"),
  form: element("ask-form"),
  question: element("question"),
  date: element("as-of"),
  method: element("method"),
  ask: element("ask-button"),
  error: element("request-error"),
  answerPanel: element("answer-panel"),
  answer: element("answer-content"),
  answerStatus: element("answer-status"),
  answerContext: element("answer-context"),
  trace: element("trace"),
  traceMetrics: element("trace-metrics"),
  traceCandidates: element("trace-candidates"),
  evidencePanel: element("evidence-panel"),
  evidenceCount: element("evidence-count"),
  evidenceEmpty: element("evidence-empty"),
  citations: element("citation-list"),
  excerpt: element("excerpt"),
  audit: element("audit-section"),
  auditStatus: element("audit-state"),
  auditTable: element("audit-table"),
  auditRows: element("audit-rows"),
  auditRefresh: element("refresh-audit"),
};

const methods = {
  hybrid: "混合检索",
  lexical: "关键词 · BM25",
  vector: "向量检索",
};
const statuses = {answered: "已回答", refused: "缺少依据", clarify: "需要澄清"};
const fallbacks = {
  embedding_unavailable: "向量服务不可用，已改用关键词检索",
  generator_disabled: "未启用生成模型，已返回制度摘录",
  generator_unavailable: "生成模型不可用，已返回制度摘录",
  invalid_model_selection: "模型选源未通过校验，已返回制度摘录",
};
const branches = {
  sz: "深圳",
  gz: "广州",
  all: "通用",
  "*": "通用",
};
const roles = {
  staff: "普通员工",
  risk: "风险专员",
  admin: "知识库管理员",
};
const tenants = {
  demo: "星舟模拟银行",
  partner: "合作机构",
};
const state = {
  token: null,
  loginFailed: false,
  healthFailed: false,
  requests: {},
};

function startRequest(name) {
  stopRequest(name);
  const controller = new AbortController();
  state.requests[name] = controller;
  return controller.signal;
}

function stopRequest(name) {
  state.requests[name]?.abort();
  delete state.requests[name];
}

function detail(message) {
  const error = typeof message === "string" ? message.trim() : "";
  return error ? error.slice(0, 240) : "服务暂时不可用，请稍后重试。";
}

async function call(path, {body, signal, token} = {}) {
  const headers = {Accept: "application/json"};
  if (body) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers,
    signal,
    body: body ? JSON.stringify(body) : undefined,
  });
  const result = await response.json().catch(() => null);
  if (!response.ok || !result) {
    const error = new Error(detail(result?.detail ?? result?.error));
    error.status = response.status;
    throw error;
  }
  return result;
}

function node(tag, content, className) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  result.textContent = content;
  return result;
}

function valueLabel(value, labels) {
  if (!value) return "";
  return Object.hasOwn(labels, value) ? labels[value] : String(value);
}

function unit(value, suffix) {
  return Number.isFinite(value) ? `${value}${suffix}` : "—";
}

function queryEnabled() {
  ui.ask.disabled = !state.token || Boolean(state.requests.ask);
  ui.auditRefresh.disabled = !state.token || Boolean(state.requests.audit);
  ui.retry.hidden = !state.loginFailed && !state.healthFailed;
}

function showError(message = "") {
  ui.error.textContent = message;
  ui.error.hidden = !message;
}

function handleExpiredSession(error) {
  if (error.status !== 401) return;
  state.token = null;
  state.loginFailed = true;
  ui.identity.textContent = "测试身份已过期，请重新连接";
  queryEnabled();
}

function presentEngine(value) {
  if (value === "extractive") return "按检索结果选源";
  if (typeof value === "string") return value;
  if (value?.enabled === false || !value) return "未启用";
  return value.model ?? value.name ?? "已配置";
}

async function loadHealth() {
  const signal = startRequest("health");
  state.healthFailed = false;
  queryEnabled();
  ui.service.dataset.state = "loading";
  ui.serviceLabel.textContent = "正在连接";
  ui.serviceDetails.textContent = "";
  try {
    const health = await call("/api/health", {signal});
    if (signal.aborted) return;
    const supported = Array.isArray(health.methods) ? health.methods : Object.keys(methods);
    for (const option of ui.method.options) {
      option.disabled = !supported.includes(option.value);
    }
    if (ui.method.selectedOptions[0]?.disabled) {
      ui.method.value = supported.find((method) => Object.hasOwn(methods, method)) ?? "";
    }
    const corpus = health.corpus ?? {};
    const counts = Number.isFinite(corpus.documents) && Number.isFinite(corpus.chunks)
      ? `${corpus.documents} 份制度 · ${corpus.chunks} 条检索片段`
      : "";
    const model = presentEngine(health.generator);
    const vectors = presentEngine(health.embedder);
    ui.service.dataset.state = "online";
    ui.serviceLabel.textContent = "服务已连接";
    ui.serviceDetails.textContent = [counts, `选源：${model}`, `向量：${vectors}`].filter(Boolean).join(" · ");
  } catch (error) {
    if (signal.aborted) return;
    state.healthFailed = true;
    ui.service.dataset.state = "offline";
    ui.serviceLabel.textContent = "连接状态未知";
    ui.serviceDetails.textContent = detail(error.message);
  } finally {
    if (!signal.aborted) {
      delete state.requests.health;
      queryEnabled();
    }
  }
}

function resetAnswer(message = "提交问题后，回答和检索结果将显示在这里。") {
  stopRequest("evidence");
  ui.answer.textContent = message;
  ui.answer.classList.add("empty");
  ui.answerStatus.hidden = true;
  ui.answerContext.hidden = true;
  ui.trace.hidden = true;
  ui.trace.open = false;
  ui.evidencePanel.setAttribute("aria-busy", "false");
  ui.evidenceCount.hidden = true;
  ui.evidenceEmpty.hidden = false;
  ui.evidenceEmpty.textContent = "回答引用的制度会出现在这里。";
  ui.citations.replaceChildren();
  ui.excerpt.replaceChildren();
  ui.excerpt.hidden = true;
}

async function authenticate() {
  const signal = startRequest("login");
  stopRequest("ask");
  stopRequest("audit");
  state.token = null;
  state.loginFailed = false;
  ui.ask.textContent = "查询制度";
  queryEnabled();
  resetAnswer();
  showError();
  ui.answerPanel.setAttribute("aria-busy", "false");
  ui.identity.textContent = "正在切换测试身份";
  ui.audit.setAttribute("aria-busy", "false");
  ui.auditRows.replaceChildren();
  ui.auditTable.hidden = true;
  ui.auditStatus.hidden = false;
  ui.auditStatus.textContent = "切换身份后加载记录。";
  try {
    const result = await call("/api/login", {
      signal,
      body: {account: ui.account.value},
    });
    if (signal.aborted) return;
    if (!result.token || !result.account) throw new Error("登录响应缺少测试身份，请重试。");
    state.token = result.token;
    const account = result.account;
    const label = account.label ?? ui.account.selectedOptions[0].textContent;
    const scope = [
      valueLabel(account.tenant, tenants),
      valueLabel(account.branch, branches),
      valueLabel(account.role, roles),
    ].filter(Boolean);
    ui.identity.textContent = `当前范围 · ${scope.length ? scope.join(" · ") : label}`;
    loadAudit();
  } catch (error) {
    if (signal.aborted) return;
    state.loginFailed = true;
    ui.identity.textContent = "测试身份连接失败";
    ui.auditStatus.textContent = "登录后可以查看记录。";
    showError(detail(error.message));
  } finally {
    if (!signal.aborted) {
      delete state.requests.login;
      queryEnabled();
    }
  }
}

function metric(label, value) {
  const pair = document.createElement("div");
  pair.append(node("dt", label), node("dd", value));
  return pair;
}

function renderTrace(trace) {
  if (!trace) return;
  const timings = trace.timings_ms ?? {};
  ui.traceMetrics.replaceChildren(
    metric("实际检索", valueLabel(trace.method, methods) || "—"),
    metric("召回候选", unit(trace.candidate_count, " 条")),
    metric("选源方式", presentEngine(trace.model)),
    metric("检索耗时", unit(timings.retrieval, " ms")),
    metric("选源耗时", unit(timings.generation, " ms")),
    metric("总耗时", unit(timings.total, " ms")),
  );
  if (trace.fallback) {
    ui.traceMetrics.append(metric("降级原因", valueLabel(trace.fallback, fallbacks)));
  }
  const candidates = Array.isArray(trace.candidates) ? trace.candidates : [];
  const rows = candidates.map((candidate) => {
    const fields = [candidate.title, candidate.section, candidate.version];
    if (Number.isFinite(candidate.score)) {
      fields.push(`得分 ${candidate.score.toFixed(3)}`);
    }
    return node("li", fields.filter(Boolean).join(" · ") || candidate.id || "制度片段");
  });
  ui.traceCandidates.replaceChildren(...rows);
  ui.trace.hidden = false;
}

function citationMeta(source) {
  return [source.doc_code, source.version, valueLabel(source.branch, branches)]
    .filter(Boolean).join(" · ");
}

async function openEvidence(source, context, button) {
  const signal = startRequest("evidence");
  for (const other of ui.citations.querySelectorAll("button")) {
    other.setAttribute("aria-pressed", String(other === button));
  }
  ui.evidencePanel.setAttribute("aria-busy", "true");
  ui.excerpt.textContent = "正在读取制度原文…";
  ui.excerpt.hidden = false;

  try {
    const id = encodeURIComponent(source.id);
    const params = new URLSearchParams({as_of: context.asOf});
    const record = await call(`/api/evidence/${id}?${params}`, {signal, token: context.token});
    if (signal.aborted) return;
    const validity = record.valid_from
      ? `生效日期 ${record.valid_from} · ${record.valid_until ? `于 ${record.valid_until} 失效` : "无预定失效日期"}`
      : "";
    ui.excerpt.replaceChildren(
      node("strong", record.section || record.title || "制度原文"),
      node("p", [citationMeta(record), validity].filter(Boolean).join(" · "), "excerpt-meta"),
      node("p", record.text || "原文为空。", "excerpt-text"),
    );
  } catch (error) {
    if (signal.aborted) return;
    ui.excerpt.textContent = detail(error.message);
    button.setAttribute("aria-pressed", "false");
    handleExpiredSession(error);
  } finally {
    if (!signal.aborted) {
      delete state.requests.evidence;
      ui.evidencePanel.setAttribute("aria-busy", "false");
    }
  }
}

function renderAnswer(result, context) {
  const status = Object.hasOwn(statuses, result.status) ? result.status : "";
  ui.answerStatus.className = `answer-status ${status}`;
  ui.answerStatus.textContent = statuses[status] ?? "已返回";
  ui.answerStatus.hidden = false;
  ui.answer.textContent = result.answer || "服务未返回回答正文。";
  ui.answer.classList.remove("empty");
  const scope = [`业务日期 ${context.asOf}`, valueLabel(result.trace?.method ?? context.method, methods)];
  if (result.request_id) scope.push(`请求 ${result.request_id}`);
  ui.answerContext.replaceChildren(...scope.map((value) => node("span", value)));
  ui.answerContext.hidden = false;

  const citations = Array.isArray(result.citations) ? result.citations : [];
  ui.evidenceEmpty.hidden = citations.length > 0;
  ui.evidenceEmpty.textContent = "本次没有引用来源。";
  ui.evidenceCount.textContent = `${citations.length} 条`;
  ui.evidenceCount.hidden = false;
  const rows = citations.map((source, index) => {
    const button = node("button", "", "citation-button");
    button.type = "button";
    button.disabled = !source.id;
    button.setAttribute("aria-controls", "excerpt");
    button.setAttribute("aria-pressed", "false");
    button.append(
      node("strong", `[${index + 1}] ${source.title || source.section || "制度条款"}`),
      node("small", [source.section, citationMeta(source)].filter(Boolean).join(" · ")),
    );
    button.addEventListener("click", () => openEvidence(source, context, button));
    const row = document.createElement("li");
    row.append(button);
    return row;
  });
  ui.citations.replaceChildren(...rows);
  renderTrace(result.trace);
}

async function submitQuestion(event) {
  event.preventDefault();
  if (!state.token || state.requests.ask) return;
  const question = ui.question.value.trim();
  if (!question) {
    showError("请填写一个问题。");
    ui.question.focus();
    return;
  }

  const context = {asOf: ui.date.value, method: ui.method.value, token: state.token};
  const signal = startRequest("ask");
  showError();
  resetAnswer("正在检索当前身份适用的条款…");
  ui.answerPanel.setAttribute("aria-busy", "true");
  ui.ask.textContent = "查询中…";
  queryEnabled();
  try {
    const result = await call("/api/ask", {
      signal,
      token: context.token,
      body: {question, as_of: context.asOf, method: context.method},
    });
    if (signal.aborted) return;
    renderAnswer(result, context);
    loadAudit();
  } catch (error) {
    if (signal.aborted) return;
    resetAnswer("查询未完成。请检查连接后重试。");
    showError(detail(error.message));
    handleExpiredSession(error);
  } finally {
    if (!signal.aborted) {
      delete state.requests.ask;
      ui.answerPanel.setAttribute("aria-busy", "false");
      ui.ask.textContent = "查询制度";
      queryEnabled();
    }
  }
}

const timestamp = new Intl.DateTimeFormat("zh-CN", {
  dateStyle: "short",
  timeStyle: "medium",
  timeZone: "Asia/Shanghai",
});

function renderAudit(items) {
  const list = items.map((entry) => {
    const date = entry.created_at ? new Date(entry.created_at) : null;
    const cells = [
      entry.request_id ?? "—",
      date && Number.isFinite(date.getTime()) ? timestamp.format(date) : entry.created_at || "—",
      entry.as_of ?? "—",
      valueLabel(entry.method, methods) || "—",
      valueLabel(entry.status, statuses) || "—",
      unit(entry.elapsed_ms, " ms"),
    ];
    const row = document.createElement("tr");
    row.append(...cells.map((value, index) => node("td", value, index === 0 ? "request-id" : "")));
    return row;
  });
  ui.auditRows.replaceChildren(...list);
  ui.auditStatus.hidden = list.length > 0;
  ui.auditStatus.textContent = "当前测试身份还没有查询记录。";
  ui.auditTable.hidden = list.length === 0;
}

async function loadAudit() {
  if (!state.token) return;
  const signal = startRequest("audit");
  ui.audit.setAttribute("aria-busy", "true");
  ui.auditStatus.hidden = false;
  ui.auditStatus.textContent = "正在读取最近查询…";
  queryEnabled();
  try {
    const result = await call("/api/audit", {signal, token: state.token});
    if (signal.aborted) return;
    renderAudit(Array.isArray(result.items) ? result.items : []);
  } catch (error) {
    if (signal.aborted) return;
    ui.auditStatus.textContent = detail(error.message);
    handleExpiredSession(error);
  } finally {
    if (!signal.aborted) {
      delete state.requests.audit;
      ui.audit.setAttribute("aria-busy", "false");
      queryEnabled();
    }
  }
}

function updateNavigation() {
  const active = window.location.hash === "#audit-section" ? "#audit-section" : "#workspace";
  for (const link of document.querySelectorAll(".sidebar nav a")) {
    if (link.hash === active) {
      link.setAttribute("aria-current", "location");
    } else {
      link.removeAttribute("aria-current");
    }
  }
}

ui.account.addEventListener("change", authenticate);
ui.form.addEventListener("submit", submitQuestion);
ui.auditRefresh.addEventListener("click", loadAudit);
ui.retry.addEventListener("click", () => {
  if (state.healthFailed) loadHealth();
  if (state.loginFailed) authenticate();
});
for (const button of document.querySelectorAll("[data-question]")) {
  button.addEventListener("click", () => {
    ui.question.value = button.dataset.question;
    ui.date.value = button.dataset.date;
    ui.question.focus();
  });
}
window.addEventListener("hashchange", updateNavigation);
updateNavigation();
loadHealth();
authenticate();
