/* Jarvis UI — talks to the local Acer frontend (aiohttp), which relays
   to the Mac backend over WiFi and executes instant actions locally. */

const stream = document.getElementById("stream");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");
const copyBtn = document.getElementById("copy");
const stopBtn = document.getElementById("stop");
const orb = document.getElementById("orb");
const pillBackend = document.getElementById("pill-backend");
const pillOllama = document.getElementById("pill-ollama");
const pillStt = document.getElementById("pill-stt");
const pillMic = document.getElementById("pill-mic");
const pillWake = document.getElementById("pill-wake");
const pillTts = document.getElementById("pill-tts");

let ws = null;
let reconnectDelay = 700;
let lastReply = "";
let planEl = null;       // the <div class="plan"> for the current task
let planItems = [];      // its <li> elements
let history = [];
let historyIndex = -1;

function el(cls, text) {
  const d = document.createElement("div");
  d.className = "line " + cls;
  d.textContent = text;
  stream.appendChild(d);
  stream.scrollTop = stream.scrollHeight;
  // Keep the DOM light on long sessions.
  while (stream.childElementCount > 400) stream.removeChild(stream.firstElementChild);
  return d;
}

function setPill(node, text, level) {
  node.textContent = text;
  node.className = "pill" + (level ? " " + level : "");
}

function connect() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws`);

  ws.onopen = () => {
    reconnectDelay = 700;
    setPill(pillBackend, "ui: linked", "ok");
  };

  ws.onclose = () => {
    setPill(pillBackend, "ui: reconnecting", "warn");
    orb.className = "orb offline";
    setTimeout(connect, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 1.6, 8000);
  };

  ws.onerror = () => ws && ws.close();

  ws.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    handle(msg);
  };
}

function handle(msg) {
  switch (msg.type) {
    case "hello": {
      applyStatus(msg.backend || {});
      if (msg.tts) setPill(pillTts, msg.tts, msg.tts.startsWith("tts ready") ? "ok" : "warn");
      break;
    }
    case "link": {
      const up = !!msg.connected;
      setPill(pillBackend, up ? "mac: online" : "mac: offline", up ? "ok" : "bad");
      orb.className = "orb " + (up ? "online" : "offline");
      if (!up) el("system", "Lost the Mac backend — retrying over WiFi…");
      else el("system", "Connected to the Mac backend.");
      break;
    }
    case "status": applyStatus(msg); break;
    case "task": renderPlan(msg.steps || []); break;
    case "progress": onProgress(msg); break;
    case "transcript": el("user", msg.text); break;
    case "action_result": {
      const label = msg.feedback || msg.action;
      el("action" + (msg.ok ? "" : " bad"),
         `${label}${msg.ok ? "" : " — " + (msg.detail || "failed")}`);
      break;
    }
    case "response":
      lastReply = msg.text;
      el("jarvis", msg.text);
      break;
    case "error":
      el("action bad", msg.message || "error");
      break;
  }
}

/* ---------- multi-step tasks ---------- */

function renderPlan(steps) {
  if (!steps.length) return;
  planEl = document.createElement("div");
  planEl.className = "plan";
  const title = document.createElement("div");
  title.className = "plan-title";
  title.textContent = `PLAN · ${steps.length} STEP${steps.length > 1 ? "S" : ""}`;
  const list = document.createElement("ol");
  planItems = steps.map((label) => {
    const li = document.createElement("li");
    li.textContent = label;
    list.appendChild(li);
    return li;
  });
  planEl.appendChild(title);
  planEl.appendChild(list);
  stream.appendChild(planEl);
  stream.scrollTop = stream.scrollHeight;
}

function markStep(index) {
  planItems.forEach((li, i) => {
    li.classList.toggle("done", i < index - 1);
    li.classList.toggle("active", i === index - 1);
  });
  if (index >= planItems.length) {
    planItems.forEach((li) => { li.classList.remove("active"); li.classList.add("done"); });
  }
}

function onProgress(msg) {
  const phase = msg.phase;
  if (phase === "ack") {
    el("ack", msg.text);
  } else if (phase === "step") {
    markStep(msg.index || 0);
    el("step", `[${msg.index}/${msg.total}] ${msg.text}`);
  } else if (phase === "done") {
    markStep((msg.total || 0) + 1);
    lastReply = msg.text || "";
    el("jarvis", msg.text || "");
    if (msg.details) renderSources(msg.details);
  } else if (phase === "cancelled") {
    el("cancelled", msg.text || "Stopped.");
    if (planItems.length) planItems.forEach((li) => li.classList.remove("active"));
  } else if (phase === "error") {
    el("action bad", msg.text || "Task failed.");
  }
}

function renderSources(details) {
  const web = (details || []).find((d) => d.kind === "web_search" && d.ok);
  if (!web || !web.results || !web.results.length) return;
  const list = web.results.slice(0, 3).map((r) => `${r.title} — ${r.url}`).join("\n");
  el("system", "Sources:\n" + list);
}

function applyStatus(s) {
  if (s.backend) {
    const up = s.backend === "online";
    setPill(pillBackend, up ? "mac: online" : "mac: " + s.backend, up ? "ok" : "bad");
    orb.className = "orb " + (up ? "online" : "offline");
  }
  if (s.ollama) {
    const up = s.ollama === "online";
    setPill(pillOllama, `ollama: ${s.ollama}${s.ollama_model ? " (" + s.ollama_model.split(":")[0] + ")" : ""}`,
            up ? "ok" : "bad");
  }
  if (s.stt) {
    const ready = s.stt.includes("ready");
    setPill(pillStt, "stt: " + (ready ? s.stt.split(" ")[0] : "off"), ready ? "ok" : "warn");
  }
  if (s.mic) {
    const ready = s.mic.includes("ready");
    setPill(pillMic, "mac mic: " + (ready ? "on" : "off"), ready ? "ok" : "warn");
    const n = s.noise || {};
    if (n.threshold) {
      pillMic.title =
        `Noise gate: floor ${n.noise_floor}, threshold ${n.threshold}` +
        (n.rejected ? ` — ${n.rejected} background sound(s) ignored` : "") +
        `\nLast: ${n.last_reject || "—"}`;
    }
  }
  if (s.wake_mode) {
    const phrase = s.wake_phrase || "hey jarvis";
    const level = s.wake_mode === "audio" ? "ok" : s.wake_mode === "text" ? "warn" : "bad";
    pillWake.textContent = `wake: "${phrase}"`;
    pillWake.className = "pill " + level;
    pillWake.title =
      s.wake_mode === "audio"
        ? "Audio wake-word detector active — say it to start a command"
        : s.wake_mode === "text"
        ? "Text gate — transcripts are checked for the phrase (install openwakeword for the audio detector)"
        : "Wake word disabled — Jarvis listens to everything";
  }
}

function send(text) {
  text = (text || "").trim();
  if (!text) return;
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    el("system", "Not linked to the local frontend yet.");
    return;
  }
  ws.send(JSON.stringify({ type: "command", text }));
  history.push(text);
  historyIndex = history.length;
  input.value = "";
}

sendBtn.addEventListener("click", () => send(input.value));

input.addEventListener("keydown", (e) => {
  if (e.key === "Enter") { send(input.value); return; }
  // Up/Down = command history, like a shell.
  if (e.key === "ArrowUp" && history.length) {
    e.preventDefault();
    historyIndex = Math.max(0, historyIndex - 1);
    input.value = history[historyIndex] || "";
  }
  if (e.key === "ArrowDown" && history.length) {
    e.preventDefault();
    historyIndex = Math.min(history.length, historyIndex + 1);
    input.value = history[historyIndex] || "";
  }
});

stopBtn.addEventListener("click", () => {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  ws.send(JSON.stringify({ type: "cancel" }));
  el("system", "Stop requested.");
});

/* Esc stops a running task, like Ctrl-C. */
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "cancel" }));
  }
});

copyBtn.addEventListener("click", () => {
  if (!lastReply) return;
  ws.send(JSON.stringify({ type: "clipboard" }));
  el("system", "Last reply copied to the clipboard.");
});

document.getElementById("mic-help").addEventListener("click", () => {
  el("system",
     "Audio in: the MacBook's mic (Whisper STT). Audio out: these Acer speakers. " +
     "Instant actions run locally here with xdotool/wmctrl — no AI, no network. " +
     "Everything else goes to Ollama on the Mac over WiFi.");
});

connect();
input.focus();
