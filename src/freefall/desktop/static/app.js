(() => {
  const TOKEN = window.__ATLAS_TOKEN__ || "";
  const $ = (id) => document.getElementById(id);

  async function api(path, opts = {}) {
    const headers = Object.assign({ "X-Atlas-Token": TOKEN }, opts.headers || {});
    if (opts.body && typeof opts.body !== "string") {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(path, Object.assign({}, opts, { headers }));
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) {
      throw new Error("Session restarted — press Ctrl+R (or Ctrl+F5) to reload this tab with the new token.");
    }
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function showError(msg) {
    const el = $("globalError");
    if (!el) return;
    el.textContent = msg || "";
    el.hidden = !msg;
  }

  function stateBadgeClass(state) {
    if (state === "COMPLETED") return "badge ok";
    if (state === "FAILED" || state === "CANCELLED") return "badge danger";
    if (state === "IDLE") return "badge";
    return "badge warn";
  }

  // ---- Tabs ----
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${btn.dataset.tab}`));
      if (btn.dataset.tab === "windows") loadWindows();
      if (btn.dataset.tab === "devices") loadPairing();
      if (btn.dataset.tab === "memory") loadMemory();
      if (btn.dataset.tab === "tasks") loadTasks();
      if (btn.dataset.tab === "settings") { loadVoices(); loadMicDevices(); }
    });
  });

  // ---- Theme ----
  $("themeBtn").addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme;
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    $("themeBtn").textContent = next === "dark" ? "Light" : "Dark";
  });

  // ---- Status ----
  async function loadStatus() {
    try {
      const s = await api("/api/status");
      $("stateBadge").textContent = s.assistant_state;
      $("stateBadge").className = stateBadgeClass(s.assistant_state);
      $("modeBadge").textContent = s.allow_desktop_control ? "CONTROL ON" : s.mode.toUpperCase();
      $("modeBadge").className = s.allow_desktop_control ? "badge ok" : "badge subtle";
      $("controlToggleBtn").dataset.on = s.allow_desktop_control ? "1" : "0";
      if (!controlArmed) {
        $("controlToggleBtn").textContent = s.allow_desktop_control ? "Control: ON" : "Control: Off";
        $("controlToggleBtn").classList.toggle("listening", Boolean(s.allow_desktop_control));
      }
      if (s.windows_backend) {
        const wb = s.windows_backend;
        $("backendBadge").textContent = wb.kind === "native-rust" ? "WGC+UIA" : "MSS";
        $("backendBadge").className = wb.kind === "native-rust" ? "badge ok" : "badge warn";
        $("backendHint").textContent = wb.kind === "native-rust"
          ? "Using native Rust freefall-windows.exe (WGC capture, UI Automation, password-manager blackout)."
          : "Native freefall-windows.exe not found; using Python mss dry-run fallback (no password-manager blackout).";
      }
      $("modeSelect").value = s.mode;
      $("targetAppInput").value = s.target_app || "";
      $("statusDot").className = s.assistant_state === "IDLE" ? "dot" : "dot busy";

      const provSel = $("providerSelect");
      if (!provSel.options.length) {
        s.providers.forEach((p) => {
          const o = document.createElement("option");
          o.value = p;
          o.textContent = p;
          provSel.appendChild(o);
        });
      }
      provSel.value = s.provider;

      $("ttsEnabled").checked = Boolean(s.tts.enabled);
      if ($("ttsSpec") && s.tts.backend) {
        $("ttsSpec").value = s.tts.backend;
      }
      if ($("ttsVoice") && s.tts.voice) {
        $("ttsVoice").value = s.tts.voice;
      }
      $("ttsSpeed").value = String(s.tts.speed);
      $("ttsSpeedVal").textContent = `${Number(s.tts.speed).toFixed(1)}×`;
      if (s.stt) {
        $("sttLangSelect").value = s.stt.language || "en";
        const hk = s.stt.hotkey ? ` · Global hotkey: ${s.stt.hotkey}` : "";
        $("sttHint").textContent = `Hands-free STT: ${s.stt.backend}${hk} (auto-send on silence, stays listening).`;
        if (s.stt.handsfree) {
          setMicUI(true, s.stt.handsfree_text || "Listening… speak naturally (auto-sends when you pause)");
        } else if (listening && !s.stt.listening) {
          setMicUI(false);
        }
      }
      const approval = s.pending_approval;
      $("approvalCard").hidden = !approval;
      if (approval) {
        $("approvalText").textContent = ` ${approval.summary}`;
      }
      if (s.assistant_state !== "IDLE" || (s.stt && s.stt.handsfree)) startPolling();
      else stopPolling();

      const keySel = $("keyNameSelect");
      if (!keySel.options.length) {
        s.keys.forEach((k) => {
          const o = document.createElement("option");
          o.value = k.name;
          o.textContent = k.name;
          keySel.appendChild(o);
        });
      }
      const keysList = $("keysList");
      keysList.innerHTML = "";
      s.keys.forEach((k) => {
        const row = document.createElement("div");
        row.className = "card-row";
        const labelSpan = document.createElement("span");
        const codeEl = document.createElement("code");
        codeEl.textContent = k.name;
        labelSpan.appendChild(codeEl);
        const badge = document.createElement("span");
        badge.className = k.configured ? "badge ok" : "badge";
        badge.textContent = k.source;
        row.append(labelSpan, badge);
        if (k.source === "vault") {
          const del = document.createElement("button");
          del.className = "btn danger";
          del.textContent = "Remove";
          del.onclick = async () => {
            await api(`/api/keys/${encodeURIComponent(k.name)}`, { method: "DELETE" });
            loadStatus();
          };
          row.appendChild(del);
        }
        keysList.appendChild(row);
      });
      showError(s.last_error);
    } catch (e) {
      $("statusDot").className = "dot err";
      showError(e.message);
    }
  }

  // ---- Chat ----
  async function loadMessages() {
    const { messages } = await api("/api/messages");
    const list = $("chatList");
    if (!messages.length) return;
    list.innerHTML = "";
    messages.forEach((m) => {
      const div = document.createElement("div");
      div.className = `msg ${m.role}`;
      div.textContent = m.text;
      if (m.role !== "system") {
        const meta = document.createElement("span");
        meta.className = "msg-meta";
        meta.textContent = m.task_id ? `#${m.task_id} · ${m.source}` : m.source;
        div.appendChild(meta);
      }
      list.appendChild(div);
    });
    list.scrollTop = list.scrollHeight;
  }

  let pollTimer = null;
  function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(() => {
      Promise.all([loadStatus(), loadMessages(), loadTasks()]).catch(() => {});
    }, 400);
  }
  function stopPolling() {
    if (!pollTimer) return;
    clearInterval(pollTimer);
    pollTimer = null;
  }

  async function sendCommand(text) {
    const trimmed = (text || "").trim();
    if (!trimmed) return;
    $("sendBtn").disabled = true;
    try {
      showError("");
      await api("/api/command", { method: "POST", body: { text: trimmed, async: true } });
      $("commandInput").value = "";
      startPolling();
      await Promise.all([loadMessages(), loadTasks(), loadStatus()]);
    } catch (e) {
      showError(e.message);
    } finally {
      $("sendBtn").disabled = false;
    }
  }

  $("approveBtn").addEventListener("click", async () => {
    await api("/api/tasks/approve", { method: "POST" }).catch(() => {});
    await Promise.all([loadStatus(), loadTasks(), loadMessages()]);
  });
  $("denyBtn").addEventListener("click", async () => {
    await api("/api/tasks/deny", { method: "POST" }).catch(() => {});
    await Promise.all([loadStatus(), loadTasks(), loadMessages()]);
  });
  document.querySelectorAll("[data-quick]").forEach((btn) => {
    btn.addEventListener("click", () => sendCommand(btn.dataset.quick));
  });

  $("commandForm").addEventListener("submit", (e) => {
    e.preventDefault();
    sendCommand($("commandInput").value);
  });

  async function stopAll() {
    stopListening();
    await api("/api/tasks/cancel", { method: "POST" }).catch(() => {});
    await api("/api/tts/stop", { method: "POST" }).catch(() => {});
    await Promise.all([loadStatus(), loadTasks(), loadMessages()]);
  }
  let controlArmedTimer = null;
  let controlArmed = false;
  $("controlToggleBtn").addEventListener("click", async () => {
    const btn = $("controlToggleBtn");
    const isOn = btn.dataset.on === "1";
    if (!isOn && !controlArmed) {
      controlArmed = true;
      btn.textContent = "Click again: Enable Control";
      btn.classList.add("listening");
      if (controlArmedTimer) clearTimeout(controlArmedTimer);
      controlArmedTimer = setTimeout(() => {
        controlArmed = false;
        btn.textContent = "Control: Off";
        btn.classList.remove("listening");
      }, 5000);
      return;
    }
    if (controlArmedTimer) clearTimeout(controlArmedTimer);
    controlArmed = false;
    try {
      showError("");
      await api("/api/settings", { method: "POST", body: { allow_desktop_control: !isOn } });
      await loadStatus();
    } catch (e) {
      showError(e.message);
    }
  });

  $("stopBtn").addEventListener("click", stopAll);
  $("cancelTaskBtn").addEventListener("click", stopAll);

  // ---- Voice (hands-free EnergyVAD loop: auto-sends on silence & stays listening!) ----
  let listening = false;

  function setMicUI(on, preview = "Listening… speak naturally (auto-sends when you pause)") {
    listening = on;
    $("micBadgeBtn").textContent = on ? "Voice: Live" : "Mic: Off";
    $("micBtn").textContent = on ? "Stop Mic" : "Mic";
    $("micBtn").classList.toggle("listening", on);
    $("voiceBar").hidden = !on;
    $("voicePreview").textContent = preview;
  }

  async function stopListening() {
    setMicUI(false);
    await api("/api/voice/handsfree/stop", { method: "POST" }).catch(() => {});
    await api("/api/voice/cancel", { method: "POST" }).catch(() => {});
  }

  async function toggleMic() {
    if (listening) {
      await stopListening();
      stopPolling();
      return;
    }
    try {
      showError("");
      await api("/api/voice/handsfree/start", { method: "POST" });
      setMicUI(true, "Listening… speak naturally (auto-sends on pause, stays live)");
      startPolling();
    } catch (e) {
      setMicUI(false);
      showError(e.message);
    }
  }
  $("micBtn").addEventListener("click", toggleMic);
  $("micBadgeBtn").addEventListener("click", toggleMic);

  // ---- Tasks ----
  async function loadTasks() {
    const { tasks } = await api("/api/tasks");
    const box = $("taskList");
    box.innerHTML = "";
    if (!tasks.length) {
      box.innerHTML = `<p class="hint">No tasks yet.</p>`;
      return;
    }
    tasks.forEach((t) => {
      const card = document.createElement("div");
      card.className = "card";
      const row = document.createElement("div");
      row.className = "card-row";
      const titleEl = document.createElement("strong");
      titleEl.textContent = `#${t.task_id} ${t.description}`;
      const badge = document.createElement("span");
      badge.className = stateBadgeClass(t.state);
      badge.textContent = t.state;
      row.append(titleEl, badge);
      card.appendChild(row);
      if (t.planned_actions.length) {
        const ul = document.createElement("ul");
        ul.className = "steps";
        t.planned_actions.forEach((a) => {
          const li = document.createElement("li");
          li.textContent = `[${a.status}] ${a.description}${a.error ? ` — ${a.error}` : ""}`;
          ul.appendChild(li);
        });
        card.appendChild(ul);
      }
      if (t.result) {
        const p = document.createElement("p");
        p.className = "hint";
        p.textContent = `Result: ${t.result}`;
        card.appendChild(p);
      }
      if (t.error) {
        const p = document.createElement("p");
        p.className = "error-text";
        p.textContent = t.error;
        card.appendChild(p);
      }
      box.appendChild(card);
    });
  }
  $("clearTasksBtn").addEventListener("click", async () => {
    await api("/api/tasks", { method: "DELETE" });
    loadTasks();
  });

  // ---- Memory ----
  async function loadMemory() {
    const { entries } = await api("/api/memory");
    const box = $("memoryList");
    box.innerHTML = "";
    if (!entries.length) {
      box.innerHTML = `<p class="hint">No saved preferences or notes yet.</p>`;
      return;
    }
    entries.forEach((e) => {
      const card = document.createElement("div");
      card.className = "card";
      const row = document.createElement("div");
      row.className = "card-row";
      const info = document.createElement("div");
      const kindBadge = document.createElement("span");
      kindBadge.className = "badge";
      kindBadge.textContent = e.kind;
      const keyEl = document.createElement("strong");
      keyEl.textContent = ` ${e.key}`;
      info.append(kindBadge, keyEl, document.createTextNode(`: ${e.value}`));
      const del = document.createElement("button");
      del.className = "btn danger";
      del.textContent = "Delete";
      del.onclick = async () => {
        await api(`/api/memory/${e.id}`, { method: "DELETE" });
        loadMemory();
        loadStatus();
      };
      row.append(info, del);
      card.appendChild(row);
      box.appendChild(card);
    });
  }
  $("memoryForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/memory", {
        method: "POST",
        body: { kind: $("memKind").value, key: $("memKey").value, value: $("memValue").value },
      });
      $("memKey").value = "";
      $("memValue").value = "";
      loadMemory();
      loadStatus();
    } catch (err) {
      showError(err.message);
    }
  });
  $("clearMemoryBtn").addEventListener("click", async () => {
    await api("/api/memory/clear", { method: "POST" });
    loadMemory();
    loadStatus();
  });

  // ---- Windows ----
  async function loadWindows() {
    try {
      const { windows } = await api("/api/windows");
      const box = $("windowList");
      box.innerHTML = "";
      windows.forEach((w) => {
        const card = document.createElement("div");
        card.className = "card card-row";
        const title = document.createElement("span");
        title.textContent = w.title;
        const btn = document.createElement("button");
        btn.className = "btn ghost";
        btn.textContent = "Switch";
        btn.onclick = async () => {
          try {
            showError("");
            btn.disabled = true;
            await api("/api/windows/switch", { method: "POST", body: { hwnd: w.hwnd, title: w.title } });
            btn.textContent = "Switched";
            setTimeout(() => { btn.textContent = "Switch"; btn.disabled = false; }, 1200);
          } catch (e) {
            showError(e.message);
            btn.textContent = "Switch";
            btn.disabled = false;
          }
        };
        card.append(title, btn);
        box.appendChild(card);
      });
    } catch (e) {
      showError(e.message);
    }
  }
  $("refreshWindowsBtn").addEventListener("click", loadWindows);

  // ---- Devices & Pairing ----
  async function loadPairing() {
    const data = await api("/api/pairing");
    const pendingBox = $("pendingDevicesList");
    pendingBox.innerHTML = "";
    if (!data.pending.length) {
      const p = document.createElement("p");
      p.className = "hint";
      p.textContent = "No pending pairing requests.";
      pendingBox.appendChild(p);
    } else {
      data.pending.forEach((r) => {
        const card = document.createElement("div");
        card.className = "card card-row";
        const label = document.createElement("span");
        label.textContent = `${r.device_name} (${r.platform})`;
        const actions = document.createElement("div");
        actions.className = "row-actions";
        const approve = document.createElement("button");
        approve.className = "btn primary";
        approve.textContent = "Approve";
        approve.onclick = async () => {
          await api(`/api/pairing/requests/${encodeURIComponent(r.request_id)}/approve`, { method: "POST" });
          loadPairing();
        };
        const reject = document.createElement("button");
        reject.className = "btn danger";
        reject.textContent = "Reject";
        reject.onclick = async () => {
          await api(`/api/pairing/requests/${encodeURIComponent(r.request_id)}/reject`, { method: "POST" });
          loadPairing();
        };
        actions.append(approve, reject);
        card.append(label, actions);
        pendingBox.appendChild(card);
      });
    }

    const pairedBox = $("pairedDevicesList");
    pairedBox.innerHTML = "";
    if (!data.devices.length) {
      const p = document.createElement("p");
      p.className = "hint";
      p.textContent = "No paired devices yet.";
      pairedBox.appendChild(p);
    } else {
      data.devices.forEach((d) => {
        const card = document.createElement("div");
        card.className = "card card-row";
        const label = document.createElement("span");
        label.textContent = `${d.device_name} (${d.platform}) · ${d.device_id}`;
        const revoke = document.createElement("button");
        revoke.className = "btn danger";
        revoke.textContent = "Revoke";
        revoke.onclick = async () => {
          await api(`/api/pairing/devices/${encodeURIComponent(d.device_id)}`, { method: "DELETE" });
          loadPairing();
        };
        card.append(label, revoke);
        pairedBox.appendChild(card);
      });
    }
  }
  $("genPairCodeBtn").addEventListener("click", async () => {
    const res = await api("/api/pairing/code", { method: "POST" });
    $("pairCodeText").textContent = res.code;
    $("pairCodeExpiry").textContent = `Expires ${new Date(res.expires_at * 1000).toLocaleTimeString()}`;
    $("pairCodeBox").hidden = false;
  });

  // ---- Settings ----
  async function loadVoices(force = false) {
    const sel = $("ttsVoice");
    if (!force && sel.options.length > 1) return;
    try {
      const { voices } = await api("/api/tts/voices");
      sel.innerHTML = `<option value="">System default</option>`;
      voices.forEach((v) => {
        const o = document.createElement("option");
        o.value = v;
        o.textContent = v;
        sel.appendChild(o);
      });
    } catch {}
  }

  async function loadMicDevices() {
    const sel = $("micDeviceSelect");
    try {
      const { devices } = await api("/api/voice/devices");
      sel.innerHTML = `<option value="default">System default</option>`;
      devices.forEach((d) => {
        const o = document.createElement("option");
        o.value = String(d.index);
        const tag = d.bluetooth_hfp ? " [BT HFP — lower quality]" : (d.is_default ? " [default]" : "");
        o.textContent = `${d.name}${tag}`;
        sel.appendChild(o);
      });
    } catch {}
  }
  $("saveMicBtn").addEventListener("click", async () => {
    try {
      await api("/api/settings", {
        method: "POST",
        body: {
          mic_device: $("micDeviceSelect").value,
          stt_language: $("sttLangSelect").value,
        },
      });
      showError("");
      loadStatus();
    } catch (err) {
      showError(err.message);
    }
  });

  $("ttsSpeed").addEventListener("input", () => {
    $("ttsSpeedVal").textContent = `${Number($("ttsSpeed").value).toFixed(1)}×`;
  });
  $("saveProviderBtn").addEventListener("click", async () => {
    try {
      await api("/api/settings", {
        method: "POST",
        body: {
          provider: $("providerSelect").value,
          mode: $("modeSelect").value,
          target_app: $("targetAppInput").value.trim(),
        },
      });
      showError("");
      loadStatus();
    } catch (err) {
      showError(err.message);
    }
  });
  $("saveTtsBtn").addEventListener("click", async () => {
    const body = {
      tts_enabled: $("ttsEnabled").checked,
      tts_voice: $("ttsVoice").value,
      tts_speed: Number($("ttsSpeed").value),
    };
    const specEl = $("ttsSpec");
    if (specEl) body.tts_spec = specEl.value;
    await api("/api/settings", { method: "POST", body });
    await loadVoices(true);
    loadStatus();
  });
  $("testTtsBtn").addEventListener("click", () => api("/api/tts/speak", { method: "POST", body: { text: "ATLAS voice check complete." } }));
  $("stopTtsBtn").addEventListener("click", () => api("/api/tts/stop", { method: "POST" }));
  $("keyForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/keys", {
        method: "POST",
        body: { name: $("keyNameSelect").value, value: $("keyValueInput").value },
      });
      $("keyValueInput").value = "";
      loadStatus();
    } catch (err) {
      showError(err.message);
    }
  });
  $("clearChatBtn").addEventListener("click", async () => {
    await api("/api/messages", { method: "DELETE" });
    $("chatList").innerHTML = `<div class="empty-hint"><p>Conversation cleared.</p></div>`;
  });

  async function refreshCdpStatus() {
    const hint = $("cdpHint");
    if (!hint) return;
    try {
      const res = await api("/api/browser/cdp");
      hint.textContent = res.available
        ? `Connected on 127.0.0.1:${res.port} (${(res.tabs || []).length} tab(s) ready for DOM control).`
        : `Not connected on 127.0.0.1:${res.port} — click Launch CDP Chrome for exact DOM reading & tab control.`;
    } catch {
      hint.textContent = "CDP status unavailable.";
    }
  }
  if ($("checkCdpBtn")) $("checkCdpBtn").addEventListener("click", refreshCdpStatus);
  if ($("launchCdpBtn")) {
    $("launchCdpBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/browser/cdp/launch", { method: "POST" });
        if (res.ok) {
          $("cdpHint").textContent = `Launched CDP Chrome on 127.0.0.1:${res.port}. Refreshing…`;
          setTimeout(refreshCdpStatus, 2200);
        } else {
          showError(res.error || "Could not launch CDP Chrome.");
        }
      } catch (err) {
        showError(err.message);
      }
    });
  }

  if ($("liveVoiceBtn")) {
    let liveActive = false;
    $("liveVoiceBtn").addEventListener("click", async () => {
      try {
        if (!liveActive) {
          const vision = $("liveVisionCheck") ? $("liveVisionCheck").checked : true;
          const res = await api("/api/voice/live/start", { method: "POST", body: { vision } });
          if (res.live) {
            liveActive = true;
            $("liveVoiceBtn").textContent = "Stop Live Voice";
            $("liveHint").textContent = `Live ${res.vision ? "Voice + Vision" : "Voice"} ACTIVE (${res.model}) — direct fast tools & instant barge-in.`;
          }
        } else {
          await api("/api/voice/live/stop", { method: "POST" });
          liveActive = false;
          $("liveVoiceBtn").textContent = "Start Live Voice + Vision (Gemini 4)";
          $("liveHint").textContent = "Live Voice stopped.";
        }
        loadStatus();
      } catch (err) {
        showError(err.message);
      }
    });
  }

  // Boot
  Promise.all([loadStatus(), loadMessages(), loadTasks(), refreshCdpStatus()]);
})();
