// The chat page. It only talks to our local server (server.py): /api/me, /api/chat, /api/new-chat
// and /logout. It never sees your password or your tokens: the server keeps those.
"use strict";

const $ = (id) => document.getElementById(id);
const state = { busy: false, expiresAt: 0, timer: null };

// ---------- small helpers ----------

function div(className, text) {
  const node = document.createElement("div");
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// Money: estimates are small, so show tenths of a cent
function dollars(value) {
  if (value > 0 && value < 0.0005) return "< $0.001";
  return `$${value.toFixed(value < 1 ? 3 : 2)}`;
}

function showTotals(chat, total) {
  $("cost").textContent = `Chat ≈ ${dollars(chat)} · Total ≈ ${dollars(total)}`;
}

async function post(path, body) {
  // The server only accepts posts from this page (it checks the Origin header the browser adds)
  return fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
}

function scrollDown() {
  const box = $("messages");
  if (box.scrollHeight - box.scrollTop - box.clientHeight < 200) box.scrollTop = box.scrollHeight;
}

// ---------- signed in or not ----------

function showSignIn(reason) {
  clearInterval(state.timer);
  $("chat-view").hidden = true;
  $("top-actions").hidden = true;
  $("signin-view").hidden = false;
  const notice = $("signin-notice");
  const reasons = {
    expired: "Your sign-in has expired (it lasts an hour). Please sign in again.",
    failed: "Sign-in didn't complete. Please try again.",
    retry: "That sign-in started before the page's server restarted, or took too long. Please sign in again.",
    signedout: "You've signed out.",
  };
  notice.hidden = !reasons[reason];
  notice.textContent = reasons[reason] || "";
}

function showChat(me) {
  $("signin-view").hidden = true;
  $("chat-view").hidden = false;
  $("top-actions").hidden = false;
  $("chat-id").textContent = me.chatId;
  showTotals(me.chatCost || 0, me.totalCost || 0);
  state.expiresAt = me.expiresAt;
  updateUser(me.username);
  clearInterval(state.timer);
  state.timer = setInterval(() => updateUser(me.username), 30000);
  $("prompt").focus();
}

function updateUser(username) {
  const minutes = Math.max(0, Math.round((state.expiresAt * 1000 - Date.now()) / 60000));
  if (minutes <= 0) return showSignIn("expired");
  $("user").textContent = "";
  const name = document.createElement("strong");
  name.textContent = username;
  $("user").append("Signed in as ", name, ` · ${minutes} min left`);
}

async function start() {
  const reason = new URLSearchParams(location.search).get("signin");
  if (reason) history.replaceState(null, "", "/"); // tidy the address bar
  const me = await (await fetch("/api/me")).json();
  if (me.signedIn) showChat(me);
  else showSignIn(reason);
}

// ---------- behind the scenes ----------

function logEvent(event) {
  const list = $("event-list");
  const delta = event.event && event.event.contentBlockDelta && event.event.contentBlockDelta.delta;
  const last = list.lastElementChild;
  // The model writes its answer AND its tool requests a few characters at a time, one event per
  // piece. Group consecutive pieces of the same kind into one entry showing the joined-up result.
  const piece = delta && delta.text !== undefined ? ["text", delta.text]
    : delta && delta.toolUse ? ["tool input", delta.toolUse.input || ""] : null;
  if (piece && last && last.dataset.kind === piece[0]) {
    last._count += 1;
    last._joined += piece[1];
    last.querySelector("summary").textContent = `${piece[0]} pieces ×${last._count}`;
    last.querySelector("pre").textContent = last._joined;
    return;
  }
  const item = document.createElement("details");
  item.className = "event";
  let kind = Object.keys(event)[0] || "event";
  if (event.event) kind = Object.keys(event.event)[0] || "event";
  const toolStart = event.event && event.event.contentBlockStart && event.event.contentBlockStart.start;
  if (toolStart && toolStart.toolUse) kind = `tool call: ${toolStart.toolUse.name}`;
  if (piece) kind = piece[0];
  if (event.cost) kind = "cost estimate (added by the page's server)";
  item.dataset.kind = kind;
  const summary = document.createElement("summary");
  const pre = document.createElement("pre");
  if (piece) {
    item._count = 1;
    item._joined = piece[1];
    summary.textContent = `${piece[0]} pieces ×1`;
    pre.textContent = piece[1];
  } else {
    summary.textContent = kind;
    pre.textContent = JSON.stringify(event, null, 2);
  }
  item.append(summary, pre);
  list.append(item);
  list.scrollTop = list.scrollHeight;
}

function logTurn(prompt) {
  const marker = div("event-turn", `You: ${prompt.length > 60 ? prompt.slice(0, 60) + "…" : prompt}`);
  $("event-list").append(marker);
}

// ---------- one reply from the agent ----------

class Reply {
  constructor() {
    this.node = div("message assistant");
    this.memory = div("memory-slot");
    this.body = div("body");
    this.footer = div("footer");
    this.node.append(this.memory, this.body, this.footer);
    this.text = null; // the text block being written
    this.tool = null; // the tool call being received
    this.calls = 0;
    this.tokens = 0;
    this.started = performance.now();
    this.body.append(div("thinking", "Thinking…"));
  }

  clearThinking() {
    const thinking = this.body.querySelector(".thinking");
    if (thinking) thinking.remove();
  }

  showMemory(event) {
    this.memory.textContent = "";
    if (!event.memory) {
      this.memory.append(div("memory off", "🧠 Memory is off for this agent"));
      return;
    }
    const recalled = event.recalled || [];
    if (!recalled.length) {
      this.memory.append(div("memory none", "🧠 Nothing recalled for this message"));
      return;
    }
    const box = document.createElement("details");
    box.className = "memory";
    const summary = document.createElement("summary");
    summary.textContent = `🧠 Recalled ${recalled.length} ${recalled.length === 1 ? "memory" : "memories"}`;
    const list = document.createElement("ul");
    for (const item of recalled) {
      const li = document.createElement("li");
      li.textContent = item; // plain text, never HTML
      list.append(li);
    }
    box.append(summary, list);
    this.memory.append(box);
  }

  addText(piece) {
    this.clearThinking();
    if (!this.text) {
      this.text = div("text");
      this.text._source = "";
      this.body.append(this.text);
    }
    this.text._source += piece;
    this.text.innerHTML = window.renderMarkdown(this.text._source); // escaped first, see markdown.js
  }

  startTool(name) {
    this.clearThinking();
    this.text = null; // text after the tool call goes in a new block
    const [where, tool] = name.includes("___") ? ["Gateway", name.split("___").pop()] : ["local", name];
    const chip = document.createElement("details");
    chip.className = "tool";
    const summary = document.createElement("summary");
    const label = document.createElement("span");
    label.className = "tool-name";
    label.textContent = `🔧 ${tool}`;
    const badge = document.createElement("span");
    badge.className = `badge ${where === "Gateway" ? "gateway" : "local"}`;
    badge.textContent = where;
    const args = document.createElement("span");
    args.className = "tool-args";
    summary.append(label, badge, args);
    const pre = document.createElement("pre");
    chip.append(summary, pre);
    this.body.append(chip);
    this.tool = { args, pre, input: "" };
  }

  finishTool() {
    if (!this.tool) return;
    let input = {};
    try { input = JSON.parse(this.tool.input || "{}"); } catch { input = { raw: this.tool.input }; }
    const short = Object.values(input).map((v) => (typeof v === "object" ? JSON.stringify(v) : String(v))).join(", ");
    this.tool.args.textContent = short.length > 60 ? short.slice(0, 60) + "…" : short;
    this.tool.pre.textContent = JSON.stringify(input, null, 2);
    this.tool = null;
  }

  addChart(chart) {
    this.clearThinking();
    this.text = null;
    try { this.body.append(window.drawChart(chart)); }
    catch (error) { this.body.append(div("error", "This chart couldn't be drawn.")); }
  }

  error(message) {
    this.clearThinking();
    this.body.append(div("error", `⚠️ ${message}`));
  }

  finish() {
    this.clearThinking();
    const seconds = ((performance.now() - this.started) / 1000).toFixed(1);
    this.footer.textContent = `${seconds} s · ${this.calls} model call${this.calls === 1 ? "" : "s"} · ${this.tokens.toLocaleString()} tokens`;
    if (this.cost) {
      const c = this.cost, p = c.parts;
      const price = document.createElement("span");
      price.className = "price";
      price.textContent = ` · ≈ ${dollars(c.total)}`;
      price.title = [
        `Model: ${dollars(p.model)} (${c.tokens.input.toLocaleString()} in, ${c.tokens.output.toLocaleString()} out` +
          (c.tokens.cache_read ? `, ${c.tokens.cache_read.toLocaleString()} cached` : "") + ")",
        `Memory: ${dollars(p.memory)} (${c.recalled} recalled)`,
        `Gateway: ${dollars(p.gateway)} (${c.gatewayCalls} tool call${c.gatewayCalls === 1 ? "" : "s"})`,
        `Runtime: ${dollars(p.runtime)} (rough)`,
        `Estimate from AWS prices checked ${c.pricesChecked}. Not included: Memory's background fact extraction.`,
      ].join("\n");
      this.footer.append(price);
    }
  }

  // One event from the agent (the same events `agentcore invoke` printed in P1)
  handle(event) {
    if (event.signedOut) return "signedOut";
    if (event.error) return this.error(event.error);
    if ("recalled" in event) return this.showMemory(event);
    if (event.chart) return this.addChart(event.chart);
    if (event.cost) { this.cost = event.cost; return showTotals(event.cost.chat, event.cost.session); }
    const e = event.event || {};
    const toolStart = e.contentBlockStart && e.contentBlockStart.start && e.contentBlockStart.start.toolUse;
    const delta = e.contentBlockDelta && e.contentBlockDelta.delta;
    if (toolStart) this.startTool(toolStart.name);
    else if (delta && delta.text !== undefined) this.addText(delta.text);
    else if (delta && delta.toolUse) { if (this.tool) this.tool.input += delta.toolUse.input || ""; }
    else if (e.contentBlockStop) this.finishTool();
    else if (e.metadata && e.metadata.usage) { this.calls += 1; this.tokens += e.metadata.usage.totalTokens || 0; }
  }
}

// ---------- sending a message ----------

async function send(prompt) {
  if (state.busy || !prompt.trim()) return;
  state.busy = true;
  $("send").disabled = true;
  $("empty").hidden = true;
  const user = div("message user");
  user.append(div("bubble", prompt));
  $("messages").append(user);
  const reply = new Reply();
  $("messages").append(reply.node);
  $("messages").scrollTop = $("messages").scrollHeight;
  logTurn(prompt);

  try {
    const response = await fetch("/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ prompt }),
    });
    if (response.status === 401) return showSignIn("expired");
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      reply.error(body.error || `The page's server returned HTTP ${response.status}.`);
      return;
    }
    // The reply streams in as one JSON event per line
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        logEvent(event);
        if (reply.handle(event) === "signedOut") return showSignIn("expired");
        scrollDown();
      }
    }
  } catch (error) {
    reply.error("Lost the connection to the page's server. Is server.py still running?");
  } finally {
    reply.finish();
    state.busy = false;
    $("send").disabled = false;
    $("prompt").focus();
  }
}

// ---------- buttons and keys ----------

$("composer").addEventListener("submit", (event) => {
  event.preventDefault();
  const prompt = $("prompt").value;
  $("prompt").value = "";
  $("prompt").style.height = "";
  send(prompt);
});

$("prompt").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
});

$("prompt").addEventListener("input", () => {
  const box = $("prompt");
  box.style.height = "";
  box.style.height = `${Math.min(box.scrollHeight, 200)}px`;
});

for (const button of document.querySelectorAll(".suggestion")) {
  button.addEventListener("click", () => send(button.textContent));
}

$("new-chat").addEventListener("click", async () => {
  if (state.busy) return;
  const response = await post("/api/new-chat");
  if (response.status === 401) return showSignIn("expired");
  const { chatId, chatCost, totalCost } = await response.json();
  $("chat-id").textContent = chatId;
  showTotals(chatCost, totalCost);
  for (const node of [...$("messages").children]) if (node.id !== "empty") node.remove();
  $("empty").hidden = false;
  $("prompt").focus();
});

$("toggle-events").addEventListener("click", () => {
  const open = $("events").hidden;
  $("events").hidden = !open;
  $("toggle-events").setAttribute("aria-expanded", String(open));
  $("toggle-events").classList.toggle("active", open);
});

$("clear-events").addEventListener("click", () => { $("event-list").textContent = ""; });

$("sign-out").addEventListener("click", async () => {
  const response = await post("/logout");
  const { redirect } = await response.json().catch(() => ({}));
  if (redirect) location.href = redirect; // Cognito ends its own sign-in, then sends you back here
  else showSignIn("signedout");
});

start();
