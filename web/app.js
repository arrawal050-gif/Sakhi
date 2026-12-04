(() => {
  const htmlEl = document.documentElement;
  const chatShell = document.getElementById("chat-shell");
  const hudShell = document.getElementById("hud-shell");

  const micSwitch = document.getElementById("mic-switch");
  const btnComposerMic = document.getElementById("btn-composer-mic");
  const voiceBadge = document.getElementById("voice-badge");
  const voiceBadgeText = document.getElementById("voice-badge-text");
  const chatStatusDot = document.getElementById("chat-status-dot");
  const chatPhoneDot = document.getElementById("chat-phone-dot");
  const chatPhoneText = document.getElementById("chat-phone-text");

  const heroView = document.getElementById("hero-view");
  const messagesList = document.getElementById("messages-list");
  const recentList = document.getElementById("recent-list");
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");

  // HUD elements
  const reactorWrap = document.getElementById("hud-reactor-btn");
  const reactorState = document.getElementById("hud-reactor-state");
  const hudOrbMic = document.getElementById("hud-orb-mic");
  const hudPhoneStatus = document.getElementById("hud-phone-status");
  const hudTranscript = document.getElementById("hud-transcript");
  const hudForm = document.getElementById("hud-form");
  const hudInput = document.getElementById("hud-input");
  const cpuCanvas = document.getElementById("hud-cpu-chart");
  const cpuCtx = cpuCanvas.getContext("2d");

  let ws = null;
  let micEnabled = false;
  let historyHydrated = false;
  let cpuHistory = new Array(36).fill(0);

  // -------------------------------------------------------------------
  // UI Mode Switching (Chat <-> JARVIS HUD)
  // -------------------------------------------------------------------
  function setUiMode(mode) {
    const isHud = mode === "hud";
    htmlEl.dataset.ui = mode;
    chatShell.hidden = isHud;
    hudShell.hidden = !isHud;
    localStorage.setItem("companion_ui_mode", mode);
  }

  setUiMode(localStorage.getItem("companion_ui_mode") || "chat");

  document.getElementById("btn-switch-to-hud").addEventListener("click", () => setUiMode("hud"));
  document.getElementById("btn-switch-to-chat").addEventListener("click", () => setUiMode("chat"));
  document.getElementById("hud-orb-switch").addEventListener("click", () => setUiMode("chat"));

  // -------------------------------------------------------------------
  // WebSocket Connection to FastAPI (/ws/ui)
  // -------------------------------------------------------------------
  function connectWs() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws/ui`);

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "state") applyState(msg);
        else if (msg.type === "phone_status") applyPhoneStatus(msg.phone_connected);
        else if (msg.type === "transcript") addTranscript(msg);
        else if (msg.type === "telemetry") applyTelemetry(msg);
        else if (msg.type === "cleared") clearTranscripts();
        else if (msg.type === "play_audio" && msg.audio_mp3_b64) {
          const audio = new Audio(`data:audio/mpeg;base64,${msg.audio_mp3_b64}`);
          audio.play().catch(() => {});
        }
      } catch (err) {
        console.error("WS parse error:", err);
      }
    };

    ws.onclose = () => {
      setTimeout(connectWs, 1500);
    };
  }

  function sendWs(payload) {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    }
  }

  // -------------------------------------------------------------------
  // State & Controls
  // -------------------------------------------------------------------
  function applyState(state) {
    micEnabled = Boolean(state.mic_enabled);
    micSwitch.checked = micEnabled;
    btnComposerMic.classList.toggle("active", micEnabled);
    hudOrbMic.classList.toggle("orb-active", micEnabled);

    const status = state.status || (micEnabled ? "listening" : "mic_off");
    applyPhoneStatus(state.phone_connected);

    if (!historyHydrated && Array.isArray(state.history) && state.history.length > 0) {
      historyHydrated = true;
      state.history.forEach((m) => addTranscript(m));
    }

    if (status === "mic_off" || !micEnabled) {
      voiceBadge.className = "voice-badge badge-off";
      voiceBadgeText.textContent = "MIC OFF";
      chatStatusDot.className = "dot dot-off";
      reactorWrap.className = "reactor-wrap state-off";
      reactorState.textContent = "MIC OFF";
    } else if (status === "listening") {
      voiceBadge.className = "voice-badge badge-on";
      voiceBadgeText.textContent = "VOICE DETECTED";
      chatStatusDot.className = "dot dot-on";
      reactorWrap.className = "reactor-wrap state-listening";
      reactorState.textContent = "LISTENING";
    } else if (status === "thinking" || status === "speaking") {
      voiceBadge.className = "voice-badge badge-busy";
      voiceBadgeText.textContent = status.toUpperCase();
      chatStatusDot.className = "dot dot-busy";
      reactorWrap.className = `reactor-wrap state-${status}`;
      reactorState.textContent = status.toUpperCase();
    } else {
      voiceBadge.className = "voice-badge badge-off";
      voiceBadgeText.textContent = status.toUpperCase();
      reactorState.textContent = status.toUpperCase();
    }
  }

  function applyPhoneStatus(connected) {
    chatPhoneDot.className = connected ? "dot dot-on" : "dot dot-off";
    chatPhoneText.textContent = connected ? "Phone: Connected" : "Phone: Waiting";
    hudPhoneStatus.textContent = connected ? "CONNECTED" : "WAITING";
    hudPhoneStatus.className = connected ? "hud-badge-on" : "hud-badge-off";
  }

  function toggleMic(targetState) {
    const next = typeof targetState === "boolean" ? targetState : !micEnabled;
    sendWs({ action: "toggle_mic", enabled: next });
  }

  micSwitch.addEventListener("change", () => toggleMic(micSwitch.checked));
  btnComposerMic.addEventListener("click", () => toggleMic());
  reactorWrap.addEventListener("click", () => toggleMic());
  reactorWrap.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      toggleMic();
    }
  });
  hudOrbMic.addEventListener("click", () => toggleMic());

  // -------------------------------------------------------------------
  // Transcripts & Commands
  // -------------------------------------------------------------------
  function addTranscript(msg) {
    heroView.hidden = true;
    messagesList.hidden = false;

    const bubble = document.createElement("div");
    bubble.className = `msg-bubble ${msg.role === "user" ? "msg-user" : "msg-assistant"}`;

    const meta = document.createElement("div");
    meta.className = "msg-meta";
    const who = msg.role === "user" ? "Anni" : "Sakhi";
    meta.textContent = msg.meta ? `${who} • ${msg.meta} • ${msg.ts || ""}` : `${who} • ${msg.ts || ""}`;

    const body = document.createElement("div");
    body.textContent = msg.text;

    bubble.append(meta, body);
    messagesList.appendChild(bubble);
    document.getElementById("chat-viewport").scrollTop = document.getElementById("chat-viewport").scrollHeight;

    // Update HUD transcript
    const line = `[${msg.ts || ""}] ${who}: ${msg.text}\n`;
    if (hudTranscript.textContent.startsWith("System online.")) hudTranscript.textContent = "";
    hudTranscript.textContent += line;
    hudTranscript.scrollTop = hudTranscript.scrollHeight;

    // Add to sidebar recent list
    if (msg.role === "user") {
      if (recentList.querySelector(".recent-empty")) recentList.innerHTML = "";
      const li = document.createElement("li");
      li.className = "recent-item";
      li.textContent = msg.text;
      li.addEventListener("click", () => sendWs({ action: "send_text", text: msg.text }));
      recentList.prepend(li);
      while (recentList.children.length > 10) recentList.lastElementChild.remove();
    }
  }

  function clearTranscripts() {
    historyHydrated = true;
    messagesList.innerHTML = "";
    messagesList.hidden = true;
    heroView.hidden = false;
    recentList.innerHTML = '<li class="recent-empty">No commands yet</li>';
    hudTranscript.textContent = "Session cleared. Ready.";
  }

  function submitCommand(text) {
    const clean = text.trim();
    if (!clean) return;
    sendWs({ action: "send_text", text: clean });
  }

  chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitCommand(chatInput.value);
    chatInput.value = "";
  });

  hudForm.addEventListener("submit", (e) => {
    e.preventDefault();
    submitCommand(hudInput.value);
    hudInput.value = "";
  });

  document.querySelectorAll("[data-prompt]").forEach((btn) => {
    btn.addEventListener("click", () => submitCommand(btn.dataset.prompt));
  });

  document.getElementById("btn-new-chat").addEventListener("click", () => sendWs({ action: "new_chat" }));
  document.getElementById("hud-orb-clear").addEventListener("click", () => sendWs({ action: "new_chat" }));
  document.getElementById("btn-stop-ai").addEventListener("click", () => sendWs({ action: "interrupt" }));
  document.getElementById("hud-orb-stop").addEventListener("click", () => sendWs({ action: "interrupt" }));
  document.getElementById("btn-ring-phone").addEventListener("click", () => submitCommand("Ring my phone right now."));

  // -------------------------------------------------------------------
  // Live Telemetry & HUD Clock
  // -------------------------------------------------------------------
  function applyTelemetry(t) {
    document.getElementById("hud-cpu-val").textContent = `${t.cpu_pct}%`;
    document.getElementById("hud-net-in").textContent = `${t.net_in_kb} KB/s`;
    document.getElementById("hud-net-out").textContent = `${t.net_out_kb} KB/s`;

    document.getElementById("hud-ram-pct").textContent = `${Math.round(t.ram_pct)}%`;
    document.getElementById("hud-ram-used").textContent = t.ram_used_gb;
    document.getElementById("hud-ram-total").textContent = t.ram_total_gb;
    document.getElementById("hud-ram-fill").style.width = `${t.ram_pct}%`;

    const disksEl = document.getElementById("hud-disks");
    if (Array.isArray(t.disks) && t.disks.length) {
      disksEl.innerHTML = "";
      t.disks.forEach((d) => {
        const row = document.createElement("div");
        row.className = "disk-row";
        row.innerHTML = `
          <span class="disk-pct">${Math.round(d.percent)}%</span>
          <div style="flex:1">
            <div class="hud-bar-label">DRIVE ${d.drive}: (${d.free_gb} GB FREE)</div>
            <div class="hud-seg-bar"><div class="hud-seg-fill ${d.percent > 85 ? "fill-red" : "fill-cyan"}" style="width:${d.percent}%"></div></div>
          </div>
        `;
        disksEl.appendChild(row);
      });
    }

    if (t.battery) {
      document.getElementById("hud-bat-pct").textContent = `${t.battery.percent}% ${t.battery.plugged ? "(CHARGING)" : ""}`;
      document.getElementById("hud-bat-fill").style.width = `${t.battery.percent}%`;
    }

    cpuHistory.push(t.cpu_pct);
    if (cpuHistory.length > 36) cpuHistory.shift();
    drawCpuChart();
  }

  function drawCpuChart() {
    const w = cpuCanvas.width;
    const h = cpuCanvas.height;
    cpuCtx.clearRect(0, 0, w, h);
    cpuCtx.strokeStyle = "rgba(0, 229, 255, 0.15)";
    cpuCtx.lineWidth = 1;
    for (let y = 17; y < h; y += 17) {
      cpuCtx.beginPath();
      cpuCtx.moveTo(0, y);
      cpuCtx.lineTo(w, y);
      cpuCtx.stroke();
    }

    cpuCtx.beginPath();
    cpuHistory.forEach((val, idx) => {
      const x = (idx / (cpuHistory.length - 1)) * w;
      const y = h - (Math.min(100, Math.max(0, val)) / 100) * (h - 6) - 3;
      if (idx === 0) cpuCtx.moveTo(x, y);
      else cpuCtx.lineTo(x, y);
    });
    cpuCtx.strokeStyle = "#00e5ff";
    cpuCtx.lineWidth = 2;
    cpuCtx.stroke();
  }

  setInterval(() => {
    const now = new Date();
    document.getElementById("hud-clock").textContent = now.toTimeString().slice(0, 8);
  }, 1000);

  connectWs();
})();
