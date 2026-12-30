(() => {
  const S = {
    boot: null,
    step: "1",
    maxVisitedStep: 1,
    inSettings: false,
    settingsTab: "vertex",
    step2Mode: "preview",
    files: [],
    dossier: null,
    photo: null,
    usePhoto: true,
    mergeCandidates: [],
    selectedMergePath: "",
    templateInfo: { exists: false, placeholders: [], includes_contact: false },
    filing: null,
    pdfItems: [],
    learningSuggestions: [],
    draftBranches: [],
    selectedModel: "gemini-4-hydrogen",
    modelProbeMap: {},
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  function showLoading(msg) {
    $("#loading-text").textContent = msg || "Bitte warten…";
    $("#loading-overlay").classList.remove("hidden");
  }

  function hideLoading() {
    $("#loading-overlay").classList.add("hidden");
  }

  function showAlert(msg, type = "error") {
    const el = $("#global-alert");
    if (!msg) {
      el.classList.add("hidden");
      return;
    }
    el.textContent = msg;
    el.className = "global-alert " + type;
  }

  function setFooterStatus(txt) {
    $("#footer-status").textContent = txt;
  }

  function confirmSensitiveOverride(fileName, reason) {
    return new Promise((resolve) => {
      const modal = $("#confirm-modal");
      $("#confirm-modal-text").textContent =
        `«${fileName}» wurde lokal geschützt (${reason}). Möchtest du es wirklich ausnahmsweise mitsenden?`;
      modal.classList.remove("hidden");
      const cleanup = (val) => {
        modal.classList.add("hidden");
        $("#confirm-ok").onclick = null;
        $("#confirm-cancel").onclick = null;
        resolve(val);
      };
      $("#confirm-ok").onclick = () => cleanup(true);
      $("#confirm-cancel").onclick = () => cleanup(false);
    });
  }

  // ---------- Navigation ----------

  function goStep(stepNum) {
    const n = Number(stepNum);
    if (n > S.maxVisitedStep) S.maxVisitedStep = n;
    S.step = String(stepNum);

    $$(".step-tab").forEach((b) => {
      const bs = Number(b.dataset.step);
      b.classList.toggle("active", b.dataset.step === S.step);
      const isDone = bs < n && (bs === 1 ? S.dossier : bs === 2 ? S.filing : false);
      b.classList.toggle("done", !!isDone);
      const numEl = b.querySelector(".step-num");
      if (numEl) numEl.textContent = isDone ? "✓" : String(bs);
    });
    $$(".panel").forEach((p) => p.classList.toggle("active", p.dataset.panel === S.step));
    showAlert("");
  }

  function openSettings(subtab) {
    S.inSettings = true;
    if (subtab) S.settingsTab = subtab;
    $("#btn-settings").classList.add("active");
    $("#settings-modal").classList.remove("hidden");
    $$(".subtab").forEach((b) => b.classList.toggle("active", b.dataset.subtab === S.settingsTab));
    $$(".subpanel").forEach((p) => p.classList.toggle("active", p.dataset.subpanel === S.settingsTab));
    $("#cfg-key-toast").classList.add("hidden");
    $("#cfg-branch-toast").classList.add("hidden");
  }

  function closeSettings() {
    S.inSettings = false;
    $("#btn-settings").classList.remove("active");
    $("#settings-modal").classList.add("hidden");
  }

  let crmPollTimer = null;

  function syncAuthModeUI(mode) {
    $("#cfg-vertex-auth").value = mode;
    $$("#auth-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.auth === mode));
    $("#auth-box-crm").classList.toggle("hidden", mode !== "crm_proxy");
    $("#auth-box-key").classList.toggle("hidden", mode !== "api_key");
    $("#auth-box-sa").classList.toggle("hidden", mode !== "service_account");
  }

  function stopCrmPolling() {
    if (crmPollTimer) {
      clearInterval(crmPollTimer);
      crmPollTimer = null;
    }
    $("#btn-crm-cancel").classList.add("hidden");
    $("#btn-crm-login").disabled = false;
    $("#btn-login-cancel").classList.add("hidden");
    $("#btn-login-start").disabled = false;
  }

  function updateLoginScreen() {
    const cfg = S.boot && S.boot.config ? S.boot.config : {};
    const sec = S.boot && S.boot.secrets ? S.boot.secrets : {};
    const crmUrl = cfg.crm_base_url || "https://crm.nextwork.ch";
    const isLoopback = /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|$)/i.test(crmUrl);
    const needsLogin = (cfg.vertex_auth_mode || "crm_proxy") === "crm_proxy" && !sec.has_crm_token;

    $("#login-screen").classList.toggle("hidden", !needsLogin);
    $("#login-host-label").textContent = crmUrl.replace(/^https?:\/\//, "");
    const needsSecret = !sec.has_iap_client_secret && !isLoopback;
    $("#login-secret-setup").classList.toggle("hidden", !needsSecret);
    $("#btn-login-start").classList.toggle("hidden", false);
  }

  async function startCrmLoginFlow(urlOverride, secretOverride, fromLoginScreen) {
    const toast = $("#cfg-key-toast");
    const lErr = $("#login-error-msg");
    const lStat = $("#login-status-msg");
    toast.classList.add("hidden");
    lErr.classList.add("hidden");

    const url = (urlOverride !== undefined ? urlOverride : ($("#cfg-crm-url").value || "")).trim();
    const res = await api().start_crm_login(url, (secretOverride || "").trim());
    if (!res.ok) {
      const msg = res.error || "Anmeldung konnte nicht gestartet werden.";
      if (fromLoginScreen) {
        lErr.textContent = msg;
        lErr.classList.remove("hidden");
      } else {
        toast.textContent = "Fehler: " + msg;
        toast.className = "result-toast error";
      }
      return;
    }
    $("#cfg-iap-secret").value = "";
    $("#cfg-iap-secret-adv").value = "";
    const initTxt = res.step_label || "Bitte im geöffneten Browser anmelden…";
    $("#crm-login-status").textContent = initTxt;
    $("#btn-crm-login").disabled = true;
    $("#btn-crm-cancel").classList.remove("hidden");
    lStat.textContent = initTxt;
    lStat.classList.remove("hidden");
    $("#btn-login-start").disabled = true;
    $("#btn-login-cancel").classList.remove("hidden");

    if (crmPollTimer) clearInterval(crmPollTimer);
    crmPollTimer = setInterval(async () => {
      const st = await api().get_crm_login_status();
      if (st.status === "waiting_iap" || st.status === "waiting_crm") {
        if (st.step_label) {
          $("#crm-login-status").textContent = st.step_label;
          lStat.textContent = st.step_label;
        }
      } else if (st.status === "success") {
        stopCrmPolling();
        lStat.classList.add("hidden");
        lErr.classList.add("hidden");
        if (st.state) applyBootState(st.state);
        else await loadInitialState();
        toast.textContent = "✓ Erfolgreich über Google IAP & neXt Match CRM verbunden.";
        toast.className = "result-toast";
        setFooterStatus("Angemeldet.");
      } else if (st.status === "error" || st.status === "cancelled") {
        stopCrmPolling();
        lStat.classList.add("hidden");
        $("#crm-login-status").textContent = "Doppel-Schloss: Google IAP + neXt CRM-Rechte.";
        if (st.status === "error") {
          const msg = st.error || "Anmeldung fehlgeschlagen.";
          toast.textContent = "Fehler: " + msg;
          toast.className = "result-toast error";
          lErr.textContent = msg;
          lErr.classList.remove("hidden");
        }
      }
    }, 600);
  }

  // ---------- Bootstrap ----------

  async function loadInitialState() {
    const boot = await api().get_initial_state();
    applyBootState(boot);
  }

  function applyBootState(boot) {
    S.boot = boot;
    S.templateInfo = boot.template_info || { exists: false, placeholders: [], includes_contact: false };
    S.draftBranches = JSON.parse(JSON.stringify(boot.config.branches || []));
    S.selectedModel = boot.config.vertex_model || "gemini-4-hydrogen";

    if (boot.last_model_probe && boot.last_model_probe.models) {
      S.modelProbeMap = {};
      boot.last_model_probe.models.forEach((m) => { S.modelProbeMap[m.id] = m; });
    }

    if (boot.logo_dark_url) {
      $("#brand-logo").src = boot.logo_dark_url;
    }
    if (boot.official_logo_light_url) {
      $("#login-brand-logo").src = boot.official_logo_light_url;
    }
    $("#app-version-label").textContent = "v" + boot.app_version;

    const updBtn = $("#btn-update-badge");
    if (boot.update && boot.update.update_available) {
      updBtn.classList.remove("hidden");
      updBtn.textContent = "Update v" + boot.update.latest_version;
      updBtn.onclick = async () => {
        if (boot.update.download_url) {
          window.open(boot.update.download_url, "_blank");
          return;
        }
        const res = await api().launch_update(boot.update.release_path);
        if (!res.ok) showAlert(res.error || "Update konnte nicht gestartet werden.");
      };
    } else {
      updBtn.classList.add("hidden");
    }

    renderBranchDropdown();
    renderHeaderRegion();
    renderStep1Summary();
    populateSettingsUI();
    updateLoginScreen();
  }

  function renderBranchDropdown() {
    const dd = $("#branch-dropdown");
    dd.textContent = "";
    const activeId = S.boot.config.active_branch_id;
    (S.boot.config.branches || []).forEach((b) => {
      const opt = document.createElement("option");
      opt.value = b.id;
      opt.textContent = b.name;
      if (b.id === activeId) opt.selected = true;
      dd.appendChild(opt);
    });
  }

  function renderHeaderRegion() {
    const cfg = S.boot.config;
    const regObj = (S.boot.allowed_regions || []).find((r) => r.id === cfg.region);
    const shortReg = regObj ? regObj.short : cfg.region;
    $("#region-pill-text").textContent = shortReg;
  }

  function renderStep1Summary() {
    const b = S.boot.active_branch;
    const tpl = b.template_path ? b.template_path.split("\\").pop() : "Keine Vorlage";
    const tplWarn = S.templateInfo.exists ? "" : " (fehlt)";
    const modelObj = (S.boot.model_catalog || []).find((m) => m.id === S.boot.config.vertex_model);
    const modelLabel = modelObj ? modelObj.name : (S.boot.config.vertex_model || "Gemini 4 Hydrogen");

    const sum = $("#s1-active-summary");
    sum.textContent = `${b.name}  ·  ${tpl}${tplWarn}  ·  ${modelLabel}`;
    sum.title = `Ordner: ${b.base_path || "–"}\nVorlage: ${b.template_path || "–"}`;

    $("#s1-base-path").textContent = b.base_path || "";
    $("#s1-tpl-name").textContent = tpl;
    $("#s1-model-name").textContent = S.boot.config.vertex_model || "";
  }

  // ---------- Step 1: Files & Drag/Drop ----------

  function renderFileList() {
    const list = $("#s1-file-list");
    list.textContent = "";

    const total = S.files.length;
    const blocked = S.files.filter((f) => !f.send_to_ai).length;
    const filesCard = $("#s1-files-card");
    const dropzone = $("#dropzone");
    if (filesCard) filesCard.classList.toggle("hidden", total === 0);
    if (dropzone) {
      dropzone.classList.toggle("spacious", total === 0);
      dropzone.classList.toggle("compact", total > 0);
    }

    $("#s1-file-count").textContent = total + (total === 1 ? " Datei" : " Dateien");
    const blkEl = $("#s1-blocked-count");
    if (blocked > 0) {
      blkEl.textContent = blocked + " privat";
      blkEl.classList.remove("hidden");
    } else {
      blkEl.classList.add("hidden");
    }

    if (total === 0) {
      return;
    }

    S.files.forEach((f, idx) => {
      const row = document.createElement("div");
      row.className = "file-row" + (!f.send_to_ai ? (f.status === "review" ? " review" : " blocked") : (f.user_override ? " review" : ""));

      const left = document.createElement("div");
      left.className = "file-left";

      if (f.thumb) {
        const img = document.createElement("img");
        img.className = "file-thumb";
        img.src = f.thumb;
        img.alt = f.name;
        left.appendChild(img);
      } else {
        const ic = document.createElement("div");
        ic.className = "file-thumb";
        ic.textContent = f.icon || "📄";
        left.appendChild(ic);
      }

      const info = document.createElement("div");
      const title = document.createElement("div");
      title.className = "file-title";
      title.textContent = f.name;

      const meta = document.createElement("div");
      meta.className = "file-meta";
      const pageTxt = f.pages && f.pages > 1 ? ` · ${f.pages} Seiten` : "";
      meta.textContent = `${f.label} · ${f.size_mb} MB${pageTxt}`;

      const reason = document.createElement("div");
      reason.className = "file-reason";
      reason.textContent = f.send_to_ai
        ? (f.user_override ? "Ausnahmsweise freigegeben" : "Bereit zur Auswertung")
        : f.reason;

      info.appendChild(title);
      info.appendChild(meta);
      info.appendChild(reason);
      left.appendChild(info);

      const actions = document.createElement("div");
      actions.className = "file-actions";

      const tog = document.createElement("button");
      tog.type = "button";
      tog.className = "btn sm " + (f.send_to_ai ? (f.user_override ? "danger-btn" : "ok") : "secondary");
      tog.textContent = f.send_to_ai
        ? (f.user_override ? "⚠ Freigegeben" : "✓ Wird gelesen")
        : (f.status === "review" ? "Prüfen" : "🔒 Bleibt lokal");
      tog.onclick = async () => {
        const res = await api().toggle_file_ai(idx, false);
        if (res.needs_confirm) {
          const ok = await confirmSensitiveOverride(res.file_name, res.reason);
          if (!ok) return;
          const res2 = await api().toggle_file_ai(idx, true);
          S.files = res2.files || [];
        } else {
          S.files = res.files || [];
        }
        renderFileList();
      };

      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn sm ghost";
      del.textContent = "×";
      del.title = "Entfernen";
      del.onclick = async () => {
        const res = await api().remove_file(idx);
        S.files = res.files || [];
        renderFileList();
      };

      actions.appendChild(tog);
      actions.appendChild(del);
      row.appendChild(left);
      row.appendChild(actions);
      list.appendChild(row);
    });
  }

  window.__onNativeDropStart = () => showLoading("Prüfe Dateien auf deinem PC…");
  window.__onNativeDropEnd = () => hideLoading();
  window.__onNativeFilesDropped = (files) => {
    hideLoading();
    S.files = files || [];
    renderFileList();
    setFooterStatus(`${S.files.length} Datei${S.files.length === 1 ? "" : "en"} geprüft.`);
  };

  function setupDropzone() {
    const dz = $("#dropzone");
    ["dragenter", "dragover"].forEach((ev) => {
      dz.addEventListener(ev, (e) => {
        e.preventDefault();
        dz.classList.add("drag-over");
      });
    });
    ["dragleave", "drop"].forEach((ev) => {
      dz.addEventListener(ev, (e) => {
        e.preventDefault();
        dz.classList.remove("drag-over");
      });
    });
    dz.addEventListener("drop", async (e) => {
      if (window.__nativeDropEnabled) return;
      const dtFiles = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
      if (!dtFiles.length) return;
      if (dtFiles.some((f) => f.pywebviewFullPath)) return;

      showLoading("Prüfe Dateien auf deinem PC…");
      try {
        for (const f of dtFiles) {
          const b64 = await readFileBase64(f);
          const res = await api().add_uploaded_file_bytes(f.name, b64);
          S.files = res.files || [];
        }
        renderFileList();
      } finally {
        hideLoading();
      }
    });
  }

  function readFileBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => {
        const res = String(r.result || "");
        resolve(res.includes(",") ? res.split(",")[1] : res);
      };
      r.onerror = reject;
      r.readAsDataURL(file);
    });
  }

  // ---------- Step 2: Preview, Editor & Hints ----------

  function setStep2Mode(mode) {
    S.step2Mode = mode;
    $("#btn-mode-preview").classList.toggle("active", mode === "preview");
    $("#btn-mode-edit").classList.toggle("active", mode === "edit");
    $("#s2-docx-preview").classList.toggle("hidden", mode !== "preview");
    $("#s2-docx-editor").classList.toggle("hidden", mode !== "edit");
    if (mode === "preview") renderDossierPreview();
    if (mode === "edit") renderDossierEditor();
  }

  function renderStep2() {
    if (!S.dossier) return;

    const mbox = $("#s2-merge-box");
    mbox.textContent = "";
    if (S.mergeCandidates.length > 0) {
      mbox.classList.remove("hidden");
      const info = document.createElement("div");
      const st = document.createElement("strong");
      st.textContent = "Früheren Ordner gefunden: ";
      info.appendChild(st);
      info.appendChild(document.createTextNode("Sollen die alten Unterlagen übernommen werden?"));

      const sel = document.createElement("select");
      sel.className = "input";
      sel.style.maxWidth = "440px";
      const optNone = document.createElement("option");
      optNone.value = "";
      optNone.textContent = "Neu anlegen (nicht zusammenführen)";
      sel.appendChild(optNone);
      S.mergeCandidates.forEach((mc) => {
        const o = document.createElement("option");
        o.value = mc.path;
        const matchTag = mc.exact_match ? "✓ Exakt" : "Ähnlich";
        o.textContent = `[${matchTag}] ${mc.year} · ${mc.folder_name} (${mc.file_count} Dateien)`;
        if (mc.path === S.selectedMergePath) o.selected = true;
        sel.appendChild(o);
      });
      sel.onchange = async () => {
        S.selectedMergePath = sel.value;
        await api().set_merge_source(sel.value);
      };

      mbox.appendChild(info);
      mbox.appendChild(sel);
    } else {
      mbox.classList.add("hidden");
    }

    const tplName = (S.boot.active_branch.template_path || "").split("\\").pop() || "Vorlage";
    $("#s2-tpl-badge").textContent = `${S.boot.active_branch.name} · ${tplName}`;

    if (S.step2Mode === "edit") renderDossierEditor();
    else renderDossierPreview();

    $("#s2-photo-stage").textContent =
      "Foto: " + (S.photo ? S.photo.stage : "Keines") + (S.usePhoto ? "" : " (ausgeblendet)");

    const body = $("#s2-analysis-body");
    body.textContent = "";
    const bc = S.dossier.berater_check || {};
    const sections = [
      ["Widersprüche & Abgleich", bc.widersprueche || []],
      ["Zeitlücken", bc.zeitluecken || []],
      ["Fehlende Angaben", bc.fehlende_angaben || []],
      ["Weitere Hinweise", bc.hinweise || []],
    ];
    let totalAlerts = 0;
    sections.forEach(([title, items]) => {
      if (!items.length) return;
      totalAlerts += items.length;
      const h3 = document.createElement("h3");
      h3.textContent = title;
      const ul = document.createElement("ul");
      items.forEach((it) => {
        const li = document.createElement("li");
        li.textContent = it;
        ul.appendChild(li);
      });
      body.appendChild(h3);
      body.appendChild(ul);
    });
    if (totalAlerts === 0) {
      const okDiv = document.createElement("div");
      okDiv.className = "badge ok";
      okDiv.textContent = "✓ Alles sieht stimmig aus";
      body.appendChild(okDiv);
    }
    const cb = $("#s2-check-badge");
    cb.textContent = totalAlerts === 0 ? "Alles gut" : `${totalAlerts} Hinweis${totalAlerts === 1 ? "" : "e"}`;
    cb.className = "badge " + (totalAlerts === 0 ? "ok" : "warn");
  }

  function renderDossierPreview() {
    const d = S.dossier;
    const paper = $("#s2-docx-preview");
    paper.textContent = "";
    if (!d) return;

    const logoUrl = (S.boot && S.boot.official_logo_light_url) || "";
    const xUrl = (S.boot && S.boot.official_x_url) || "";
    const branchName = (S.boot && S.boot.active_branch && S.boot.active_branch.name) || "Sargans";
    const isZurich = branchName.toLowerCase().includes("zürich") || branchName.toLowerCase().includes("zuerich");

    const footerLeft = isZurich
      ? ["Temporär- und Dauerstellen", "Schweizergasse 20 • 8001 Zürich"]
      : ["Temporär- und Dauerstellen", "Bahnhofpark 1 • 7320 Sargans"];
    const footerRight = isZurich
      ? ["Telefon 044 216 99 88", "www.nextwork.ch • info@nextwork.ch"]
      : ["Telefon 081 720 01 40 • Fax 081 720 01 40", "www.nextwork.ch • sargans@nextwork.ch"];

    const makeFooter = () => {
      const f = document.createElement("div");
      f.className = "cv-footer";
      const fl = document.createElement("div");
      fl.className = "cv-footer-col left";
      const fl1 = document.createElement("strong");
      fl1.textContent = footerLeft[0];
      const fl2 = document.createElement("span");
      fl2.textContent = footerLeft[1];
      fl.appendChild(fl1);
      fl.appendChild(fl2);

      const fc = document.createElement("div");
      fc.className = "cv-footer-center";
      if (xUrl) {
        const xi = document.createElement("img");
        xi.src = xUrl;
        xi.alt = "X";
        xi.className = "cv-footer-x";
        fc.appendChild(xi);
      }

      const fr = document.createElement("div");
      fr.className = "cv-footer-col right";
      const fr1 = document.createElement("span");
      fr1.textContent = footerRight[0];
      const fr2 = document.createElement("span");
      fr2.textContent = footerRight[1];
      fr.appendChild(fr1);
      fr.appendChild(fr2);

      f.appendChild(fl);
      f.appendChild(fc);
      f.appendChild(fr);
      return f;
    };

    const makeHeaderLogo = (sizeClass) => {
      const wrap = document.createElement("div");
      wrap.className = "cv-logo-wrap " + sizeClass;
      if (logoUrl) {
        const img = document.createElement("img");
        img.src = logoUrl;
        img.alt = "neXt work";
        wrap.appendChild(img);
      }
      return wrap;
    };

    // ===== PAGE 1: DECKBLATT (1:1 Vorlage_CV.docx) =====
    const p1 = document.createElement("div");
    p1.className = "cv-sheet cv-cover";
    p1.appendChild(makeHeaderLogo("mini"));
    p1.appendChild(makeHeaderLogo("hero"));

    const conf = document.createElement("div");
    conf.className = "cv-confidential";
    conf.textContent = "Vertraulich";
    p1.appendChild(conf);

    const rule1 = document.createElement("div");
    rule1.className = "cv-rule";
    p1.appendChild(rule1);

    const docLabel = document.createElement("div");
    docLabel.className = "cv-cover-title";
    docLabel.textContent = "BEWERBUNGSUNTERLAGEN";
    p1.appendChild(docLabel);

    const von = document.createElement("div");
    von.className = "cv-cover-von";
    von.textContent = "von";
    p1.appendChild(von);

    const fullName = document.createElement("div");
    fullName.className = "cv-cover-name";
    fullName.textContent = d.name_vollstaendig || "k.A.";
    p1.appendChild(fullName);

    const rule2 = document.createElement("div");
    rule2.className = "cv-rule";
    p1.appendChild(rule2);

    const photoSlot = document.createElement("div");
    photoSlot.className = "cv-cover-photo";
    if (S.usePhoto && S.photo && S.photo.found && S.photo.data_url) {
      const pImg = document.createElement("img");
      pImg.src = S.photo.data_url;
      pImg.alt = "Kandidatenfoto";
      photoSlot.appendChild(pImg);
    }
    p1.appendChild(photoSlot);

    const phSet = new Set(S.templateInfo.placeholders || []);
    if (isZurich || phSet.has("{{BERATER_NAME}}")) {
      const fuer = document.createElement("div");
      fuer.className = "cv-cover-fuer";
      fuer.textContent = "FÜR DIE ANSTELLUNG";
      const als = document.createElement("div");
      als.className = "cv-cover-als";
      als.textContent = "ALS";
      p1.appendChild(fuer);
      p1.appendChild(als);
    }

    const coverJob = document.createElement("div");
    coverJob.className = "cv-cover-job";
    coverJob.textContent = d.berufstitel || "k.A.";
    p1.appendChild(coverJob);

    p1.appendChild(makeFooter());
    paper.appendChild(p1);

    // ===== PAGE 2: LEBENSLAUF (1:1 Vorlage_CV.docx) =====
    const p2 = document.createElement("div");
    p2.className = "cv-sheet cv-body-sheet";
    p2.appendChild(makeHeaderLogo("mini"));

    const addBar = (title) => {
      const bar = document.createElement("div");
      bar.className = "cv-bar";
      bar.textContent = title;
      p2.appendChild(bar);
    };

    // Personalien
    addBar("Personalien");
    const pers = d.personalien || {};
    const kv = document.createElement("div");
    kv.className = "cv-kv";
    const fields = [
      ["Name", pers.nachname],
      ["Vorname", pers.vorname],
      ["Geburtsdatum", pers.geburtsdatum],
    ];
    if (phSet.has("{{STRASSE}}")) {
      fields.push(["Adresse", pers.strasse || "k.A."]);
      fields.push(["", pers.wohnort || "k.A."]);
    } else {
      fields.push(["Wohnort", pers.wohnort]);
    }
    if (phSet.has("{{TELEFON}}")) fields.push(["Telefon", pers.telefon]);
    if (phSet.has("{{EMAIL}}")) fields.push(["E-Mail", pers.email]);
    fields.push(
      ["Familienstand", pers.familienstand],
      ["Nationalität", pers.nationalitaet],
      ["Eintritt", pers.eintritt],
      ["Führerschein", pers.fuehrerschein]
    );
    fields.forEach(([k, v]) => {
      const kEl = document.createElement("span");
      kEl.textContent = k;
      const vEl = document.createElement("span");
      vEl.textContent = v || "k.A.";
      kv.appendChild(kEl);
      kv.appendChild(vEl);
    });
    p2.appendChild(kv);

    // Berufserfahrung
    addBar("Berufserfahrung");
    (d.berufserfahrung || []).forEach((st) => {
      const box = document.createElement("div");
      box.className = "cv-station";
      const row = document.createElement("div");
      row.className = "cv-kv";
      const per = document.createElement("span");
      per.textContent = st.zeitraum || "";
      const tit = document.createElement("strong");
      tit.textContent = st.titel || "";
      row.appendChild(per);
      row.appendChild(tit);
      if (st.firma) {
        row.appendChild(document.createElement("span"));
        const co = document.createElement("span");
        co.textContent = st.firma;
        row.appendChild(co);
      }
      box.appendChild(row);
      if (st.taetigkeiten && st.taetigkeiten.length) {
        const ul = document.createElement("ul");
        ul.className = "cv-bullets";
        st.taetigkeiten.forEach((t) => {
          const li = document.createElement("li");
          li.textContent = t;
          ul.appendChild(li);
        });
        box.appendChild(ul);
      }
      p2.appendChild(box);
    });

    // Ausbildung / Schulbildung
    addBar("Ausbildung / Schulbildung");
    (d.ausbildung || []).forEach((ab) => {
      const box = document.createElement("div");
      box.className = "cv-station";
      const row = document.createElement("div");
      row.className = "cv-kv";
      const per = document.createElement("span");
      per.textContent = ab.zeitraum || "";
      const tit = document.createElement("strong");
      tit.textContent = ab.titel || "";
      row.appendChild(per);
      row.appendChild(tit);
      if (ab.institution) {
        row.appendChild(document.createElement("span"));
        const inst = document.createElement("span");
        inst.textContent = ab.institution;
        row.appendChild(inst);
      }
      box.appendChild(row);
      if (ab.schwerpunkte && ab.schwerpunkte.length) {
        const ul = document.createElement("ul");
        ul.className = "cv-bullets";
        ab.schwerpunkte.forEach((t) => {
          const li = document.createElement("li");
          li.textContent = t;
          ul.appendChild(li);
        });
        box.appendChild(ul);
      }
      p2.appendChild(box);
    });

    // Sprachkenntnisse
    if ((d.sprachkenntnisse || []).length) {
      addBar("Sprachkenntnisse");
      const skv = document.createElement("div");
      skv.className = "cv-kv";
      d.sprachkenntnisse.forEach((sp) => {
        const s1 = document.createElement("span");
        s1.textContent = sp.sprache || "";
        const s2 = document.createElement("span");
        s2.textContent = sp.niveau || "";
        skv.appendChild(s1);
        skv.appendChild(s2);
      });
      p2.appendChild(skv);
    }

    // Kompetenzen (Bulletpoints for both Sargans & Zurich)
    if ((d.kompetenzen || []).length) {
      addBar("Kompetenzen");
      const kompWrap = document.createElement("ul");
      kompWrap.className = "cv-komp";
      d.kompetenzen.forEach((k) => {
        const li = document.createElement("li");
        li.textContent = k;
        kompWrap.appendChild(li);
      });
      p2.appendChild(kompWrap);
    }

    // Referenz (Zurich template or templates containing {{BERATER_NAME}})
    if (phSet.has("{{BERATER_NAME}}") || phSet.has("{{BERATER_FUNKTION}}")) {
      const crmUser = (S.boot && S.boot.secrets && S.boot.secrets.crm_user) || {};
      addBar("Referenz");
      const rt1 = document.createElement("p");
      rt1.className = "cv-ref-text";
      rt1.textContent = "neXt work AG kann bei früheren Arbeitgebern Referenzen einholen. Gegenstand dieser Gespräche werden u.a. die Berufserfahrung, Arbeitsleistung, Arbeitsqualität und das Verhalten am Arbeitsplatz sein.";
      const rt2 = document.createElement("p");
      rt2.className = "cv-ref-text";
      rt2.textContent = "Die Einzelheiten dieser Referenzauskünfte werden wir Ihnen gern telefonisch übermitteln.";
      const sig = document.createElement("div");
      sig.className = "cv-ref-sig";
      const sOrg = document.createElement("strong");
      sOrg.textContent = "neXt work AG";
      const sName = document.createElement("div");
      sName.style.marginTop = "10px";
      sName.textContent = crmUser.name || "Personalberatung";
      const sRole = document.createElement("div");
      const rTxt = crmUser.role || "neXt work AG";
      const bTxt = crmUser.branch ? ` · Filiale ${crmUser.branch}` : "";
      sRole.textContent = rTxt + (crmUser.branch && !rTxt.toLowerCase().includes(crmUser.branch.toLowerCase()) ? bTxt : "");
      sig.appendChild(sOrg);
      sig.appendChild(sName);
      sig.appendChild(sRole);
      p2.appendChild(rt1);
      p2.appendChild(rt2);
      p2.appendChild(sig);
    }

    p2.appendChild(makeFooter());
    paper.appendChild(p2);
  }

  function makeInput(val, placeholder, onChange) {
    const inp = document.createElement("input");
    inp.className = "input";
    inp.value = val || "";
    inp.placeholder = placeholder || "";
    inp.oninput = () => onChange(inp.value);
    return inp;
  }

  function renderDossierEditor() {
    const wrap = $("#s2-docx-editor");
    wrap.textContent = "";
    const d = S.dossier;
    if (!d) return;

    const gHead = document.createElement("div");
    gHead.className = "ed-group";
    const hHead = document.createElement("h4");
    hHead.textContent = "Kopf";
    gHead.appendChild(hHead);
    const rHead = document.createElement("div");
    rHead.className = "ed-row-2";
    rHead.appendChild(makeInput(d.name_vollstaendig, "Vollständiger Name", (v) => { d.name_vollstaendig = v; }));
    rHead.appendChild(makeInput(d.berufstitel, "Berufstitel", (v) => { d.berufstitel = v; }));
    gHead.appendChild(rHead);
    wrap.appendChild(gHead);

    const gPers = document.createElement("div");
    gPers.className = "ed-group";
    const hPers = document.createElement("h4");
    hPers.textContent = "Personalien";
    gPers.appendChild(hPers);
    const pers = d.personalien || (d.personalien = {});
    const pGrid = document.createElement("div");
    pGrid.className = "ed-row-2";
    [
      ["nachname", "Nachname"],
      ["vorname", "Vorname(n)"],
      ["geburtsdatum", "Geburtsdatum"],
      ["wohnort", "Wohnort"],
      ["familienstand", "Familienstand"],
      ["nationalitaet", "Nationalität / Bewilligung"],
      ["eintritt", "Eintritt"],
      ["fuehrerschein", "Führerschein"],
    ].forEach(([key, label]) => {
      const f = document.createElement("div");
      f.className = "field";
      const l = document.createElement("label");
      l.textContent = label;
      f.appendChild(l);
      f.appendChild(makeInput(pers[key], label, (v) => { pers[key] = v; }));
      pGrid.appendChild(f);
    });
    gPers.appendChild(pGrid);
    wrap.appendChild(gPers);

    const gBeruf = document.createElement("div");
    gBeruf.className = "ed-group";
    const hBeruf = document.createElement("h4");
    hBeruf.textContent = "Berufserfahrung (eine Zeile pro Punkt)";
    gBeruf.appendChild(hBeruf);
    (d.berufserfahrung || []).forEach((st, idx) => {
      const box = document.createElement("div");
      box.className = "ed-station";
      if (idx === 0) box.style.borderTop = "none";
      const r3 = document.createElement("div");
      r3.className = "ed-row-3";
      r3.appendChild(makeInput(st.zeitraum, "Zeitraum", (v) => { st.zeitraum = v; }));
      r3.appendChild(makeInput(st.titel, "Jobtitel", (v) => { st.titel = v; }));
      r3.appendChild(makeInput(st.firma, "Firma, Ort", (v) => { st.firma = v; }));
      const ta = document.createElement("textarea");
      ta.className = "textarea";
      ta.rows = Math.max(2, (st.taetigkeiten || []).length);
      ta.value = (st.taetigkeiten || []).join("\n");
      ta.oninput = () => { st.taetigkeiten = ta.value.split("\n").map((x) => x.trim()).filter(Boolean); };
      box.appendChild(r3);
      box.appendChild(ta);
      gBeruf.appendChild(box);
    });
    wrap.appendChild(gBeruf);

    const gSK = document.createElement("div");
    gSK.className = "ed-group";
    const hSK = document.createElement("h4");
    hSK.textContent = "Sprachen & Kompetenzen";
    gSK.appendChild(hSK);
    const taLang = document.createElement("textarea");
    taLang.className = "textarea";
    taLang.rows = 3;
    taLang.placeholder = "Deutsch | Muttersprache";
    taLang.value = (d.sprachkenntnisse || []).map((s) => `${s.sprache} | ${s.niveau}`).join("\n");
    taLang.oninput = () => {
      d.sprachkenntnisse = taLang.value.split("\n").map((line) => {
        const [spr, ...rest] = line.split("|");
        return { sprache: (spr || "").trim(), niveau: rest.join("|").trim() };
      }).filter((s) => s.sprache);
    };
    const taKomp = document.createElement("textarea");
    taKomp.className = "textarea";
    taKomp.rows = 3;
    taKomp.style.marginTop = "8px";
    taKomp.placeholder = "AutoCAD\nMS-Office";
    taKomp.value = (d.kompetenzen || []).join("\n");
    taKomp.oninput = () => {
      d.kompetenzen = taKomp.value.split("\n").map((x) => x.trim()).filter(Boolean);
    };
    gSK.appendChild(taLang);
    gSK.appendChild(taKomp);
    wrap.appendChild(gSK);
  }

  // ---------- Step 3: PDF & Learning ----------

  function renderLearningSuggestions() {
    const box = $("#s3-learning-box");
    const list = $("#s3-learning-list");
    list.textContent = "";
    if (!S.learningSuggestions || !S.learningSuggestions.length) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    S.learningSuggestions.forEach((rule, idx) => {
      const row = document.createElement("div");
      row.className = "learn-item";
      const lbl = document.createElement("span");
      lbl.textContent = rule.label;

      const btns = document.createElement("div");
      btns.className = "btn-group";

      const bLoc = document.createElement("button");
      bLoc.type = "button";
      bLoc.className = "btn sm primary";
      bLoc.textContent = "Für mich merken";
      bLoc.onclick = async () => {
        const res = await api().save_personal_rule(rule);
        if (res.ok) {
          S.boot.personal_rules = res.personal_rules;
          S.learningSuggestions.splice(idx, 1);
          renderLearningSuggestions();
          renderLearningSettings();
          setFooterStatus("Regel lokal gespeichert.");
        }
      };

      const bGlob = document.createElement("button");
      bGlob.type = "button";
      bGlob.className = "btn sm secondary";
      bGlob.textContent = "Fürs Team vorschlagen";
      bGlob.onclick = async () => {
        const res = await api().propose_global_rule(rule);
        if (res.ok) {
          S.boot.proposals = res.proposals || [];
          S.learningSuggestions.splice(idx, 1);
          renderLearningSuggestions();
          renderLearningSettings();
          setFooterStatus("Vorschlag gespeichert.");
        } else {
          showAlert(res.error || "Vorschlag konnte nicht gespeichert werden.");
        }
      };

      const bIgn = document.createElement("button");
      bIgn.type = "button";
      bIgn.className = "btn sm ghost";
      bIgn.textContent = "×";
      bIgn.onclick = () => {
        S.learningSuggestions.splice(idx, 1);
        renderLearningSuggestions();
      };

      btns.appendChild(bLoc);
      btns.appendChild(bGlob);
      btns.appendChild(bIgn);
      row.appendChild(lbl);
      row.appendChild(btns);
      list.appendChild(row);
    });
  }

  function renderPdfList() {
    const list = $("#s3-pdf-list");
    list.textContent = "";
    if (!S.pdfItems.length) {
      const emp = document.createElement("div");
      emp.className = "empty-soft";
      emp.textContent = "Bitte erst in Schritt 2 das Word-Dossier erstellen.";
      list.appendChild(emp);
      return;
    }

    let count = 0;
    let totalMb = 0;
    S.pdfItems.forEach((item, idx) => {
      if (item.checked) {
        count++;
        totalMb += Number(item.size_mb || 0);
      }

      const row = document.createElement("div");
      row.className = "pdf-row" + (item.sensitive ? " sensitive" : "");

      const left = document.createElement("label");
      left.className = "pdf-left";

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = !!item.checked;
      cb.disabled = !!item.locked;
      cb.onchange = () => {
        item.checked = cb.checked;
        renderPdfList();
      };

      const info = document.createElement("div");
      const title = document.createElement("div");
      title.className = "file-title";
      title.textContent = `${idx + 1}. ${item.name}`;
      const sub = document.createElement("div");
      sub.className = "file-reason";
      sub.textContent = item.sensitive
        ? (item.checked ? "⚠ Privat – bitte nicht an Kunden senden!" : `${item.category} · automatisch ausgeschlossen`)
        : `${item.category} · ${item.size_mb} MB`;
      if (item.sensitive && item.checked) sub.style.color = "#b91c1c";

      info.appendChild(title);
      info.appendChild(sub);
      left.appendChild(cb);
      left.appendChild(info);

      const acts = document.createElement("div");
      acts.className = "btn-group";
      if (idx > 1) {
        const up = document.createElement("button");
        up.type = "button";
        up.className = "btn sm ghost";
        up.textContent = "↑";
        up.title = "Nach oben";
        up.onclick = () => {
          [S.pdfItems[idx - 1], S.pdfItems[idx]] = [S.pdfItems[idx], S.pdfItems[idx - 1]];
          renderPdfList();
        };
        acts.appendChild(up);
      }
      if (idx > 0 && idx < S.pdfItems.length - 1) {
        const dn = document.createElement("button");
        dn.type = "button";
        dn.className = "btn sm ghost";
        dn.textContent = "↓";
        dn.title = "Nach unten";
        dn.onclick = () => {
          [S.pdfItems[idx], S.pdfItems[idx + 1]] = [S.pdfItems[idx + 1], S.pdfItems[idx]];
          renderPdfList();
        };
        acts.appendChild(dn);
      }

      row.appendChild(left);
      row.appendChild(acts);
      list.appendChild(row);
    });

    $("#s3-pdf-stats").textContent = `${count} Dokument${count === 1 ? "" : "e"} · ${totalMb.toFixed(1)} MB`;
  }

  // ---------- Settings Modal ----------

  function populateSettingsUI() {
    const cfg = S.boot.config;
    const sec = S.boot.secrets;

    const rSel = $("#cfg-region");
    rSel.textContent = "";
    (S.boot.allowed_regions || []).forEach((r) => {
      const opt = document.createElement("option");
      opt.value = r.id;
      opt.textContent = r.short;
      if (r.id === cfg.region) opt.selected = true;
      rSel.appendChild(opt);
    });

    syncAuthModeUI(cfg.vertex_auth_mode || "crm_proxy");
    $("#cfg-crm-url").value = cfg.crm_base_url || "https://crm.nextwork.ch";
    $("#cfg-iap-client-id").value = cfg.iap_oauth_client_id || "";
    $("#cfg-iap-secret").value = "";
    $("#cfg-iap-secret-adv").value = "";
    $("#cfg-vertex-project").value = cfg.vertex_project || "";
    $("#cfg-pdf-pattern").value = cfg.pdf_filename_pattern || "Dossier_{NACHNAME}_{VORNAME}.pdf";
    $("#cfg-vertex-key").value = "";

    // Show inline IAP secret prompt only if not yet stored (and not loopback dev URL)
    const isLoopback = /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|$)/i.test($("#cfg-crm-url").value.trim());
    $("#crm-iap-secret-prompt").classList.toggle("hidden", !!sec.has_iap_client_secret || isLoopback);

    const crmUser = sec.crm_user || {};
    $("#crm-logged-out-view").classList.toggle("hidden", !!sec.has_crm_token);
    $("#crm-logged-in-view").classList.toggle("hidden", !sec.has_crm_token);
    if (sec.has_crm_token) {
      $("#crm-user-name").textContent = crmUser.name || crmUser.email || "Mit neXt CRM verbunden";
      const iapTag = sec.has_iap_session ? "Google IAP aktiv" : (isLoopback ? "Lokal (ohne IAP)" : "IAP prüfen");
      const subParts = [crmUser.email || sec.iap_email, crmUser.branch, iapTag].filter(Boolean);
      $("#crm-user-sub").textContent = subParts.join(" · ");
    }

    const mode = cfg.vertex_auth_mode || "crm_proxy";
    const hasAuth = mode === "crm_proxy"
      ? !!sec.has_crm_token
      : (mode === "service_account" ? !!sec.has_vertex_sa_json : !!sec.has_vertex_api_key);
    const cp = $("#cfg-connection-pill");
    cp.textContent = hasAuth ? "✓ Verbunden" : (mode === "crm_proxy" ? "Anmelden" : "Key fehlt");
    cp.className = "badge " + (hasAuth ? "ok" : "warn");

    const parts = [];
    if (sec.has_crm_token) parts.push("CRM-Token");
    if (sec.has_iap_session) parts.push("Google-IAP-Token");
    if (sec.has_iap_client_secret) parts.push("IAP-Secret");
    if (sec.has_vertex_api_key) parts.push(`API-Key (${sec.vertex_api_key_masked})`);
    if (sec.has_vertex_sa_json) parts.push("Service-Account JSON");
    $("#cfg-vertex-secret-status").textContent = parts.length ? "Im Tresor: " + parts.join(" · ") : "";

    $("#cfg-shared-root").value = cfg.shared_root || "";

    renderModelGrid();
    renderBranchCards();
    renderLearningSettings();
  }

  function renderModelGrid() {
    const sel = $("#cfg-model-select");
    const detail = $("#cfg-model-detail");
    if (!sel) return;
    sel.textContent = "";
    const catalog = S.boot.model_catalog || [];

    catalog.forEach((m) => {
      const probe = S.modelProbeMap[m.id];
      const opt = document.createElement("option");
      opt.value = m.id;
      let suffix = m.best_for ? ` — ${m.best_for}` : "";
      if (probe) {
        if (probe.status === "available") suffix = ` — ✓ Aktiv${probe.latency_ms ? " (" + probe.latency_ms + " ms)" : ""}`;
        else if (probe.status === "unavailable") suffix = " — Nicht freigeschaltet";
      }
      opt.textContent = m.name + suffix;
      if (S.selectedModel === m.id) opt.selected = true;
      sel.appendChild(opt);
    });

    sel.onchange = () => {
      S.selectedModel = sel.value;
      updateModelDetail();
    };
    updateModelDetail();

    function updateModelDetail() {
      const activeObj = catalog.find((x) => x.id === S.selectedModel);
      $("#cfg-active-model-label").textContent = activeObj ? activeObj.name : S.selectedModel;
      const probe = S.modelProbeMap[S.selectedModel];
      if (probe && probe.status === "available") {
        detail.textContent = `✓ ${activeObj ? activeObj.name : S.selectedModel} ist erreichbar (${activeObj ? activeObj.speed + " · " + activeObj.cost : ""}).`;
        detail.style.color = "var(--ok)";
      } else if (probe && probe.detail) {
        detail.textContent = probe.detail;
        detail.style.color = "var(--warn)";
      } else if (activeObj) {
        detail.textContent = `${activeObj.best_for} · Tempo: ${activeObj.speed} · Kosten: ${activeObj.cost}`;
        detail.style.color = "var(--muted)";
      } else {
        detail.textContent = "";
      }
    }
  }

  function renderBranchCards() {
    const wrap = $("#cfg-branches-list");
    wrap.textContent = "";

    S.draftBranches.forEach((b, idx) => {
      const card = document.createElement("div");
      card.className = "branch-card";

      const head = document.createElement("div");
      head.className = "branch-card-head";

      const nameInput = document.createElement("input");
      nameInput.className = "input branch-name-inp";
      nameInput.value = b.name;
      nameInput.placeholder = "Filialname";
      nameInput.oninput = () => { b.name = nameInput.value; };

      const rightHead = document.createElement("div");
      rightHead.className = "btn-group";
      const scanBadge = document.createElement("span");
      scanBadge.className = "badge neutral";
      scanBadge.textContent = `${b.status_available || "01_Verfügbar"} / ${b.status_placed || "02_Im Einsatz"}`;
      rightHead.appendChild(scanBadge);

      if (S.draftBranches.length > 1) {
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn sm ghost";
        delBtn.textContent = "×";
        delBtn.title = "Filiale entfernen";
        delBtn.onclick = () => {
          S.draftBranches.splice(idx, 1);
          renderBranchCards();
        };
        rightHead.appendChild(delBtn);
      }
      head.appendChild(nameInput);
      head.appendChild(rightHead);

      const fields = document.createElement("div");
      fields.className = "branch-fields";

      // Folder row
      const rBase = document.createElement("div");
      rBase.className = "branch-field-row";
      const lBase = document.createElement("label");
      lBase.textContent = "Ordner";
      const iBase = document.createElement("input");
      iBase.className = "input";
      iBase.value = b.base_path || "";
      iBase.placeholder = "Google-Drive Hauptordner…";
      iBase.oninput = () => { b.base_path = iBase.value; };
      const btnBaseGroup = document.createElement("div");
      btnBaseGroup.className = "btn-group";
      const btnFolder = document.createElement("button");
      btnFolder.type = "button";
      btnFolder.className = "btn sm secondary";
      btnFolder.textContent = "Wählen…";
      btnFolder.onclick = async () => {
        const res = await api().pick_folder_dialog();
        if (res.ok && res.path) {
          b.base_path = res.path;
          iBase.value = res.path;
          if (res.scan) {
            b.status_available = res.scan.status_available || b.status_available;
            b.status_placed = res.scan.status_placed || b.status_placed;
            if (res.scan.template_found && !b.template_path) b.template_path = res.scan.template_found;
            renderBranchCards();
          }
        }
      };
      const btnScan = document.createElement("button");
      btnScan.type = "button";
      btnScan.className = "btn sm ghost";
      btnScan.textContent = "↻";
      btnScan.title = "Ordner-Struktur automatisch erkennen";
      btnScan.onclick = async () => {
        const scan = await api().scan_folder(b.base_path || "");
        b.status_available = scan.status_available || b.status_available;
        b.status_placed = scan.status_placed || b.status_placed;
        if (scan.template_found) b.template_path = scan.template_found;
        scanBadge.textContent = `${b.status_available} / ${b.status_placed}`;
      };
      btnBaseGroup.appendChild(btnFolder);
      btnBaseGroup.appendChild(btnScan);
      rBase.appendChild(lBase);
      rBase.appendChild(iBase);
      rBase.appendChild(btnBaseGroup);

      // Template row
      const rTpl = document.createElement("div");
      rTpl.className = "branch-field-row";
      const lTpl = document.createElement("label");
      lTpl.textContent = "Vorlage";
      const iTpl = document.createElement("input");
      iTpl.className = "input";
      iTpl.value = b.template_path || "";
      iTpl.placeholder = "Vorlage_CV.docx…";
      iTpl.oninput = () => { b.template_path = iTpl.value; };
      const btnTpl = document.createElement("button");
      btnTpl.type = "button";
      btnTpl.className = "btn sm secondary";
      btnTpl.textContent = "Wählen…";
      btnTpl.onclick = async () => {
        const res = await api().pick_template_dialog();
        if (res.ok && res.path) {
          b.template_path = res.path;
          iTpl.value = res.path;
        }
      };
      rTpl.appendChild(lTpl);
      rTpl.appendChild(iTpl);
      rTpl.appendChild(btnTpl);

      fields.appendChild(rBase);
      fields.appendChild(rTpl);

      // Per-branch default filename patterns (Word & PDF)
      const rDx = document.createElement("div");
      rDx.className = "branch-field-row";
      const lDx = document.createElement("label");
      lDx.textContent = "Word-Name";
      const iDx = document.createElement("input");
      iDx.className = "input";
      iDx.value = b.docx_filename_pattern || "CV_{NACHNAME}_{VORNAME}.docx";
      iDx.placeholder = "{VORNAME}_{NACHNAME}_{BERUF}.docx";
      iDx.oninput = () => { b.docx_filename_pattern = iDx.value; };
      const hDx = document.createElement("span");
      hDx.className = "muted-sm";
      hDx.style.fontSize = "11px";
      hDx.textContent = "{VORNAME} {NACHNAME} {BERUF}";
      rDx.appendChild(lDx);
      rDx.appendChild(iDx);
      rDx.appendChild(hDx);

      const rPf = document.createElement("div");
      rPf.className = "branch-field-row";
      const lPf = document.createElement("label");
      lPf.textContent = "PDF-Name";
      const iPf = document.createElement("input");
      iPf.className = "input";
      iPf.value = b.pdf_filename_pattern || "Dossier_{NACHNAME}_{VORNAME}.pdf";
      iPf.placeholder = "Dossier_{VORNAME}_{NACHNAME}_{BERUF}.pdf";
      iPf.oninput = () => { b.pdf_filename_pattern = iPf.value; };
      const hPf = document.createElement("span");
      hPf.className = "muted-sm";
      hPf.style.fontSize = "11px";
      hPf.textContent = "{VORNAME} {NACHNAME} {BERUF}";
      rPf.appendChild(lPf);
      rPf.appendChild(iPf);
      rPf.appendChild(hPf);

      fields.appendChild(rDx);
      fields.appendChild(rPf);
      card.appendChild(head);
      card.appendChild(fields);
      wrap.appendChild(card);
    });
  }

  function renderLearningSettings() {
    // 1. Advisor Profile Card
    const profWrap = $("#cfg-advisor-profile");
    if (profWrap) {
      profWrap.textContent = "";
      const u = (S.boot.secrets && S.boot.secrets.crm_user) || {};
      const activeBranch = (S.boot.active_branch && S.boot.active_branch.name) || "Sargans";
      const fullName = u.name || "Nicht über CRM angemeldet";
      const initials = fullName.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "NW";

      const av = document.createElement("div");
      av.className = "profile-avatar";
      av.textContent = initials;

      const info = document.createElement("div");
      const nm = document.createElement("div");
      nm.className = "profile-name";
      nm.textContent = fullName;
      const meta = document.createElement("div");
      meta.className = "profile-meta";
      meta.textContent = [u.email, u.role, u.branch || activeBranch].filter(Boolean).join(" · ") || "Lokale Nutzung";
      const note = document.createElement("div");
      note.className = "profile-note";
      note.textContent = u.name
        ? "✓ Wird automatisch im Referenz-Block der Dossiers eingesetzt"
        : "Melde dich per neXt CRM an, um dein Profil automatisch zu übernehmen.";
      info.appendChild(nm);
      info.appendChild(meta);
      info.appendChild(note);

      profWrap.appendChild(av);
      profWrap.appendChild(info);
    }

    // 2. Personal Style Rules
    const pWrap = $("#cfg-personal-rules");
    pWrap.textContent = "";
    const pr = S.boot.personal_rules || { style_rules: [], replacements: [], banned_words: [] };
    let pCount = 0;

    (pr.style_rules || []).forEach((txt, idx) => {
      pCount++;
      pWrap.appendChild(makeRuleRow(txt, () => removePersonal("style_rules", idx)));
    });
    (pr.replacements || []).forEach((rep, idx) => {
      pCount++;
      pWrap.appendChild(makeRuleRow(`«${rep.from}» → «${rep.to}»`, () => removePersonal("replacements", idx)));
    });
    (pr.banned_words || []).forEach((w, idx) => {
      pCount++;
      pWrap.appendChild(makeRuleRow(`Vermeiden: «${w}»`, () => removePersonal("banned_words", idx)));
    });
    if (pCount === 0) {
      const emp = document.createElement("div");
      emp.className = "muted-sm";
      emp.textContent = "Noch keine eigenen Regeln – füge oben deinen bevorzugten Schreibstil hinzu.";
      pWrap.appendChild(emp);
    }

    const adminBadge = $("#cfg-admin-badge");
    adminBadge.textContent = S.boot.can_admin ? "Admin" : "Lesen";
    adminBadge.className = "badge " + (S.boot.can_admin ? "ok" : "neutral");

    // 3. Global Rules Readable Overview
    const gWrap = $("#cfg-global-rules");
    gWrap.textContent = "";
    const gr = S.boot.global_rules || {};
    const styleRules = gr.style_rules || [];
    const bannedWords = gr.banned_words || [];
    const replacements = gr.replacements || [];

    if (styleRules.length) {
      const ul = document.createElement("ul");
      ul.className = "rules-overview-list";
      styleRules.forEach((r) => {
        const li = document.createElement("li");
        li.textContent = r;
        ul.appendChild(li);
      });
      gWrap.appendChild(ul);
    }

    if (bannedWords.length) {
      const det = document.createElement("details");
      det.className = "adv-details";
      const sum = document.createElement("summary");
      sum.textContent = `${bannedWords.length} gesperrte Werbefloskeln anzeigen`;
      const cloud = document.createElement("div");
      cloud.className = "chip-cloud";
      bannedWords.forEach((w) => {
        const sp = document.createElement("span");
        sp.className = "word-chip";
        sp.textContent = w;
        cloud.appendChild(sp);
      });
      det.appendChild(sum);
      det.appendChild(cloud);
      gWrap.appendChild(det);
    }

    if (replacements.length) {
      const rDiv = document.createElement("div");
      rDiv.className = "muted-sm";
      rDiv.style.marginTop = "6px";
      rDiv.textContent = `${replacements.length} Begriffsnorm(en) aktiv.`;
      gWrap.appendChild(rDiv);
    }

    const propSec = $("#cfg-proposals-section");
    propSec.textContent = "";
    const props = S.boot.proposals || [];
    if (props.length) {
      const h = document.createElement("div");
      h.style.cssText = "font-weight:700;margin-bottom:6px;font-size:12px;";
      h.textContent = `Offene Vorschläge (${props.length}):`;
      propSec.appendChild(h);

      props.forEach((p) => {
        const row = document.createElement("div");
        row.className = "rule-row";
        const left = document.createElement("div");
        left.textContent = `[${p.branch || "?"}] ${(p.rule && p.rule.label) || JSON.stringify(p.rule)}`;
        row.appendChild(left);

        if (S.boot.can_admin) {
          const btns = document.createElement("div");
          btns.className = "btn-group";
          const okB = document.createElement("button");
          okB.type = "button";
          okB.className = "btn sm ok";
          okB.textContent = "Übernehmen";
          okB.onclick = async () => {
            const res = await api().handle_proposal(p._file, true);
            if (res.ok) {
              S.boot.global_rules = res.global_rules;
              S.boot.proposals = res.proposals;
              renderLearningSettings();
            }
          };
          const rejB = document.createElement("button");
          rejB.type = "button";
          rejB.className = "btn sm ghost";
          rejB.textContent = "×";
          rejB.onclick = async () => {
            const res = await api().handle_proposal(p._file, false);
            if (res.ok) {
              S.boot.proposals = res.proposals;
              renderLearningSettings();
            }
          };
          btns.appendChild(okB);
          btns.appendChild(rejB);
          row.appendChild(btns);
        }
        propSec.appendChild(row);
      });
    }
  }

  function makeRuleRow(text, onDelete) {
    const row = document.createElement("div");
    row.className = "rule-row";
    const span = document.createElement("span");
    span.textContent = text;
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn sm ghost";
    del.textContent = "×";
    del.onclick = onDelete;
    row.appendChild(span);
    row.appendChild(del);
    return row;
  }

  async function removePersonal(kind, idx) {
    const res = await api().remove_personal_rule(kind, idx);
    if (res.ok) {
      S.boot.personal_rules = res.personal_rules;
      renderLearningSettings();
    }
  }

  // ---------- Event Wiring ----------

  function bindEvents() {
    $$(".step-tab").forEach((b) => { b.onclick = () => goStep(b.dataset.step); });
    $("#btn-settings").onclick = () => { if (S.inSettings) closeSettings(); else openSettings(); };
    $("#btn-close-settings").onclick = closeSettings;
    $("#settings-modal").addEventListener("click", (e) => {
      if (e.target.id === "settings-modal") closeSettings();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        if (!$("#confirm-modal").classList.contains("hidden")) {
          $("#confirm-cancel").click();
        } else if (S.inSettings) {
          closeSettings();
        }
      }
    });

    $$(".subtab").forEach((b) => { b.onclick = () => openSettings(b.dataset.subtab); });
    $$("#auth-seg .seg-btn").forEach((b) => {
      b.onclick = () => syncAuthModeUI(b.dataset.auth);
    });

    $("#btn-mode-preview").onclick = () => setStep2Mode("preview");
    $("#btn-mode-edit").onclick = () => setStep2Mode("edit");

    $("#branch-dropdown").onchange = async (e) => {
      const res = await api().set_active_branch(e.target.value);
      if (res.ok) {
        S.boot.config.active_branch_id = e.target.value;
        S.boot.active_branch = res.active_branch;
        S.templateInfo = res.template_info;
        renderStep1Summary();
        if (S.dossier) renderStep2();
      }
    };

    $("#btn-new-candidate").onclick = async () => {
      await api().reset_session();
      S.files = [];
      S.dossier = null;
      S.photo = null;
      S.filing = null;
      S.pdfItems = [];
      S.learningSuggestions = [];
      S.step2Mode = "preview";
      S.maxVisitedStep = 1;
      $("#interview-notes").value = "";
      $("#s2-docx-filename").value = "";
      $("#s3-pdf-filename").value = "";
      $("#refine-instruction").value = "";
      $("#refine-toast").classList.add("hidden");
      $("#btn-refine-undo").classList.add("hidden");
      $("#s3-result-toast").classList.add("hidden");
      $("#btn-open-word").classList.add("hidden");
      $("#btn-open-folder-s2").classList.add("hidden");
      $("#btn-goto-step3").classList.add("hidden");
      $("#btn-open-pdf").classList.add("hidden");
      $("#btn-open-folder-s3").classList.add("hidden");
      $("#s2-filing-status").textContent = "Bereit";
      $("#s2-filing-status").className = "badge neutral";
      renderFileList();
      goStep(1);
      setFooterStatus("Bereit für den nächsten Kandidaten.");
    };

    $("#btn-pick-files").onclick = async () => {
      showLoading("Prüfe Dateien auf deinem PC…");
      try {
        const res = await api().pick_candidate_files();
        if (res.files) { S.files = res.files; renderFileList(); }
      } finally { hideLoading(); }
    };

    $("#btn-pick-folder").onclick = async () => {
      showLoading("Durchsuche Ordner lokal…");
      try {
        const res = await api().pick_candidate_folder();
        if (res.files) { S.files = res.files; renderFileList(); }
      } finally { hideLoading(); }
    };

    $("#btn-run-analysis").onclick = async () => {
      showAlert("");
      if (!S.files.length && !$("#interview-notes").value.trim()) {
        showAlert("Bitte erst mindestens eine Datei hinzufügen oder eine kurze Notiz eintragen.");
        return;
      }
      showLoading("Erstelle Dossier & prüfe auf frühere Ordner…");
      try {
        const res = await api().run_analysis($("#interview-notes").value);
        if (!res.ok) { showAlert(res.error || "Auswertung fehlgeschlagen."); return; }
        S.dossier = res.dossier;
        S.photo = res.photo;
        S.usePhoto = res.use_photo;
        S.mergeCandidates = res.merge_candidates || [];
        S.selectedMergePath = res.selected_merge_path || "";
        S.templateInfo = res.template_info || S.templateInfo;
        if (res.suggested_docx_name) $("#s2-docx-filename").value = res.suggested_docx_name;
        if (res.suggested_pdf_name) $("#s3-pdf-filename").value = res.suggested_pdf_name;
        $("#btn-refine-undo").classList.add("hidden");
        $("#refine-toast").classList.add("hidden");
        setStep2Mode("preview");
        renderStep2();
        goStep(2);
        setFooterStatus("Dossier erstellt – bitte kurz prüfen.");
      } finally { hideLoading(); }
    };

    $("#btn-toggle-photo").onclick = async () => {
      S.usePhoto = !S.usePhoto;
      await api().set_photo_enabled(S.usePhoto);
      renderStep2();
    };

    $("#btn-custom-photo").onclick = async () => {
      const res = await api().pick_custom_photo();
      if (res.ok) { S.photo = res.photo; S.usePhoto = true; renderStep2(); }
    };

    // KI-Anpassung (Mini-Chat in Schritt 2)
    const applyRefine = async () => {
      const inp = $("#refine-instruction");
      const toast = $("#refine-toast");
      const txt = inp.value.trim();
      if (!txt) return;
      toast.classList.add("hidden");
      showLoading("Passe Dossier mit Gemini 4 an…");
      try {
        const res = await api().refine_dossier(txt, S.dossier);
        if (!res.ok) {
          toast.textContent = "Fehler: " + (res.error || "Anpassung fehlgeschlagen.");
          toast.className = "result-toast error";
          return;
        }
        S.dossier = res.dossier;
        inp.value = "";
        if (res.suggested_docx_name) $("#s2-docx-filename").value = res.suggested_docx_name;
        if (res.suggested_pdf_name) $("#s3-pdf-filename").value = res.suggested_pdf_name;
        $("#btn-refine-undo").classList.toggle("hidden", !res.can_undo);
        renderStep2();
        toast.textContent = "✓ Dossier aktualisiert.";
        toast.className = "result-toast";
        setFooterStatus("Dossier per KI angepasst.");
      } finally { hideLoading(); }
    };
    $("#btn-refine-apply").onclick = applyRefine;
    $("#refine-instruction").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); applyRefine(); }
    });
    $("#btn-refine-undo").onclick = async () => {
      const res = await api().undo_dossier_edit();
      if (res.ok) {
        S.dossier = res.dossier;
        if (res.suggested_docx_name) $("#s2-docx-filename").value = res.suggested_docx_name;
        if (res.suggested_pdf_name) $("#s3-pdf-filename").value = res.suggested_pdf_name;
        $("#btn-refine-undo").classList.toggle("hidden", !res.can_undo);
        renderStep2();
        $("#refine-toast").textContent = "↶ Vorherige Version wiederhergestellt.";
        $("#refine-toast").className = "result-toast";
      }
    };

    $("#btn-create-docx").onclick = async () => {
      showAlert("");
      showLoading("Speichere Ordner & erstelle Word-Dossier…");
      try {
        const customDocx = $("#s2-docx-filename").value.trim();
        const res = await api().generate_folder_and_docx(S.dossier, customDocx);
        if (!res.ok) { showAlert(res.error || "Erstellung fehlgeschlagen."); return; }
        S.filing = res.filing;
        S.pdfItems = res.pdf_items || [];
        if (res.suggested_pdf_name && !$("#s3-pdf-filename").value.trim()) {
          $("#s3-pdf-filename").value = res.suggested_pdf_name;
        }
        if (res.filing.cv_filename) $("#s2-docx-filename").value = res.filing.cv_filename;
        const skippedMsg = (res.filing.skipped_old_dossiers && res.filing.skipped_old_dossiers.length)
          ? ` (${res.filing.skipped_old_dossiers.length} alte Versand-PDFs übersprungen)` : "";
        $("#s2-filing-status").textContent = "✓ Gespeichert";
        $("#s2-filing-status").className = "badge ok";
        $("#s2-filing-details").textContent = "Abgelegt: " + res.filing.cv_path +
          (res.filing.merged_from ? " · Übernommen aus: " + res.filing.merged_from : "") + skippedMsg;
        $("#btn-open-word").classList.remove("hidden");
        $("#btn-open-folder-s2").classList.remove("hidden");
        $("#btn-goto-step3").classList.remove("hidden");
        renderPdfList();
        setFooterStatus("Word-Dossier gespeichert.");
      } finally { hideLoading(); }
    };

    $("#btn-open-word").onclick = () => api().open_docx_in_word();
    $("#btn-open-folder-s2").onclick = () => api().open_target_folder();
    $("#btn-open-folder-s3").onclick = () => api().open_target_folder();
    $("#btn-open-pdf").onclick = () => api().open_last_pdf();

    $("#btn-goto-step3").onclick = async () => {
      const res = await api().refresh_pdf_items_and_check_edits();
      if (res.ok) {
        S.pdfItems = res.pdf_items || [];
        S.learningSuggestions = res.learning_suggestions || [];
        renderPdfList();
        renderLearningSuggestions();
      }
      goStep(3);
    };

    $("#btn-refresh-pdf-list").onclick = async () => {
      const res = await api().refresh_pdf_items_and_check_edits();
      if (res.ok) {
        S.pdfItems = res.pdf_items || [];
        S.learningSuggestions = res.learning_suggestions || [];
        renderPdfList();
        renderLearningSuggestions();
        setFooterStatus("Dateiliste aktualisiert.");
      }
    };

    $("#btn-build-pdf").onclick = async () => {
      showAlert("");
      const chosen = S.pdfItems.filter((i) => i.checked).map((i) => i.path);
      if (!chosen.length) { showAlert("Bitte mindestens ein Dokument anhaken."); return; }
      showLoading("Erstelle fertiges Kunden-PDF…");
      try {
        const customPdf = $("#s3-pdf-filename").value.trim();
        const res = await api().finalize_and_build_pdf(chosen, customPdf);
        const toast = $("#s3-result-toast");
        if (!res.ok) {
          toast.textContent = "Fehler: " + (res.error || "PDF konnte nicht erstellt werden.");
          toast.className = "result-toast error";
          return;
        }
        S.learningSuggestions = res.learning_suggestions || [];
        renderLearningSuggestions();
        const errNote = (res.pdf.skipped_errors && res.pdf.skipped_errors.length)
          ? " · Übersprungen: " + res.pdf.skipped_errors.map((e) => `${e.file} (${e.error})`).join(", ")
          : "";
        toast.textContent = `✓ Fertiges PDF erstellt (${res.pdf.pages} Seiten · ${res.pdf.size_mb} MB): ${res.pdf.output_path}${errNote}`;
        toast.className = errNote ? "result-toast error" : "result-toast";
        $("#btn-open-pdf").classList.remove("hidden");
        $("#btn-open-folder-s3").classList.remove("hidden");
        setFooterStatus("Kunden-PDF fertig.");
      } finally { hideLoading(); }
    };

    // Login screen handlers
    $("#btn-login-start").onclick = () => startCrmLoginFlow(S.boot.config.crm_base_url, "", true);
    $("#btn-login-cancel").onclick = async () => {
      stopCrmPolling();
      $("#login-status-msg").classList.add("hidden");
      await api().cancel_crm_login();
    };
    $("#btn-login-settings").onclick = () => openSettings("vertex");
    const loadIapJson = async () => {
      const res = await api().pick_iap_oauth_json();
      const lErr = $("#login-error-msg");
      const toast = $("#cfg-key-toast");
      if (res.ok && res.state) {
        lErr.classList.add("hidden");
        applyBootState(res.state);
        toast.textContent = "✓ Google OAuth JSON gespeichert – jetzt anmelden.";
        toast.className = "result-toast";
        setFooterStatus("OAuth-JSON geladen.");
      } else if (!res.cancelled) {
        const msg = res.error || "Konnte JSON-Datei nicht lesen.";
        lErr.textContent = msg;
        lErr.classList.remove("hidden");
        toast.textContent = "Fehler: " + msg;
        toast.className = "result-toast error";
      }
    };
    $("#btn-login-load-json").onclick = loadIapJson;
    $("#btn-load-iap-json").onclick = loadIapJson;

    // Settings handlers
    $("#btn-crm-login").onclick = () => {
      const url = $("#cfg-crm-url").value.trim();
      const iapSec = $("#cfg-iap-secret").value.trim() || $("#cfg-iap-secret-adv").value.trim();
      startCrmLoginFlow(url, iapSec, false);
    };

    $("#btn-crm-cancel").onclick = async () => {
      stopCrmPolling();
      await api().cancel_crm_login();
      $("#crm-login-status").textContent = "Abgebrochen.";
    };

    $("#btn-crm-logout").onclick = async () => {
      stopCrmPolling();
      const res = await api().logout_crm();
      if (res.ok && res.state) applyBootState(res.state);
      const toast = $("#cfg-key-toast");
      toast.textContent = "Abgemeldet.";
      toast.className = "result-toast";
    };

    $("#btn-load-sa-json").onclick = async () => {
      const res = await api().pick_service_account_json();
      const toast = $("#cfg-key-toast");
      if (res.ok) {
        await loadInitialState();
        toast.textContent = `✓ Service-Account gespeichert (${res.client_email}).`;
        toast.className = "result-toast";
      } else if (!res.cancelled) {
        toast.textContent = "Fehler: " + (res.error || "Konnte Datei nicht laden.");
        toast.className = "result-toast error";
      }
    };

    $("#btn-save-keys").onclick = async () => {
      const iapSecNew = $("#cfg-iap-secret-adv").value.trim() || $("#cfg-iap-secret").value.trim();
      const payload = {
        region: $("#cfg-region").value,
        vertex_auth_mode: $("#cfg-vertex-auth").value,
        crm_base_url: $("#cfg-crm-url").value.trim(),
        iap_oauth_client_id: $("#cfg-iap-client-id").value.trim(),
        iap_client_secret_new: iapSecNew,
        vertex_project: $("#cfg-vertex-project").value.trim(),
        vertex_model: S.selectedModel,
        pdf_filename_pattern: $("#cfg-pdf-pattern").value.trim(),
        vertex_api_key_new: $("#cfg-vertex-key").value.trim(),
      };
      const res = await api().save_settings(payload);
      const toast = $("#cfg-key-toast");
      if (res.ok) {
        applyBootState(res.state);
        toast.textContent = "✓ Gespeichert.";
        toast.className = "result-toast";
        setFooterStatus("Einstellungen gespeichert.");
      } else {
        toast.textContent = "Fehler: " + (res.error || "Speichern fehlgeschlagen.");
        toast.className = "result-toast error";
      }
    };

    $("#btn-test-ai").onclick = async () => {
      const toast = $("#cfg-key-toast");
      showLoading("Teste Verbindung…");
      try {
        const res = await api().test_connection({
          region: $("#cfg-region").value,
          vertex_project: $("#cfg-vertex-project").value.trim(),
          vertex_model: S.selectedModel,
          vertex_auth_mode: $("#cfg-vertex-auth").value,
          crm_base_url: $("#cfg-crm-url").value.trim(),
        });
        toast.textContent = res.ok ? `✓ ${res.detail}` : `Fehler: ${res.error}`;
        toast.className = res.ok ? "result-toast" : "result-toast error";
      } finally { hideLoading(); }
    };

    $("#btn-probe-models").onclick = async () => {
      const toast = $("#cfg-key-toast");
      showLoading("Prüfe verfügbare Modelle…");
      try {
        const res = await api().probe_models({
          region: $("#cfg-region").value,
          vertex_project: $("#cfg-vertex-project").value.trim(),
          vertex_auth_mode: $("#cfg-vertex-auth").value,
          crm_base_url: $("#cfg-crm-url").value.trim(),
        });
        if (!res.ok) {
          toast.textContent = "Fehler: " + res.error;
          toast.className = "result-toast error";
          return;
        }
        S.modelProbeMap = {};
        (res.models || []).forEach((m) => { S.modelProbeMap[m.id] = m; });
        const badge = $("#cfg-model-probe-badge");
        badge.textContent = `${res.available_count}/${res.models.length} aktiv`;
        badge.className = "badge " + (res.available_count > 0 ? "ok" : "danger");
        renderModelGrid();
        toast.textContent = res.available_count > 0
          ? `✓ ${res.available_count} von ${res.models.length} Modellen erreichbar.`
          : `0 von ${res.models.length} Modellen erreichbar – Details siehe Karten.`;
        toast.className = res.available_count > 0 ? "result-toast" : "result-toast error";
      } finally { hideLoading(); }
    };

    $("#btn-add-branch").onclick = () => {
      S.draftBranches.push({
        id: "filiale_" + Date.now(),
        name: "Neue Filiale",
        base_path: "",
        template_path: "",
        status_available: "01_Verfügbar",
        status_placed: "02_Im Einsatz",
        folder_pattern: "{NACHNAME} {VORNAME} - {BERUF}",
      });
      renderBranchCards();
    };

    $("#btn-save-branches").onclick = async () => {
      const res = await api().save_settings({ branches: S.draftBranches });
      const toast = $("#cfg-branch-toast");
      if (res.ok) {
        applyBootState(res.state);
        toast.textContent = "✓ Filialen gespeichert.";
        toast.className = "result-toast";
      } else {
        toast.textContent = "Fehler: " + res.error;
        toast.className = "result-toast error";
      }
    };

    const addStyle = async () => {
      const inp = $("#new-personal-style");
      const txt = inp.value.trim();
      if (!txt) return;
      const res = await api().save_personal_rule({ kind: "style_rule", text: txt });
      if (res.ok) {
        S.boot.personal_rules = res.personal_rules;
        inp.value = "";
        renderLearningSettings();
      }
    };
    $("#btn-add-personal-style").onclick = addStyle;
    $("#new-personal-style").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); addStyle(); }
    });

    $("#btn-pick-shared-root").onclick = async () => {
      const res = await api().pick_folder_dialog();
      if (res.ok && res.path) $("#cfg-shared-root").value = res.path;
    };

    $("#btn-save-shared-root").onclick = async () => {
      const res = await api().save_settings({ shared_root: $("#cfg-shared-root").value.trim() });
      if (res.ok) {
        applyBootState(res.state);
        setFooterStatus("Update-Ordner gespeichert.");
      }
    };
  }

  window.addEventListener("pywebviewready", async () => {
    bindEvents();
    setupDropzone();
    await loadInitialState();
  });
})();
