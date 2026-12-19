// The chat page. It only talks to our local server (server.py): /api/me, /api/chat, /api/new-chat
// and /logout. It never sees your password or your tokens: the server keeps those.
"use strict";

const $ = (id) => document.getElementById(id);
const state = { busy: false, expiresAt: 0, timer: null, file: null, queue: [] }; // NEW in P6: queue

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
  showEndpoint(me.endpoint, me.endpoints);
  updateUser(me.username);
  clearInterval(state.timer);
  state.timer = setInterval(() => updateUser(me.username), 30000);
  $("prompt").focus();
}

// NEW in P5 step 7: which version of the agent this page talks to (prod, or staging for a new
// version under test). The server keeps the choice; this button only asks it to switch.
function showEndpoint(endpoint, endpoints) {
  let button = $("endpoint");
  if (!button) {
    button = document.createElement("button");
    button.type = "button";
    button.className = "ghost";
    button.id = "endpoint";
    button.title = "Which version of the agent you talk to. Switching starts a new chat.";
    $("new-chat").before(button);
    button.addEventListener("click", switchEndpoint);
  }
  button.dataset.endpoints = JSON.stringify(endpoints || []);
  button.dataset.endpoint = endpoint;
  button.textContent = `Agent: ${endpoint}`;
  button.classList.toggle("active", endpoint !== "prod");
}

async function switchEndpoint() {
  if (state.busy) return;
  const button = $("endpoint");
  const endpoints = JSON.parse(button.dataset.endpoints || "[]");
  const next = endpoints[(endpoints.indexOf(button.dataset.endpoint) + 1) % endpoints.length];
  const response = await post("/api/endpoint", { endpoint: next });
  if (response.status === 401) return showSignIn("expired");
  if (!response.ok) return;
  const { endpoint, chatId, chatCost, totalCost } = await response.json();
  showEndpoint(endpoint, endpoints);
  $("chat-id").textContent = chatId;
  showTotals(chatCost, totalCost);
  for (const node of [...$("messages").children]) if (node.id !== "empty") node.remove();
  $("empty").hidden = false;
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

// NEW in P4: the model sends run_python's input a few characters at a time, as unfinished JSON
// like {"code": "import pandas as pd\nprint(. Close it off to read the code written so far.
// Blank lines before and after the code only take space on the card
const tidyCode = (code) => code.replace(/^\s*\n/, "").replace(/\s+$/, "");

function partialCode(input, key = "code") {
  for (const ending of ['"}', '\\"}', '}', '']) {
    try {
      const value = JSON.parse(input + ending);
      if (value && typeof value[key] === "string") return value[key];
    } catch { /* not readable yet: try the next ending */ }
  }
  return null;
}

class Reply {
  constructor() {
    this.node = div("message assistant");
    this.memory = div("memory-slot");
    this.body = div("body");
    this.footer = div("footer");
    this.node.append(this.memory, this.body, this.footer);
    this.text = null; // the text block being written
    this.tool = null; // the tool call being received
    this.sandboxes = {}; // NEW in P4: sandbox cards by tool call ID
    this.webCards = {}; // NEW in P4: web page cards by tool call ID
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
    if (event.saving === false) this.showPaused();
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

  // NEW in P4: a chat with a file or a web page in it is no longer saved to memory (the agent's
  // FileSafeMemory), so nothing from outside can become a long-term memory about the user
  showPaused() {
    if (this.memory.querySelector(".paused")) return;
    const note = div("memory paused", "📎 This chat has a file or a web page in it, so it isn't saved to memory. Start a New chat to be remembered again.");
    note.title = "Stops anything in a file or a web page from becoming a long-term memory about you";
    this.memory.prepend(note);
  }

  startTool(name, id) {
    this.clearThinking();
    this.text = null; // text after the tool call goes in a new block
    if (name === "run_python") return this.startSandbox(id); // NEW in P4: a card, not a chip
    if (name === "read_web_page") return this.startWeb(id); // NEW in P4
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
    if (this.tool.web) { // NEW in P4: the address is complete; the browser opens it now
      const url = partialCode(this.tool.input, "url");
      if (url !== null) this.tool.web.url.textContent = url;
      this.tool.web.status.textContent = "reading…";
      this.tool = null;
      return;
    }
    if (this.tool.sandbox) { // NEW in P4: the code is complete; the sandbox runs it now
      const code = partialCode(this.tool.input);
      if (code !== null) this.tool.sandbox.code.textContent = tidyCode(code);
      this.tool.sandbox.status.textContent = "running…";
      this.tool = null;
      return;
    }
    let input = {};
    try { input = JSON.parse(this.tool.input || "{}"); } catch { input = { raw: this.tool.input }; }
    const short = Object.values(input).map((v) => (typeof v === "object" ? JSON.stringify(v) : String(v))).join(", ");
    this.tool.args.textContent = short.length > 60 ? short.slice(0, 60) + "…" : short;
    this.tool.pre.textContent = JSON.stringify(input, null, 2);
    this.tool = null;
  }

  // NEW in P4: a card showing the Python the agent runs in the sandbox, and what came back.
  // Everything goes in with textContent: code and output are shown, never run, by the page.
  startSandbox(id) {
    const card = div("sandbox running");
    const head = div("sandbox-head");
    const title = document.createElement("span");
    title.className = "sandbox-title";
    title.textContent = "🐍 Python sandbox";
    const badge = document.createElement("span");
    badge.className = "badge no-internet";
    badge.textContent = "no internet";
    badge.title = "Runs in an AgentCore Code Interpreter with no internet and no AWS permissions";
    const status = document.createElement("span");
    status.className = "sandbox-status";
    status.textContent = "writing code…";
    head.append(title, badge, status);
    const code = document.createElement("pre");
    code.className = "sandbox-code";
    const label = div("sandbox-label", "Output");
    const output = document.createElement("pre");
    output.className = "sandbox-output";
    label.hidden = output.hidden = true;
    card.append(head, code, label, output);
    this.body.append(card);
    const parts = { card, status, code, label, output };
    if (id) this.sandboxes[id] = parts;
    this.tool = { sandbox: parts, input: "" };
  }

  // NEW in P4: the agent says whether the attached file reached the sandbox
  showUpload(upload) {
    const text = upload.ok
      ? `📎 ${upload.name} copied into the Python sandbox · ${Number(upload.rows).toLocaleString()} rows × ${Number(upload.columns)} columns`
      : upload.blocked // NEW in P5: the Bedrock Guardrail refused the file
        ? `📎 ${upload.name} was not passed on. ${upload.blocked}`
        : `📎 ${upload.name} couldn't be copied into the sandbox`;
    this.body.prepend(div(upload.ok ? "upload" : "upload failed", text));
  }

  finishSandbox(run) {
    let parts = this.sandboxes[run.id];
    if (!parts) { this.startSandbox(run.id); parts = this.sandboxes[run.id]; this.tool = null; }
    parts.code.textContent = tidyCode(String(run.code || ""));
    const seconds = Number(run.seconds) || 0;
    parts.card.classList.remove("running");
    parts.card.classList.add(run.ok ? "ok" : "failed");
    parts.status.textContent = run.ok ? `ran in ${seconds.toFixed(2)} s · ✓` : `failed after ${seconds.toFixed(2)} s`;
    parts.output.textContent = String(run.output || "") || "(printed nothing)";
    parts.label.hidden = parts.output.hidden = false;
  }

  // NEW in P4: a card for each web page the agent reads. The address is shown as text, not as a
  // link: it was chosen by the model, possibly from untrusted content. textContent throughout.
  startWeb(id) {
    const card = div("sandbox web running");
    const head = div("sandbox-head");
    const title = document.createElement("span");
    title.className = "sandbox-title";
    title.textContent = "🌐 Web page";
    const badge = document.createElement("span");
    badge.className = "badge read-only";
    badge.textContent = "read only";
    badge.title = "A fresh AgentCore Browser session per page: it reads the text, then closes. No clicks, forms or sign-ins.";
    const status = document.createElement("span");
    status.className = "sandbox-status";
    status.textContent = "choosing a page…";
    head.append(title, badge, status);
    const url = div("web-url");
    const pageTitle = div("web-title");
    const label = div("sandbox-label", "What it read (start)");
    const preview = document.createElement("pre");
    preview.className = "sandbox-output";
    pageTitle.hidden = label.hidden = preview.hidden = true;
    card.append(head, url, pageTitle, label, preview);
    this.body.append(card);
    const parts = { card, status, url, pageTitle, label, preview };
    if (id) this.webCards[id] = parts;
    this.tool = { web: parts, input: "" };
  }

  finishWeb(read) {
    let parts = this.webCards[read.id];
    if (!parts) { this.startWeb(read.id); parts = this.webCards[read.id]; this.tool = null; }
    const seconds = Number(read.seconds) || 0;
    parts.url.textContent = String(read.finalUrl || read.url || "");
    parts.card.classList.remove("running");
    parts.card.classList.add(read.ok ? "ok" : "failed");
    if (!read.ok) {
      parts.status.textContent = "couldn't read it";
      parts.preview.textContent = String(read.error || "");
      parts.preview.hidden = false;
      return;
    }
    const chars = Number(read.chars) || 0;
    parts.status.textContent = `read in ${seconds.toFixed(1)} s · ${chars.toLocaleString()} characters · ✓`;
    parts.pageTitle.textContent = String(read.title || "(no title)");
    // NEW: which words the agent looked for in a long page, and how many passages it found
    if (Array.isArray(read.find) && read.find.length) {
      const found = div("web-find", `🔎 looked for: ${read.find.map(String).join(", ")} · ${Number(read.matched) || 0} passage(s) found`);
      parts.pageTitle.after(found);
    }
    parts.preview.textContent = String(read.preview || "") + (chars > 600 ? " …" : "");
    parts.pageTitle.hidden = parts.label.hidden = parts.preview.hidden = false;
  }

  addChart(chart) {
    this.clearThinking();
    this.text = null;
    try { this.body.append(window.drawChart(chart)); }
    catch (error) { this.body.append(div("error", "This chart couldn't be drawn.")); }
  }

  // NEW in P8: a calendar event the agent PROPOSED. Nothing is written until you press Approve:
  // the press goes to our server (/api/action), and the agent's code (not the model) adds it.
  addProposal(p) {
    this.clearThinking();
    this.text = null;
    const card = div("proposal");
    card.append(div("proposal-head", "📅 Proposed for your “AgentCore Lab” calendar"));
    card.append(div("proposal-title", String(p.summary || "")));
    // The weekday is worked out here from the date, not taken from the model: it once called
    // Saturday 26 December "next Friday", and "Fri"/"Sat" on the card makes that easy to spot.
    const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
    const when = (x) => {
      const text = String((x && x.dateTime) || "");
      const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}:\d{2})/.exec(text);
      if (!m) return text;
      const day = DAYS[new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).getUTCDay()];
      return `${day} ${m[3]}/${m[2]}/${m[1]} ${m[4]}`;
    };
    card.append(div("proposal-line", `${when(p.start)} → ${when(p.end)} (${String((p.start && p.start.timeZone) || "")})`));
    if (p.location) card.append(div("proposal-line", `📍 ${String(p.location)}`));
    // REVIEW: show everything that will be written, notes included, so you approve all of it
    if (p.description) card.append(div("proposal-notes", String(p.description)));
    const buttons = div("proposal-buttons");
    const approve = document.createElement("button");
    approve.textContent = "Approve";
    const deny = document.createElement("button");
    deny.textContent = "Deny";
    deny.className = "secondary";
    const status = div("proposal-status");
    buttons.append(approve, deny);
    card.append(buttons, status);
    this.body.append(card);

    const press = async (choice) => {
      approve.disabled = deny.disabled = true;
      status.textContent = choice === "approve" ? "Adding…" : "…";
      let reply;
      try { reply = await (await post("/api/action", { action: choice, id: String(p.id) })).json(); }
      catch (error) { reply = { actionResult: { ok: false, message: "Could not reach the page's server." } }; }
      if (reply.signedOut) { status.textContent = "Signed out: sign in again."; return; }
      if (reply.connect) { // first time: connect Google Calendar, then press Approve again
        status.textContent = "";
        const link = document.createElement("a");
        link.href = reply.connect.url; // the server only passes Google's or AgentCore's own sign-in pages
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "Connect Google Calendar";
        status.append(link, " (opens Google in a new tab), then press Approve again.");
        approve.disabled = deny.disabled = false;
        return;
      }
      const r = reply.actionResult || { ok: false, message: reply.error || "Something went wrong." };
      status.textContent = `${r.ok ? "✓" : "⚠️"} ${String(r.message || "")} `;
      if (r.ok && typeof r.link === "string" && r.link.startsWith("https://www.google.com/calendar/")) {
        const open = document.createElement("a");
        open.href = r.link; open.target = "_blank"; open.rel = "noopener noreferrer";
        open.textContent = "Open in Google Calendar";
        status.append(open);
      }
      card.classList.add(r.ok ? (choice === "approve" ? "approved" : "denied") : "failed");
      if (!r.ok && choice === "approve") approve.disabled = deny.disabled = false; // let you try again
    };
    approve.addEventListener("click", () => press("approve"));
    deny.addEventListener("click", () => press("deny"));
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
        ...(c.sandboxRuns ? [`Python sandbox: ${dollars(p.sandbox)} (${c.sandboxRuns} run${c.sandboxRuns === 1 ? "" : "s"}, ${c.sandboxSeconds} s, rough)`] : []),
        ...(c.webReads ? [`Browser: ${dollars(p.browser)} (${c.webReads} page${c.webReads === 1 ? "" : "s"}, ${c.webSeconds} s, rough)`] : []),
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
    if (event.proposal) return this.addProposal(event.proposal); // NEW in P8
    if (event.sandbox) return this.finishSandbox(event.sandbox); // NEW in P4
    if (event.upload) return this.showUpload(event.upload); // NEW in P4
    if (event.web) { // NEW in P4
      if (event.saving === false) this.showPaused();
      return this.finishWeb(event.web);
    }
    if (event.cost) { this.cost = event.cost; return showTotals(event.cost.chat, event.cost.session); }
    const e = event.event || {};
    const toolStart = e.contentBlockStart && e.contentBlockStart.start && e.contentBlockStart.start.toolUse;
    const delta = e.contentBlockDelta && e.contentBlockDelta.delta;
    if (toolStart) this.startTool(toolStart.name, toolStart.toolUseId);
    else if (delta && delta.text !== undefined) this.addText(delta.text);
    else if (delta && delta.toolUse) {
      if (!this.tool) return;
      this.tool.input += delta.toolUse.input || "";
      if (this.tool.web) { // NEW in P4: show the address as the model writes it
        const url = partialCode(this.tool.input, "url");
        if (url !== null) this.tool.web.url.textContent = url;
      }
      if (this.tool.sandbox) { // NEW in P4: show the code as the model writes it
        const code = partialCode(this.tool.input);
        if (code !== null) this.tool.sandbox.code.textContent = tidyCode(code);
      }
    }
    else if (e.contentBlockStop) this.finishTool();
    else if (e.metadata && e.metadata.usage) { this.calls += 1; this.tokens += e.metadata.usage.totalTokens || 0; }
  }
}

// ---------- sending a message ----------

async function send(prompt, file = state.file) { // file: NEW in P4, the attached CSV if any
  if (!prompt.trim() && !file) return;
  if (state.busy) return queueMessage(prompt, file); // NEW in P6: it used to be dropped here
  state.busy = true;
  $("send").disabled = true;
  $("empty").hidden = true;
  clearAttachment();
  const user = div("message user");
  const bubble = div("bubble", prompt || "Have a look at the file I attached.");
  if (file) bubble.append(Object.assign(document.createElement("span"), { className: "file", textContent: `📎 ${file.name}` }));
  user.append(bubble);
  $("messages").append(user);
  const reply = new Reply();
  $("messages").append(reply.node);
  $("messages").scrollTop = $("messages").scrollHeight;
  logTurn(prompt);
  let signedOut = false;

  try {
    const response = await fetch("/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(file ? { prompt, file } : { prompt }),
    });
    if (response.status === 401) { signedOut = true; return showSignIn("expired"); }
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
        if (reply.handle(event) === "signedOut") { signedOut = true; return showSignIn("expired"); }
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
    sendNextQueued(signedOut);
  }
}

// NEW in P6: a message written while the agent is still answering waits its turn (one at a time,
// in order), shown faded until it goes. Signed out: the waiting ones are kept but not sent.
function queueMessage(prompt, file) {
  clearAttachment();
  const node = div("message user queued");
  const bubble = div("bubble", prompt || "Have a look at the file I attached.");
  bubble.append(Object.assign(document.createElement("span"), { className: "queued-note", textContent: "sends when this reply is done" }));
  node.append(bubble);
  $("messages").append(node);
  scrollDown();
  state.queue.push({ prompt, file, node });
}

function sendNextQueued(signedOut) {
  if (signedOut || state.queue.length === 0) return;
  const next = state.queue.shift();
  next.node.remove();
  send(next.prompt, next.file);
}

// ---------- attaching a CSV (NEW in P4) ----------

// This check only gives a quick message: the page's server and the agent check the file again.
const MAX_FILE_BYTES = 1_000_000;

function showAttachment(text, bad) {
  $("attachment-name").textContent = text;
  $("attachment").classList.toggle("bad", Boolean(bad));
  $("attachment").hidden = false;
}

function clearAttachment() {
  state.file = null;
  $("file").value = "";
  $("attachment").hidden = true;
}

$("attach").addEventListener("click", () => $("file").click());
$("attachment-remove").addEventListener("click", clearAttachment);

$("file").addEventListener("change", async () => {
  const chosen = $("file").files[0];
  state.file = null;
  if (!chosen) return clearAttachment();
  if (!chosen.name.toLowerCase().endsWith(".csv")) return showAttachment(`${chosen.name}: only .csv files`, true);
  if (chosen.size > MAX_FILE_BYTES) return showAttachment(`${chosen.name}: larger than 1 MB`, true);
  state.file = { name: chosen.name, content: await chosen.text() };
  const kb = Math.max(1, Math.round(chosen.size / 1024));
  showAttachment(`📎 ${chosen.name} · ${kb} KB · sent with your next message`);
  $("prompt").focus();
});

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
