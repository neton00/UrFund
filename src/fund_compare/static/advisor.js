const advisor = document.querySelector(".advisor");
const composer = document.querySelector("#chat-composer");
const input = document.querySelector("#chat-input");
const send = document.querySelector("#send-message");
const reset = document.querySelector("#new-conversation");
const log = document.querySelector("#chat-log");
const suggestions = document.querySelector("#chat-suggestions");
const errorBox = document.querySelector("#chat-error");
const criteriaList = document.querySelector("#criteria-list");
const criteriaEmpty = document.querySelector("#criteria-empty");
const counter = document.querySelector("#chat-limit");
const examples = Array.from(suggestions.querySelectorAll("[data-example]"), (item) => item.textContent.trim());
const numberFormat = new Intl.NumberFormat("ko-KR");
let conversationToken = null;
let waiting = false;

function updateComposer() {
  counter.textContent = `${numberFormat.format(input.value.length)} / ${numberFormat.format(input.maxLength)}`;
  send.disabled = waiting || !input.value.trim();
  reset.disabled = waiting;
  suggestions.querySelectorAll("button").forEach((button) => { button.disabled = waiting; });
  send.textContent = waiting ? "응답 중…" : "보내기";
}

function addMessage(role, message) {
  const article = document.createElement("article");
  article.className = `chat-message ${role}`;
  const heading = document.createElement("h2");
  heading.textContent = role === "user" ? "나" : "UrFund";
  const content = document.createElement("p");
  content.textContent = message;
  article.append(heading, content);
  log.append(article);
  return article;
}

function showSuggestions(values) {
  suggestions.replaceChildren();
  for (const value of values || []) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary";
    button.textContent = value;
    button.addEventListener("click", () => {
      input.value = value;
      updateComposer();
      if (conversationToken) composer.requestSubmit();
      else input.focus();
    });
    suggestions.append(button);
  }
}

function updateCriteria(criteria) {
  criteriaList.replaceChildren();
  criteriaList.hidden = !criteria;
  criteriaEmpty.hidden = Boolean(criteria);
  if (!criteria) return;

  const entries = [];
  if (criteria.priority) entries.push(["우선순위", criteria.priority === "risk_grade" ? "낮은 위험" : "짧은 만기"]);
  if (criteria.product_type || criteria.scope_answered) entries.push(["상품 유형", criteria.product_type || "전체 유형"]);
  if (criteria.keyword) entries.push(["관심 상품", criteria.keyword]);
  if (typeof criteria.catalog_match_count === "number") {
    entries.push(["카탈로그 검색 결과", `${numberFormat.format(criteria.catalog_match_count)}건`]);
  }
  for (const filter of criteria.constraints || []) {
    const risk = filter.field === "risk_grade";
    const unit = risk ? "등급" : "개월";
    const operator = { eq: "", lte: " 이하", gte: " 이상" }[filter.op] || "";
    entries.push([risk ? "위험등급" : "만기", `${filter.value}${unit}${operator}`]);
  }
  if (criteria.risk_floor) entries.push(["위험 범위", "보통위험부터 매우 낮은 위험까지"]);
  entries.push(["비교 가능한 후보", `${numberFormat.format(criteria.candidate_count)}건`]);
  for (const [name, value] of entries) {
    const row = document.createElement("div");
    const label = document.createElement("dt");
    const content = document.createElement("dd");
    label.textContent = name;
    content.textContent = value;
    row.append(label, content);
    criteriaList.append(row);
  }
}

function addRecommendation(result) {
  const message = [result.message, result.explanation].filter(Boolean).join("\n");
  const article = addMessage("assistant", message || "조건에 맞는 후보를 비교했어요.");
  if (!result.candidates?.length) return;
  const list = document.createElement("ul");
  list.className = "chat-funds";
  for (const fund of result.candidates) {
    const item = document.createElement("li");
    const name = document.createElement("strong");
    name.textContent = `${fund.product_id} ${fund.product_name}`;
    const details = document.createElement("span");
    details.textContent = `${fund.product_type} / ${fund.risk_grade_label} / 만기 ${fund.maturity_type}`;
    if (fund.product_id === result.selected_id) item.classList.add("selected-fund");
    item.append(name, details);
    list.append(item);
  }
  const source = document.createElement("p");
  source.className = "muted small";
  source.textContent = result.candidates.every((fund) => fund.source_dataset_id === 0)
    ? "가상 시연 데이터"
    : "출처: AI Hub 금융상품·서비스 및 소비자 특성 데이터";
  article.append(list, source);
}

composer.addEventListener("submit", async (event) => {
  event.preventDefault();
  const message = input.value.trim();
  if (waiting || !message) return;
  waiting = true;
  errorBox.hidden = true;
  input.value = "";
  updateComposer();
  const userMessage = addMessage("user", message);
  try {
    const response = await fetch(advisor.dataset.conversationUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": advisor.dataset.csrf },
      body: JSON.stringify({ message, conversation_token: conversationToken }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "응답을 받지 못했어요.");
    conversationToken = result.conversation_token;
    addRecommendation(result);
    updateCriteria(result.criteria);
    showSuggestions(result.suggestions);
    log.scrollTop = log.scrollHeight;
  } catch (error) {
    userMessage.remove();
    input.value = message;
    errorBox.textContent = error.message || "다시 시도해 주세요.";
    errorBox.hidden = false;
  } finally {
    waiting = false;
    updateComposer();
    input.focus();
  }
});

reset.addEventListener("click", () => {
  conversationToken = null;
  log.replaceChildren();
  errorBox.hidden = true;
  input.value = "";
  updateCriteria(null);
  showSuggestions(examples);
  updateComposer();
  input.focus();
});
input.addEventListener("input", updateComposer);
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault();
    composer.requestSubmit();
  }
});
showSuggestions(examples);
updateComposer();
