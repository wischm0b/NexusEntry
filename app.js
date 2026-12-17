(() => {
  const byId = (id) => document.getElementById(id);
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const nexusPrefix = document.querySelector('meta[name="nexus-prefix"]')?.content || "";
  const nexusPath = (path) => typeof path === "string" && path.startsWith("/") && !path.startsWith("//") && !path.startsWith(nexusPrefix + "/") ? nexusPrefix + path : path;
  const fetch = (path, options) => window.fetch(nexusPath(path), options);

  function setupCsrfForms() {
    if (!csrfToken) return;
    document.querySelectorAll('form[method="post"]').forEach((form) => {
      if (form.querySelector('input[name="_csrf"]')) return;
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = "_csrf";
      input.value = csrfToken;
      form.appendChild(input);
    });
  }


  function applyTheme(theme) {
    const next = theme === "light" ? "light" : "dark";
    document.body.dataset.theme = next;
    localStorage.setItem("doorbell_theme", next);
    const toggle = byId("theme-toggle");
    if (toggle) {
      const label = next === "light" ? "Dunkelmodus aktivieren" : "Hellmodus aktivieren";
      toggle.setAttribute("aria-label", label);
      toggle.setAttribute("title", label);
    }
  }

  function showStatus(message, level = "info", time = "") {
    const panel = byId("status");
    if (!panel) return;
    panel.className = "status " + level;
    panel.querySelector("[data-status-message]").textContent = message;
    const timestamp = panel.querySelector("[data-status-time]");
    if (timestamp) timestamp.textContent = time;
  }

  function startEvents() {
    if (!window.EventSource) return;
    const source = new EventSource(nexusPath("/events"));
    source.addEventListener("status", (event) => {
      const data = JSON.parse(event.data);
      showStatus(data.message, data.level, data.time);
      document.dispatchEvent(new Event("nexusentry-status-changed"));
    });
    source.addEventListener("fingerlist", (event) => {
      const data = JSON.parse(event.data);
      const list = byId("selectedFingerprint");
      if (list) list.innerHTML = data.html;
    });
    source.addEventListener("enrollment", (event) => {
      const data = JSON.parse(event.data);
      showStatus(data.message, data.success ? "ok" : "bad");
    });
    source.addEventListener("call", (event) => {
      const data = JSON.parse(event.data);
      const state = byId("call-state");
      if (state) {
        state.textContent = data.state === "ringing"
          ? "Eingehender Ruf"
          : data.state === "answered"
            ? "Ruf angenommen"
            : "Kein aktiver Ruf";
      }
      document.dispatchEvent(new CustomEvent("nexusentry-call", { detail: data }));
    });
  }

  function setupFingerprintActions() {
    const rename = byId("btnRename");
    if (rename) {
      rename.addEventListener("click", (event) => {
        const list = byId("selectedFingerprint");
        if (!list || list.selectedIndex < 0) {
          event.preventDefault();
          showStatus("Bitte zuerst einen Fingerabdruck auswählen.", "warn");
          return;
        }
        const oldName = list.options[list.selectedIndex].text.replace(/^\d+\s+[–-]\s+/, "");
        const nextName = window.prompt("Neuer Name", oldName);
        if (nextName === null || !nextName.trim()) {
          event.preventDefault();
          return;
        }
        byId("renameNewName").value = nextName.trim();
      });
    }

    const deleteButton = byId("btnDelete");
    if (deleteButton) {
      deleteButton.addEventListener("click", (event) => {
        if (!window.confirm("Ausgewählten Fingerabdruck wirklich löschen?")) {
          event.preventDefault();
        }
      });
    }
  }

  function setupVideo() {
    const start = byId("start-video");
    const stop = byId("stop-video");
    const player = byId("video-stream");
    const placeholder = byId("video-placeholder");
    if (!start || !player) return;

    start.addEventListener("click", () => {
      player.src = player.dataset.src;
      player.hidden = false;
      if (placeholder) placeholder.hidden = true;
      start.hidden = true;
      if (stop) stop.hidden = false;
    });

    if (stop) {
      stop.addEventListener("click", () => {
        player.removeAttribute("src");
        player.hidden = true;
        if (placeholder) placeholder.hidden = false;
        start.hidden = false;
        stop.hidden = true;
      });
    }
  }

  function setupStatusDetails() {
    const panel = byId("status");
    if (!panel) return;

    panel.classList.add("is-clickable");
    panel.setAttribute("role", "button");
    panel.setAttribute("tabindex", "0");
    panel.setAttribute("aria-label", "Live-Status und Systemlog öffnen");

    const dialog = document.createElement("dialog");
    dialog.className = "status-dialog";
    dialog.innerHTML = `
      <div class="dialog-heading">
        <div>
          <span class="eyebrow">NexusEntry Diagnose</span>
          <h2>Live-Status</h2>
          <p>Aktuelle Dienste, Hardwarezustände und die letzten Systemmeldungen.</p>
        </div>
        <button type="button" data-dialog-close aria-label="Dialog schließen">Schließen</button>
      </div>
      <div class="diagnostic-grid" data-diagnostic-grid></div>
      <div class="log-heading">
        <div><h3>Systemlog</h3><small>Neueste Meldungen zuerst</small></div>
        <button type="button" data-diagnostic-refresh>Aktualisieren</button>
      </div>
      <div class="diagnostic-log" data-diagnostic-log></div>
    `;
    document.body.appendChild(dialog);

    const grid = dialog.querySelector("[data-diagnostic-grid]");
    const log = dialog.querySelector("[data-diagnostic-log]");
    const refreshButton = dialog.querySelector("[data-diagnostic-refresh]");

    const yesNo = (value, yes = "Online", no = "Offline") => (
      value ? yes : no
    );
    const uptime = (seconds) => {
      const total = Math.max(0, Number(seconds) || 0);
      const hours = Math.floor(total / 3600);
      const minutes = Math.floor((total % 3600) / 60);
      return hours ? `${hours} h ${minutes} min` : `${minutes} min`;
    };
    const addDiagnostic = (label, value, tone = "") => {
      const row = document.createElement("div");
      row.className = "diagnostic-item";
      const name = document.createElement("span");
      name.textContent = label;
      const result = document.createElement("strong");
      result.textContent = String(value);
      if (tone) result.classList.add("is-" + tone);
      row.append(name, result);
      grid.appendChild(row);
    };

    const render = (data) => {
      grid.replaceChildren();
      addDiagnostic("Produkt", `${data.product} ${data.version}`);
      addDiagnostic("Laufzeit", uptime(data.uptimeSeconds));
      addDiagnostic("Anwendung", yesNo(data.services.application), data.services.application ? "ok" : "bad");
      addDiagnostic("WebRTC-Medienserver", yesNo(data.services.mediaServer), data.services.mediaServer ? "ok" : "bad");
      addDiagnostic("MQTT", yesNo(data.services.mqtt, "Verbunden", "Getrennt"), data.services.mqtt ? "ok" : "warn");
      addDiagnostic("R503", yesNo(data.fingerprint.connected, "Verbunden", "Nicht erreichbar"), data.fingerprint.connected ? "ok" : "bad");
      addDiagnostic("Kamera", yesNo(data.camera.active, "Aktiv", "Bereitschaft"), data.camera.active ? "ok" : "");      const visitors = data.visitors || {};
      addDiagnostic(
        "Besuchererkennung",
        visitors.enabled
          ? `${visitors.persons || 0} Personen, ${visitors.events || 0} Aufnahmen`
          : "Deaktiviert",
        visitors.enabled && visitors.modelsPresent ? "ok" : (visitors.enabled ? "warn" : ""),
      );
      addDiagnostic(
        "Klingeltaster",
        `GPIO ${data.bell.gpio}, Pegel ${data.bell.level ?? "?"}, ${data.bell.armed ? "scharf" : "nicht scharf"}`,
        data.bell.armed ? "ok" : "warn",
      );
      addDiagnostic(
        "Verstärker",
        `GPIO ${data.audio.amplifierGpio ?? "–"}, ${data.audio.amplifierActive ? "aktiv" : "gemutet"}, ${data.audio.volumePercent} %`,
        data.audio.amplifierActive ? "ok" : "",
      );
      addDiagnostic(
        "Aktiver Ruf",
        data.call ? (data.call.state || "aktiv") : "Keiner",
        data.call ? "warn" : "",
      );
      addDiagnostic("Hostname", data.hostname);

      log.replaceChildren();
      (data.log || []).forEach((entry) => {
        const item = document.createElement("div");
        item.className = "diagnostic-log-item is-" + (entry.level || "info");
        const timestamp = document.createElement("time");
        timestamp.textContent = entry.time || "";
        const message = document.createElement("span");
        message.textContent = entry.message || "";
        item.append(timestamp, message);
        log.appendChild(item);
      });
      if (!log.children.length) {
        const empty = document.createElement("p");
        empty.className = "help";
        empty.textContent = "Noch keine Systemmeldungen vorhanden.";
        log.appendChild(empty);
      }
    };

    const refresh = async () => {
      refreshButton.disabled = true;
      try {
        const response = await fetch("/api/diagnostics", { cache: "no-store" });
        if (!response.ok) throw new Error("Diagnosedaten konnten nicht geladen werden.");
        render(await response.json());
      } catch (error) {
        grid.replaceChildren();
        addDiagnostic("Fehler", error.message || "Diagnose fehlgeschlagen", "bad");
      } finally {
        refreshButton.disabled = false;
      }
    };

    const open = () => {
      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "");
      refresh();
    };
    panel.addEventListener("click", open);
    panel.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });
    dialog.querySelector("[data-dialog-close]").addEventListener("click", () => dialog.close());
    refreshButton.addEventListener("click", refresh);
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
    document.addEventListener("nexusentry-status-changed", () => {
      if (dialog.open) refresh();
    });
  }

  function setupMicrophoneTest() {
    const card = document.querySelector("[data-microphone-test]");
    if (!card) return;
    const startButton = card.querySelector("[data-microphone-start]");
    const stopButton = card.querySelector("[data-microphone-stop]");
    const devicePlayButton = card.querySelector("[data-microphone-device-play]");
    const meter = card.querySelector("[data-microphone-meter]");
    const levelText = card.querySelector("[data-microphone-level-text]");
    const player = card.querySelector("[data-microphone-playback]");
    const result = card.querySelector("[data-test-result]");
    let sessionId = "";
    let pollTimer = 0;
    let stopping = false;

    const setLevel = (value) => {
      const level = Math.max(0, Math.min(100, Number(value) || 0));
      meter.value = level;
      levelText.textContent = level.toLocaleString("de-DE", {
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
      }) + " %";
    };

    const setResult = (message, state = "running") => {
      result.className = "hardware-test-result is-" + state;
      result.textContent = message;
    };

    const post = async (path, values = {}) => {
      const response = await fetch(path, {
        method: "POST",
        headers: {
          "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
          "X-CSRF-Token": csrfToken,
        },
        body: new URLSearchParams(values),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || "Mikrofontest fehlgeschlagen.");
      return data;
    };

    const showFinished = (data) => {
      clearInterval(pollTimer);
      pollTimer = 0;
      setLevel(0);
      startButton.disabled = false;
      stopButton.disabled = true;
      if (data.audioUrl) {
        player.src = data.audioUrl;
        player.hidden = false;
        player.load();
        devicePlayButton.hidden = false;
      }
      const duration = Number(data.durationSeconds || 0).toLocaleString("de-DE", {
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
      });
      const peak = Number(data.peakPercent || 0).toLocaleString("de-DE", {
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
      });
      const gain = Number(data.playbackGain || 1).toLocaleString("de-DE", {
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
      });
      setResult(
        `Aufnahme bereit: ${duration} s, Eingangskanal ${data.captureChannel || "?"}, AC-Spitzenpegel ${peak} %, Verstärkung ${data.gainPercent ?? "?"} %, ${data.highPassEnabled ? `Hochpass ${data.highPassCutoffHz} Hz` : "Hochpass aus"}. Sie bleibt bis zum Neuladen der Seite erhalten.`,
        data.hasAudio ? "ok" : "warn",
      );
    };

    const stopRecording = async () => {
      if (!sessionId || stopping) return;
      stopping = true;
      stopButton.disabled = true;
      try {
        const data = await post("/api/microphone-test/stop", { sessionId });
        showFinished(data);
      } catch (error) {
        clearInterval(pollTimer);
        pollTimer = 0;
        startButton.disabled = false;
        setResult(error.message || "Aufnahme konnte nicht beendet werden.", "bad");
      } finally {
        stopping = false;
      }
    };

    const poll = async () => {
      if (!sessionId || stopping) return;
      try {
        const response = await fetch(
          "/api/microphone-test/status?id=" + encodeURIComponent(sessionId),
          { cache: "no-store" },
        );
        const data = await response.json();
        if (!response.ok) throw new Error(data.message || "Pegel nicht abrufbar.");
        setLevel(data.levelPercent);
        const seconds = Number(data.durationSeconds || 0).toLocaleString("de-DE", {
          minimumFractionDigits: 1,
          maximumFractionDigits: 1,
        });
        setResult(`Aufnahme auf Eingangskanal ${data.captureChannel || "?"} läuft seit ${seconds} s …`, "running");
        if (!data.recording) await stopRecording();
      } catch (error) {
        clearInterval(pollTimer);
        pollTimer = 0;
        startButton.disabled = false;
        stopButton.disabled = true;
        setResult(error.message || "Live-Pegel nicht abrufbar.", "bad");
      }
    };

    startButton.addEventListener("click", async () => {
      startButton.disabled = true;
      stopButton.disabled = true;
      devicePlayButton.hidden = true;
      devicePlayButton.disabled = false;
      player.pause();
      player.hidden = true;
      player.removeAttribute("src");
      player.load();
      setLevel(0);
      setResult("Mikrofon wird gestartet …", "running");
      try {
        const data = await post("/api/microphone-test/start");
        sessionId = data.sessionId;
        stopButton.disabled = false;
        await poll();
        pollTimer = window.setInterval(poll, 250);
      } catch (error) {
        startButton.disabled = false;
        setResult(error.message || "Mikrofon konnte nicht gestartet werden.", "bad");
      }
    });
    stopButton.addEventListener("click", stopRecording);

    devicePlayButton.addEventListener("click", async () => {
      if (!sessionId) return;
      devicePlayButton.disabled = true;
      player.pause();
      setResult("Aufnahme wird über den Klingellautsprecher abgespielt …", "running");
      try {
        const data = await post("/api/microphone-test/play", { sessionId });
        setResult(
          `Wiedergabe über Lautsprecherkanal ${data.playbackChannel || "?"} beendet.`,
          "ok",
        );
      } catch (error) {
        setResult(error.message || "Wiedergabe fehlgeschlagen.", "bad");
      } finally {
        devicePlayButton.disabled = false;
      }
    });

    window.addEventListener("pagehide", () => {
      clearInterval(pollTimer);
      if (!sessionId) return;
      const form = new URLSearchParams({ sessionId, _csrf: csrfToken });
      const body = new Blob([form.toString()], {
        type: "application/x-www-form-urlencoded;charset=UTF-8",
      });
      navigator.sendBeacon(nexusPath("/api/microphone-test/cleanup"), body);
      player.pause();
      player.removeAttribute("src");
    });
  }
  function setupHardwareTests() {
    const buttons = [...document.querySelectorAll("[data-hardware-test]")];
    if (!buttons.length) return;
    const statusNodes = [...document.querySelectorAll("[data-hardware-status]")];
    const refreshButton = document.querySelector("[data-hardware-status-refresh]");
    let availability = {};
    let testRunning = false;
    const waitingMessages = {
      camera: "Kamerabild wird aufgenommen …",
      microphone: "Bitte jetzt sprechen – danach wird die Aufnahme abgespielt …",
      speaker: "Testton wird abgespielt …",
      ir: "IR-Enable wird für drei Sekunden eingeschaltet …",
      button: "Bitte Klingeltaster innerhalb von 10 Sekunden drücken …",
      fingerprint: "Bitte Finger innerhalb von 10 Sekunden auflegen …",
      "fingerprint-reset": "R503 wird neu gestartet und die Verbindung geprüft …",
      relay: "Relais wird für eine Sekunde geschaltet …",
      input1: "Eingang 1 innerhalb von 10 Sekunden kurz mit GND verbinden …",
      input2: "Eingang 2 innerhalb von 10 Sekunden kurz mit GND verbinden …",
    };

    const updateButtonStates = () => {
      buttons.forEach((button) => {
        const state = availability[button.dataset.hardwareTest];
        button.disabled = testRunning || state?.testable === false;
        if (state?.message) button.title = state.message;
        else button.removeAttribute("title");
      });
    };

    const renderDeviceStatus = (node, state) => {
      const level = state?.level || "warn";
      node.className = "hardware-device-status is-" + level;
      const message = state?.message || "Für dieses Gerät liegen keine Statusdaten vor.";
      const text = node.querySelector("strong");
      if (text) text.textContent = message;
    };

    const refreshAvailability = async () => {
      if (refreshButton) refreshButton.disabled = true;
      statusNodes.forEach((node) => {
        node.className = "hardware-device-status is-loading";
        const text = node.querySelector("strong");
        if (text) text.textContent = "Gerätestatus wird geprüft …";
      });
      try {
        const response = await fetch("/api/diagnostics", { cache: "no-store" });
        if (!response.ok) throw new Error("Diagnose-API antwortet nicht.");
        const data = await response.json();
        availability = data.hardware || {};
        statusNodes.forEach((node) => {
          renderDeviceStatus(node, availability[node.dataset.hardwareStatus]);
        });
      } catch (error) {
        availability = {};
        statusNodes.forEach((node) => {
          renderDeviceStatus(node, {
            level: "bad",
            message: "Gerätestatus nicht abrufbar: " + (error.message || "unbekannter Fehler"),
          });
        });
      } finally {
        if (refreshButton) refreshButton.disabled = false;
        updateButtonStates();
      }
    };

    refreshButton?.addEventListener("click", refreshAvailability);
    refreshAvailability();

    buttons.forEach((button) => {
      button.addEventListener("click", async () => {
        const device = button.dataset.hardwareTest;
        if (
          button.hasAttribute("data-confirm-relay")
          && !window.confirm("Relais wirklich testen? Der Türöffner wird für eine Sekunde aktiviert.")
        ) {
          return;
        }
        const card = button.closest(".hardware-test-card");
        const result = card?.querySelector("[data-test-result]");
        const cameraPreview = card?.querySelector("[data-camera-test-preview]");
        if (device === "camera" && cameraPreview) {
          cameraPreview.hidden = true;
          cameraPreview.removeAttribute("src");
        }
        testRunning = true;
        updateButtonStates();
        if (result) {
          result.className = "hardware-test-result is-running";
          result.textContent = waitingMessages[device] || "Hardwaretest läuft …";
        }
        try {
          const body = new URLSearchParams({ device });
          const response = await fetch("/api/hardware-test", {
            method: "POST",
            headers: {
              "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
              "X-CSRF-Token": csrfToken,
            },
            body,
          });
          const data = await response.json();
          if (!response.ok) throw new Error(data.message || "Hardwaretest fehlgeschlagen.");
          if (cameraPreview && data.imageData) {
            cameraPreview.src = data.imageData;
            cameraPreview.hidden = false;
          }
          if (result) {
            result.className = "hardware-test-result is-" + (data.level || (data.ok ? "ok" : "bad"));
            result.textContent = data.message;
          }
        } catch (error) {
          if (result) {
            result.className = "hardware-test-result is-bad";
            result.textContent = error.message || "Hardwaretest fehlgeschlagen.";
          }
        } finally {
          testRunning = false;
          await refreshAvailability();
        }
      });
    });
  }
  function setupDiagnosticConsole() {
    const form = document.querySelector("[data-console-form]");
    const output = document.querySelector("[data-console-output]");
    if (!form || !output) return;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const input = form.querySelector('[name="command"]');
      const command = input?.value.trim() || "help";
      const button = form.querySelector('button[type="submit"]');
      if (button) button.disabled = true;
      output.textContent += "\n\nnexusentry $ " + command + "\nWird ausgeführt …";
      try {
        const response = await fetch("/api/console", {
          method: "POST",
          headers: {
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "X-CSRF-Token": csrfToken,
          },
          body: new URLSearchParams({ command }),
        });
        const data = await response.json();
        if (response.status === 401) {
          window.location.assign(nexusPath("/login.html?next=/console.html"));
          return;
        }
        if (!response.ok) throw new Error(data.message || "Diagnosebefehl fehlgeschlagen.");
        output.textContent = "nexusentry $ " + command + "\n" + data.output
          + "\n\n[Exit " + data.exitCode + "]";
        output.scrollTop = output.scrollHeight;
      } catch (error) {
        output.textContent += "\nFehler: " + (error.message || "unbekannter Fehler");
      } finally {
        if (button) button.disabled = false;
        input?.focus();
      }
    });
  }

  // Answer, talk and hang up in the browser. Only offered for calls without
  // NexusHome recipients; those calls belong to the app and reject web commands.
  function setupCallControls() {
    const box = byId("call-actions");
    const player = byId("video-stream");
    if (!box || !player) return;
    const answer = byId("call-answer");
    const talk = byId("call-talk");
    const hangup = byId("call-hangup");
    const talkFrame = byId("talk-stream");
    const start = byId("start-video");
    const stop = byId("stop-video");
    const placeholder = byId("video-placeholder");
    let call = null;

    const stopTalk = () => {
      if (talkFrame) talkFrame.removeAttribute("src");
      talk.textContent = "Sprechen";
      talk.classList.remove("primary");
    };
    const showPlayer = (src) => {
      if (player.getAttribute("src") !== src) player.src = src;
      player.hidden = false;
      if (placeholder) placeholder.hidden = true;
      if (start) start.hidden = true;
      if (stop) stop.hidden = false;
    };
    const send = async (action) => {
      const body = new URLSearchParams({ action, callId: call?.callId || "" });
      if (csrfToken) body.set("_csrf", csrfToken);
      await fetch("/call", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded", "X-CSRF-Token": csrfToken },
        body: body.toString(),
      });
    };
    const render = (data) => {
      const active = data && (data.state === "ringing" || data.state === "answered");
      const webCall = active && !(data.targetUsers || []).length;
      call = webCall ? data : null;
      box.hidden = !webCall;
      if (!webCall) {
        stopTalk();
        if (player.getAttribute("src") === player.dataset.callSrc) stop?.click();
        return;
      }
      const answered = data.state === "answered";
      answer.hidden = answered;
      talk.hidden = !answered;
      hangup.textContent = answered ? "Auflegen" : "Ablehnen";
      showPlayer(answered ? player.dataset.callSrc : player.dataset.src);
    };

    answer.addEventListener("click", async () => {
      answer.disabled = true;
      try {
        await send("answer");
        // Start sound in the click's user gesture so autoplay is allowed.
        showPlayer(player.dataset.callSrc);
      } finally {
        answer.disabled = false;
      }
    });
    talk.addEventListener("click", () => {
      if (!talkFrame) return;
      if (talkFrame.getAttribute("src")) {
        stopTalk();
      } else {
        talkFrame.src = talkFrame.dataset.src;
        talk.textContent = "Sprechen beenden";
        talk.classList.add("primary");
      }
    });
    hangup.addEventListener("click", () => send(call?.state === "answered" ? "end" : "reject"));
    document.addEventListener("nexusentry-call", (event) => render(event.detail));
    fetch("/api/status", { cache: "no-store" })
      .then((response) => (response.ok ? response.json() : null))
      .then((data) => { if (data && data.call) render(data.call); })
      .catch(() => {});
  }

  function setupTestCall() {
    const button = document.querySelector("[data-test-call]");
    if (!button) return;
    const result = document.querySelector("[data-test-call-result]");
    button.addEventListener("click", async () => {
      button.disabled = true;
      result.hidden = false;
      result.textContent = "Testanruf wird gestartet …";
      try {
        const response = await fetch("/api/test-call", {
          method: "POST",
          headers: { "X-CSRF-Token": csrfToken },
        });
        const data = await response.json();
        result.textContent = data.message;
      } catch {
        result.textContent = "Der Raspberry Pi hat den Start des Testanrufs nicht bestätigt.";
      } finally {
        button.disabled = false;
      }
    });
  }


  function setupSettings() {
    const form = document.querySelector(".config-layout");
    if (!form) return;

    const updateConditionalSettings = () => {
      form.querySelectorAll("[data-visible-when-checked]").forEach((item) => {
        const control = byId(item.dataset.visibleWhenChecked);
        item.hidden = !control?.checked;
      });
      form.querySelectorAll("[data-visible-when-unchecked]").forEach((item) => {
        const control = byId(item.dataset.visibleWhenUnchecked);
        item.hidden = Boolean(control?.checked);
      });
    };
    ["camera_auto_night", "ir_led_auto", "microphone_high_pass_enabled"].forEach((id) => {
      byId(id)?.addEventListener("change", updateConditionalSettings);
    });
    updateConditionalSettings();
    form.querySelectorAll("select[data-selected]").forEach((select) => {
      select.value = select.dataset.selected || select.options[0]?.value || "";
    });

    const updateProfile = (profile) => {
      const preview = profile.querySelector("[data-led-preview]");
      const color = profile.querySelector('select[name$="_color"]');
      const pattern = profile.querySelector('select[name$="_pattern"]');
      if (preview && color && pattern) {
        preview.dataset.color = color.value;
        preview.dataset.pattern = pattern.value;
      }
    };
    form.querySelectorAll("[data-led-profile]").forEach((profile) => {
      updateProfile(profile);
      profile.addEventListener("change", () => updateProfile(profile));
    });

    form.querySelectorAll("[data-range-output]").forEach((range) => {
      const output = range.parentElement.querySelector("output");
      const update = () => {
        if (output) output.value = range.value + (range.dataset.rangeSuffix || "");
      };
      range.addEventListener("input", update);
      update();
    });

    const saveBar = form.querySelector(".save-bar");
    const saveState = form.querySelector("[data-save-state]");
    const markDirty = () => {
      if (saveBar) saveBar.classList.add("is-dirty");
      if (saveState) saveState.textContent = "Ungespeicherte Änderungen";
    };
    form.addEventListener("input", markDirty);
    form.addEventListener("change", markDirty);

    const links = [...form.querySelectorAll(".config-sidebar a[href^='#']")];
    const sections = [...form.querySelectorAll(".config-section[id]")];
    const expertToggle = document.querySelector("[data-expert-mode-toggle]");
    const expertState = document.querySelector("[data-expert-mode-state]");
    const expertItems = [...document.querySelectorAll("[data-expert-only]")];
    let expertMode = localStorage.getItem("nexusentry_expert_mode") === "true";
    const sectionAvailable = (section) => expertMode || !section.hasAttribute("data-expert-only");
    const activateSection = (id, updateUrl = true) => {
      const requestedSection = sections.find((section) => section.id === id && sectionAvailable(section));
      const selected = requestedSection?.id || sections.find(sectionAvailable)?.id;
      if (!selected) return;
      sections.forEach((section) => { section.hidden = section.id !== selected || !sectionAvailable(section); });
      links.forEach((link) => {
        const active = !link.hidden && link.hash === "#" + selected;
        link.classList.toggle("active", active);
        if (active) link.setAttribute("aria-current", "page");
        else link.removeAttribute("aria-current");
      });
      localStorage.setItem("nexusentry_config_section", selected);
      if (updateUrl) history.replaceState(null, "", "#" + selected);
    };
    const applyExpertMode = (enabled, navigate = true) => {
      expertMode = Boolean(enabled);
      document.body.dataset.expertMode = expertMode ? "true" : "false";
      expertItems.forEach((item) => {
        if (!item.classList.contains("config-section")) item.hidden = !expertMode;
      });
      if (expertToggle) expertToggle.setAttribute("aria-pressed", expertMode ? "true" : "false");
      if (expertState) {
        expertState.textContent = expertMode
          ? "Ein · technische Optionen sichtbar"
          : "Aus · Standardansicht";
      }
      localStorage.setItem("nexusentry_expert_mode", expertMode ? "true" : "false");
      if (navigate) {
        const current = sections.find((section) => !section.hidden)?.id;
        activateSection(current || sections[0]?.id);
      }
    };
    expertToggle?.addEventListener("click", () => applyExpertMode(!expertMode));
    applyExpertMode(expertMode, false);
    links.forEach((link) => {
      link.addEventListener("click", (event) => {
        event.preventDefault();
        activateSection(link.hash.slice(1));
      });
    });
    const requested = window.location.hash.slice(1);
    const remembered = localStorage.getItem("nexusentry_config_section");
    activateSection(requested || remembered || sections[0]?.id, Boolean(requested));
  }

  document.addEventListener("DOMContentLoaded", () => {
    setupCsrfForms();
    applyTheme(localStorage.getItem("doorbell_theme") || "dark");
    const toggle = byId("theme-toggle");
    if (toggle) {
      toggle.addEventListener("click", () => {
        applyTheme(document.body.dataset.theme === "light" ? "dark" : "light");
      });
    }
    setupFingerprintActions();
    const restart = document.querySelector("[data-confirm-restart]");
    if (restart) {
      restart.addEventListener("click", (event) => {
        if (!window.confirm("NexusEntry-Dienste jetzt neu starten?")) {
          event.preventDefault();
        }
      });
    }
    const reboot = document.querySelector("[data-confirm-reboot]");
    if (reboot) {
      reboot.addEventListener("click", (event) => {
        if (!window.confirm("Raspberry Pi jetzt wirklich neu starten?")) {
          event.preventDefault();
        }
      });
    }
    document.querySelectorAll("[data-confirm-delete]").forEach((button) => {
      button.addEventListener("click", (event) => {
        const message = button.dataset.confirmDelete || "Wirklich löschen?";
        if (!window.confirm(message)) event.preventDefault();
      });
    });
    setupVideo();
    setupSettings();
    setupTestCall();
    setupCallControls();
    setupDiagnosticConsole();
    setupMicrophoneTest();
    setupHardwareTests();
    setupStatusDetails();
    startEvents();

    const query = new URLSearchParams(window.location.search);
    if (query.get("enrollment") === "started") {
      showStatus("Enrollment gestartet: Bitte den Anweisungen folgen.", "ok");
    } else if (query.get("enrollment") === "busy") {
      showStatus("Scanner ist gerade beschäftigt.", "warn");
    } else if (query.get("restart") === "1") {
      showStatus("NexusEntry wird neu gestartet. Die Seite ist gleich wieder erreichbar.", "warn");
    } else if (query.get("saved") === "1") {
      showStatus("Einstellungen gespeichert. LED-Profile sind aktiv; Medien und MQTT gelten nach Dienstneustart.", "ok");
    }
  });
})();
