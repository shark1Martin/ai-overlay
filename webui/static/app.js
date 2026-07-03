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

let currentRun = null;      // run_id of the active run
let awaitingAnswer = false; // true while the agent waits on a clarifying answer
let source = null;          // active EventSource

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
    row.className = "plan-row" + (refused ? " refused" : "");
    if (refused) {
      row.innerHTML = `<span class="op"></span><span class="note"></span>`;
      row.querySelector(".op").textContent = item.op;
      row.querySelector(".note").textContent = `${item.src} — ${item.status}`;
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

  source.addEventListener("step", (e) => {
    const d = JSON.parse(e.data);
    addLog(d.tool, JSON.stringify(d.args));
  });
  source.addEventListener("tool_result", (e) => {
    const d = JSON.parse(e.data);
    addLog(`${d.tool} →`, JSON.stringify(d.result).slice(0, 400));
  });
  source.addEventListener("question", (e) => {
    const d = JSON.parse(e.data);
    addMsg(d.question, "question");
    awaitingAnswer = true;
    input.placeholder = "Answer the assistant's question...";
    input.focus();
  });
  source.addEventListener("approval_required", (e) => {
    const d = JSON.parse(e.data);
    showApproval(d.title, d.plan);
    addLog("approval", d.title, "refused");
  });
  source.addEventListener("refused", (e) => {
    const d = JSON.parse(e.data);
    addMsg(`Refused: ${d.reason}`, "refused");
    addLog("refused", d.reason, "refused");
  });
  source.addEventListener("done", (e) => {
    const d = JSON.parse(e.data);
    addMsg(d.summary, "done");
    addLog("done", d.summary, "done");
  });
  source.addEventListener("error", (e) => {
    const d = JSON.parse(e.data);
    addMsg(`Error: ${d.message}`, "error");
    addLog("error", d.message, "error");
  });
  source.addEventListener("end", () => {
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
    await fetch(`/api/answer/${currentRun}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    return;
  }

  const res = await fetch("/api/task", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!res.ok) {
    addMsg(`Failed to start task: ${await res.text()}`, "error");
    return;
  }
  const data = await res.json();
  currentRun = data.run_id;
  addLog("task", `${data.run_id}: ${text}`);
  listen(currentRun);
};
