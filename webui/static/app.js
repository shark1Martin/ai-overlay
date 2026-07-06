/* Chat front end: streams agent events over SSE, renders questions inline,
 * and surfaces the approval gate. All safety is server-side; this file only
 * displays it. */

const chat = document.getElementById("chat");
const log = document.getElementById("log");
const form = document.getElementById("input-form");
const input = document.getElementById("input-box");
const approvalPanel = document.getElementById("approval-panel");
const approvalTitle = document.getElementById("approval-title");
const approvalPlan = document.getElementById("approval-plan");
const statusPill = document.getElementById("status-pill");
const statusLabel = document.getElementById("status-label");

let currentRun = null;      // run_id of the active run
let awaitingAnswer = false; // true while the agent waits on a clarifying answer
let source = null;          // active EventSource
let thinkingBubble = null;  // the "..." row in the chat while the agent is actively working

function setStatus(state, label) {
  statusPill.className = `status ${state}`;
  statusLabel.textContent = label;
}

function showThinking(label) {
  if (!thinkingBubble) {
    thinkingBubble = document.createElement("div");
    thinkingBubble.className = "msg thinking";
    thinkingBubble.innerHTML =
      `<span class="dots"><span></span><span></span><span></span></span><span class="thinking-label"></span>`;
    chat.appendChild(thinkingBubble);
  }
  thinkingBubble.querySelector(".thinking-label").textContent = label || "working...";
  chat.scrollTop = chat.scrollHeight;
}

function hideThinking() {
  if (thinkingBubble) {
    thinkingBubble.remove();
    thinkingBubble = null;
  }
}

function addMsg(text, cls) {
  const div = document.createElement("div");
  div.className = `msg ${cls}`;
  div.textContent = text;
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
}

function addLog(tag, detail, cls = "") {
  const line = document.createElement("div");
  line.className = `log-line ${cls}`;
  const time = new Date().toLocaleTimeString();
  line.innerHTML = `<span class="tag">[${time}] ${tag}</span> `;
  line.appendChild(document.createTextNode(detail));
  log.appendChild(line);
  log.scrollTop = log.scrollHeight;
}

function showApproval(title, plan) {
  approvalTitle.textContent = title;
  approvalPlan.innerHTML = "";
  for (const item of plan) {
    const row = document.createElement("div");
    const refused = item.status !== "planned" && item.status !== "done";
    const routineRow = item.op === "routine" || item.op === "step" || item.op === "override";
    row.className = "plan-row" + (refused ? " refused" : "");
    if (refused || routineRow) {
      // Routine rows are schedule/step descriptions, not before->after diffs.
      row.innerHTML = `<span class="op"></span><span class="note"></span>`;
      row.querySelector(".op").textContent = item.op;
      row.querySelector(".note").textContent = refused
        ? `${item.src} — ${item.status}`
        : item.src + (item.dst ? ` — ${item.dst}` : "");
    } else {
      row.innerHTML =
        `<span class="op"></span><span class="before"></span><span>&rarr;</span><span class="after"></span>`;
      row.querySelector(".op").textContent = item.op;
      row.querySelector(".before").textContent = item.src;
      row.querySelector(".after").textContent = item.op === "delete" ? "(trash, undoable)" : item.dst;
    }
    approvalPlan.appendChild(row);
  }
  approvalPanel.classList.remove("hidden");
}

/* ---- Routines panel: poll while anything is active, refresh on events ---- */
const routinesBox = document.getElementById("routines");

async function refreshRoutines() {
  try {
    const res = await fetch("/api/routines");
    const data = await res.json();
    routinesBox.innerHTML = "";
    if (!data.routines.length) {
      routinesBox.innerHTML = '<div class="routines-empty">No routines yet.</div>';
      return;
    }
    for (const r of data.routines.slice().reverse()) {
      const row = document.createElement("div");
      row.className = "routine-row";
      const desc = document.createElement("div");
      desc.className = "desc";
      desc.textContent = r.description;
      const meta = document.createElement("div");
      meta.className = "meta";
      meta.innerHTML = `<span class="state-${r.state}">${r.state}</span> · ${r.schedule} · ticks: ${r.ticks_done}` +
        (r.errors ? ` · errors: ${r.errors}` : "");
      row.append(desc, meta);
      if (r.state === "running" || r.state === "pending") {
        const stop = document.createElement("button");
        stop.textContent = "Stop";
        stop.onclick = async () => {
          await fetch(`/api/routines/${r.routine_id}/stop`, { method: "POST" });
          addLog("routine", `stop requested: ${r.description}`, "refused");
          refreshRoutines();
        };
        row.appendChild(stop);
      }
      routinesBox.appendChild(row);
    }
  } catch (e) { /* server briefly unavailable; next poll catches up */ }
}
setInterval(refreshRoutines, 3000);
refreshRoutines();

async function decide(approve) {
  approvalPanel.classList.add("hidden");
  await fetch(`/api/approve/${currentRun}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ approve }),
  });
  addMsg(approve ? "✔ Plan approved." : "✖ Plan cancelled.", approve ? "done" : "error");
}

document.getElementById("approve-btn").onclick = () => decide(true);
document.getElementById("cancel-btn").onclick = () => decide(false);

document.getElementById("undo-btn").onclick = async () => {
  const res = await fetch("/api/undo", { method: "POST" });
  const data = await res.json();
  addMsg(
    data.run_id
      ? `Undo of run ${data.run_id}:\n` + data.results.join("\n")
      : data.results.join("\n"),
    "assistant"
  );
  addLog("undo", data.run_id || "nothing to undo");
};

function listen(runId) {
  if (source) source.close();
  source = new EventSource(`/api/events/${runId}`);

  source.addEventListener("memory_hit", (e) => {
    const d = JSON.parse(e.data);
    setStatus("thinking", "Replaying a learned shortcut...");
    showThinking("replaying from memory...");
    addLog("memory", `matched a cached playbook: "${d.matched_task}" (used ${d.uses}x)`);
  });
  source.addEventListener("memory_replay_stale", () => {
    setStatus("thinking", "Thinking...");
    showThinking("that shortcut didn't fit this time, re-planning...");
    addLog("memory", "cached playbook no longer applied; re-planning from scratch", "refused");
  });
  source.addEventListener("step", (e) => {
    const d = JSON.parse(e.data);
    setStatus("thinking", "Thinking...");
    showThinking(`running ${d.tool}...`);
    addLog(d.tool, JSON.stringify(d.args));
  });
  source.addEventListener("tool_result", (e) => {
    const d = JSON.parse(e.data);
    addLog(`${d.tool} →`, JSON.stringify(d.result).slice(0, 400));
  });
  source.addEventListener("question", (e) => {
    const d = JSON.parse(e.data);
    hideThinking();
    setStatus("waiting", "Waiting for your answer");
    addMsg(d.question, "question");
    awaitingAnswer = true;
    input.placeholder = "Answer the assistant's question...";
    input.focus();
  });
  source.addEventListener("answer", () => {
    setStatus("thinking", "Thinking...");
    showThinking();
  });
  source.addEventListener("approval_required", (e) => {
    const d = JSON.parse(e.data);
    hideThinking();
    setStatus("waiting", "Waiting for your approval");
    showApproval(d.title, d.plan);
    addLog("approval", d.title, "refused");
  });
  source.addEventListener("approval_decision", () => {
    setStatus("thinking", "Thinking...");
    showThinking();
  });
  source.addEventListener("refused", (e) => {
    const d = JSON.parse(e.data);
    addMsg(`Refused: ${d.reason}`, "refused");
    addLog("refused", d.reason, "refused");
  });
  source.addEventListener("routine_started", (e) => {
    const d = JSON.parse(e.data);
    addLog("routine", `started ${d.routine_id} (${d.schedule})`);
    refreshRoutines();
  });
  source.addEventListener("routine_tick", (e) => {
    const d = JSON.parse(e.data);
    addLog("routine", `${d.routine_id} ${d.detail}`, d.ok ? "" : "error");
    refreshRoutines();
  });
  source.addEventListener("routine_end", (e) => {
    const d = JSON.parse(e.data);
    addLog("routine", `${d.routine_id} ${d.state} after ${d.ticks_done} ticks` +
      (d.reason ? ` (${d.reason})` : ""), d.state === "finished" ? "done" : "refused");
    refreshRoutines();
  });
  source.addEventListener("done", (e) => {
    const d = JSON.parse(e.data);
    hideThinking();
    setStatus("done", "Done");
    addMsg(d.summary, "done");
    addLog("done", d.summary, "done");
  });
  source.addEventListener("error", (e) => {
    const d = JSON.parse(e.data);
    hideThinking();
    setStatus("error", "Error");
    addMsg(`Error: ${d.message}`, "error");
    addLog("error", d.message, "error");
  });
  source.addEventListener("end", () => {
    hideThinking();
    source.close();
    source = null;
    currentRun = null;
    input.placeholder = "Describe a task...";
  });
}

form.onsubmit = async (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  addMsg(text, "user");

  if (awaitingAnswer && currentRun) {
    awaitingAnswer = false;
    setStatus("thinking", "Thinking...");
    showThinking();
    await fetch(`/api/answer/${currentRun}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    return;
  }

  setStatus("thinking", "Thinking...");
  showThinking();
  const res = await fetch("/api/task", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!res.ok) {
    hideThinking();
    setStatus("error", "Error");
    addMsg(`Failed to start task: ${await res.text()}`, "error");
    return;
  }
  const data = await res.json();
  currentRun = data.run_id;
  addLog("task", `${data.run_id}: ${text}`);
  listen(currentRun);
};
