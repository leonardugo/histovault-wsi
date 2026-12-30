/* HistoVault WSI — Interactive Pyramidal Tile Viewer & Security Workbench */
(() => {
  "use strict";

  const state = {
    token: sessionStorage.getItem("wsi_token") || null,
    user: null,
    slides: [],
    currentSlide: null,
    annotations: [],
    plugins: [],
    stains: [],
    // Viewport camera in level-0 pixel coordinates
    camX: 0,
    camY: 0,
    zoom: 0.15, // screen pixels per level-0 pixel
    isPanning: false,
    panStartX: 0,
    panStartY: 0,
    camStartX: 0,
    camStartY: 0,
    tool: "pan", // pan | rect | ellipse | poly
    drawStart: null,
    drawCurrent: null,
    polyPoints: [],
    pendingGeom: null,
    activeRoi: null, // {x,y,width,height,level:0}
    // Client-side Image cache for smooth 60fps lazy tile drawing
    tileImages: new Map(),
    tileCountLoaded: 0,
    renderScheduled: false,
    lastOverlay: null, // optional canvas overlay from analysis
  };

  // ── Utilities ──────────────────────────────────────────────────────────
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function toast(msg, kind = "") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $("toast-container").appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  async function api(path, opts = {}) {
    const headers = { ...(opts.headers || {}) };
    if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
    if (opts.json !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }
    const res = await fetch(path, { ...opts, headers });
    if (res.status === 401 && !path.includes("/auth/login")) {
      logout();
      throw new Error("Session expired");
    }
    if (!res.ok) {
      let detail = `${res.status} ${res.statusText}`;
      try { const j = await res.json(); detail = j.detail || detail; } catch {}
      const err = new Error(detail);
      err.status = res.status;
      throw err;
    }
    const ct = res.headers.get("content-type") || "";
    if (ct.includes("application/json")) return res.json();
    return res.text();
  }

  function formatBytes(b) {
    if (b < 1024) return `${b} B`;
    if (b < 1048576) return `${(b / 1024).toFixed(1)} KB`;
    return `${(b / 1048576).toFixed(2)} MB`;
  }

  // ── Authentication ─────────────────────────────────────────────────────
  document.querySelectorAll(".role-preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".role-preset-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $("login-username").value = btn.dataset.user;
      $("login-password").value = btn.dataset.pass;
    });
  });

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("login-error").style.display = "none";
    try {
      const data = await api("/api/auth/login", {
        method: "POST",
        json: { username: $("login-username").value.trim(), password: $("login-password").value },
      });
      state.token = data.access_token;
      state.user = data.user;
      sessionStorage.setItem("wsi_token", state.token);
      await enterApp();
    } catch (err) {
      $("login-error").textContent = err.message;
      $("login-error").style.display = "block";
    }
  });

  async function logout() {
    try { await fetch("/api/auth/logout", { method: "POST" }); } catch {}
    state.token = null;
    state.user = null;
    state.currentSlide = null;
    state.tileImages.clear();
    sessionStorage.removeItem("wsi_token");
    $("app-shell").style.display = "none";
    $("login-screen").style.display = "flex";
  }
  $("btn-logout").addEventListener("click", logout);

  async function enterApp() {
    $("login-screen").style.display = "none";
    $("app-shell").style.display = "flex";
    $("user-name").textContent = state.user.full_name;
    const rb = $("user-role-badge");
    rb.textContent = state.user.role;
    rb.className = "badge " + (state.user.role === "clinician" ? "badge-clinical" : state.user.role === "researcher" ? "badge-anon" : "badge-ok");

    // Disable clinical-only options for researchers
    const impZone = $("imp-zone");
    const synZone = $("syn-zone");
    if (state.user.role === "researcher") {
      impZone.value = "pseudonymized";
      impZone.options[0].disabled = true;
      synZone.value = "pseudonymized";
      synZone.options[0].disabled = true;
    } else {
      impZone.options[0].disabled = false;
      synZone.options[0].disabled = false;
    }

    const [stains, plugins] = await Promise.all([api("/api/processing/stains"), api("/api/analysis/plugins")]);
    state.stains = stains;
    state.plugins = plugins;
    renderProcessingParams();
    renderPluginSelector();

    await loadSlides();
    switchView("viewer");
  }

  // ── Navigation ─────────────────────────────────────────────────────────
  function switchView(name) {
    document.querySelectorAll(".nav-tab").forEach((t) => t.classList.toggle("active", t.dataset.view === name));
    document.querySelectorAll(".view-pane, .view-scroll").forEach((p) => p.classList.remove("active"));
    const target = $(`view-${name}`);
    if (target) target.classList.add("active");
    if (name === "viewer") { resizeCanvas(); scheduleRender(); }
    if (name === "anonymize") loadAnonymizationView();
    if (name === "security") loadSecurityView();
    if (name === "compliance") loadComplianceView();
    if (name === "benchmarks") loadBenchmarksView();
  }
  document.querySelectorAll(".nav-tab").forEach((t) => t.addEventListener("click", () => switchView(t.dataset.view)));

  document.querySelectorAll(".ins-tab").forEach((t) => {
    t.addEventListener("click", () => {
      document.querySelectorAll(".ins-tab").forEach((x) => x.classList.remove("active"));
      document.querySelectorAll(".ins-pane").forEach((x) => x.classList.remove("active"));
      t.classList.add("active");
      $(`ins-${t.dataset.ins}`).classList.add("active");
    });
  });

  // Modals
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => $(btn.dataset.closeModal).classList.remove("open"));
  });
  $("btn-open-import").addEventListener("click", () => $("modal-import").classList.add("open"));
  $("btn-open-synth").addEventListener("click", () => $("modal-synth").classList.add("open"));

  // ── Slides Library ─────────────────────────────────────────────────────
  async function loadSlides(selectId = null) {
    state.slides = await api("/api/slides");
    $("slide-count-label").textContent = String(state.slides.length);
    const list = $("slide-list");
    list.innerHTML = "";
    for (const s of state.slides) {
      const card = document.createElement("div");
      card.className = "slide-card" + (state.currentSlide?.slide_id === s.slide_id ? " active" : "");
      card.dataset.id = s.slide_id;
      const thumbUrl = `/api/slides/${encodeURIComponent(s.slide_id)}/thumbnail.jpg?token=${encodeURIComponent(state.token)}`;
      const zBadge = s.zone === "clinical"
        ? `<span class="badge badge-clinical">CLINICAL PII</span>`
        : `<span class="badge badge-anon">PSEUDONYMIZED</span>`;
      card.innerHTML = `
        <img class="slide-thumb" src="${thumbUrl}" alt="${esc(s.display_name)}" loading="lazy" />
        <div class="slide-meta">
          <div class="slide-name" title="${esc(s.display_name)}">${esc(s.display_name)}</div>
          <div class="slide-sub">${s.width}×${s.height} · ${s.levels}L · ${formatBytes(s.file_size_bytes)}</div>
          ${zBadge}
        </div>
      `;
      card.addEventListener("click", () => openSlide(s.slide_id));
      list.appendChild(card);
    }

    const toOpen = selectId || state.currentSlide?.slide_id || state.slides[0]?.slide_id;
    if (toOpen && state.slides.some((s) => s.slide_id === toOpen)) {
      await openSlide(toOpen);
    }
  }

  async function openSlide(slideId) {
    try {
      const s = await api(`/api/slides/${encodeURIComponent(slideId)}`);
      state.currentSlide = s;
      state.tileImages.clear();
      state.tileCountLoaded = 0;
      state.activeRoi = null;
      state.lastOverlay = null;
      updateRoiBanners();

      document.querySelectorAll(".slide-card").forEach((c) => c.classList.toggle("active", c.dataset.id === slideId));
      $("empty-viewer-msg").style.display = "none";
      $("viewer-hud").style.display = "flex";
      $("scale-bar").style.display = "block";
      $("minimap-box").style.display = "block";
      $("toolbar-slide-title").textContent = s.display_name;
      const tb = $("toolbar-zone-badge");
      tb.textContent = s.zone === "clinical" ? "CLINICAL ZONE (PII)" : "PSEUDONYMIZED";
      tb.className = "badge " + (s.zone === "clinical" ? "badge-clinical" : "badge-anon");

      $("minimap-img").src = `/api/slides/${encodeURIComponent(s.slide_id)}/thumbnail.jpg?token=${encodeURIComponent(state.token)}`;

      fitSlideToViewport();
      await loadAnnotations();
      renderSlideInfo();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ── Pyramidal Tiled HTML5 Canvas Viewer ────────────────────────────────
  const canvas = $("wsi-canvas");
  const ctx = canvas.getContext("2d");
  const wrap = $("canvas-wrap");

  function resizeCanvas() {
    const r = wrap.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.floor(r.width * dpr));
    canvas.height = Math.max(1, Math.floor(r.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  window.addEventListener("resize", () => { resizeCanvas(); scheduleRender(); });

  function fitSlideToViewport() {
    if (!state.currentSlide) return;
    resizeCanvas();
    const r = wrap.getBoundingClientRect();
    const pad = 40;
    const zx = (r.width - pad) / state.currentSlide.width;
    const zy = (r.height - pad) / state.currentSlide.height;
    state.zoom = Math.min(zx, zy);
    state.camX = state.currentSlide.width / 2;
    state.camY = state.currentSlide.height / 2;
    scheduleRender();
  }

  function pickPyramidLevel(zoom) {
    const levels = state.currentSlide?.metadata?.levels_info || [];
    if (!levels.length) return { level: 0, downsample: 1, width: state.currentSlide.width, height: state.currentSlide.height };
    const idealDs = 1 / Math.max(zoom, 1e-4);
    let best = levels[0];
    for (const lv of levels) {
      if (lv.downsample <= idealDs * 1.15) best = lv;
    }
    return best;
  }

  function screenToWorld(sx, sy) {
    const r = wrap.getBoundingClientRect();
    return {
      x: state.camX + (sx - r.width / 2) / state.zoom,
      y: state.camY + (sy - r.height / 2) / state.zoom,
    };
  }

  function worldToScreen(wx, wy) {
    const r = wrap.getBoundingClientRect();
    return {
      x: (wx - state.camX) * state.zoom + r.width / 2,
      y: (wy - state.camY) * state.zoom + r.height / 2,
    };
  }

  function getTileImage(slideId, level, col, row) {
    const key = `${slideId}:${level}:${col}:${row}`;
    if (state.tileImages.has(key)) return state.tileImages.get(key);
    if (state.tileImages.size > 400) {
      const firstKey = state.tileImages.keys().next().value;
      state.tileImages.delete(firstKey);
    }
    const img = new Image();
    img.crossOrigin = "anonymous";
    img._loaded = false;
    img.onload = () => {
      img._loaded = true;
      state.tileCountLoaded++;
      scheduleRender();
    };
    img.onerror = () => { img._failed = true; };
    img.src = `/api/slides/${encodeURIComponent(slideId)}/tile/${level}/${col}/${row}.jpg?token=${encodeURIComponent(state.token)}`;
    state.tileImages.set(key, img);
    return img;
  }

  function scheduleRender() {
    if (state.renderScheduled) return;
    state.renderScheduled = true;
    requestAnimationFrame(() => {
      state.renderScheduled = false;
      renderCanvas();
    });
  }

  function renderCanvas() {
    const s = state.currentSlide;
    const r = wrap.getBoundingClientRect();
    ctx.fillStyle = "#101216";
    ctx.fillRect(0, 0, r.width, r.height);
    if (!s) return;

    const lv = pickPyramidLevel(state.zoom);
    const ts = s.tile_size || 256;
    const worldTile = ts * lv.downsample;

    // Draw slide backing rectangle
    const p0 = worldToScreen(0, 0);
    const p1 = worldToScreen(s.width, s.height);
    ctx.fillStyle = "#f4f1f3";
    ctx.fillRect(p0.x, p0.y, p1.x - p0.x, p1.y - p0.y);

    // Visible world bounds
    const tl = screenToWorld(0, 0);
    const br = screenToWorld(r.width, r.height);
    const col0 = Math.max(0, Math.floor(tl.x / worldTile));
    const col1 = Math.min(Math.ceil(lv.width / ts) - 1, Math.floor(br.x / worldTile));
    const row0 = Math.max(0, Math.floor(tl.y / worldTile));
    const row1 = Math.min(Math.ceil(lv.height / ts) - 1, Math.floor(br.y / worldTile));

    for (let row = row0; row <= row1; row++) {
      for (let col = col0; col <= col1; col++) {
        const img = getTileImage(s.slide_id, lv.level, col, row);
        if (img._loaded) {
          const sx = (col * worldTile - state.camX) * state.zoom + r.width / 2;
          const sy = (row * worldTile - state.camY) * state.zoom + r.height / 2;
          const sw = worldTile * state.zoom;
          ctx.drawImage(img, sx, sy, sw + 0.5, sw + 0.5);
        }
      }
    }

    // Draw saved annotations
    for (const a of state.annotations) {
      drawAnnotationShape(a.geometry_type, a.coordinates, a.name, "#14b8a6", false);
    }

    // Draw active ROI selection highlight
    if (state.activeRoi) {
      drawAnnotationShape("rectangle", state.activeRoi, "Active ROI", "#f59e0b", true);
    }

    // Draw in-progress shape
    if (state.drawStart && state.drawCurrent && (state.tool === "rect" || state.tool === "ellipse")) {
      const x = Math.min(state.drawStart.x, state.drawCurrent.x);
      const y = Math.min(state.drawStart.y, state.drawCurrent.y);
      const w = Math.abs(state.drawCurrent.x - state.drawStart.x);
      const h = Math.abs(state.drawCurrent.y - state.drawStart.y);
      drawAnnotationShape(state.tool === "rect" ? "rectangle" : "ellipse", { x, y, width: w, height: h }, "New ROI", "#38bdf8", true);
    }
    if (state.tool === "poly" && state.polyPoints.length > 0) {
      ctx.save();
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 2;
      ctx.beginPath();
      state.polyPoints.forEach((pt, idx) => {
        const sp = worldToScreen(pt[0], pt[1]);
        if (idx === 0) ctx.moveTo(sp.x, sp.y);
        else ctx.lineTo(sp.x, sp.y);
      });
      ctx.stroke();
      for (const pt of state.polyPoints) {
        const sp = worldToScreen(pt[0], pt[1]);
        ctx.fillStyle = "#38bdf8";
        ctx.beginPath(); ctx.arc(sp.x, sp.y, 4, 0, Math.PI * 2); ctx.fill();
      }
      ctx.restore();
    }

    // Update HUD, Scale bar & Minimap rectangle
    $("hud-level").textContent = String(lv.level);
    $("hud-zoom").textContent = `${state.zoom.toFixed(2)}×`;
    $("hud-tiles").textContent = String(state.tileCountLoaded);
    updateScaleBar(s.mpp_x);
    updateMinimapRect(s, tl, br);
  }

  function drawAnnotationShape(type, coords, label, color, dashed) {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.fillStyle = color === "#f59e0b" ? "rgba(245,158,11,0.09)" : "rgba(20,184,166,0.10)";
    ctx.lineWidth = 2;
    if (dashed) ctx.setLineDash([6, 4]);
    let labelPos = null;
    if (type === "rectangle") {
      const p0 = worldToScreen(coords.x, coords.y);
      const pw = coords.width * state.zoom;
      const ph = coords.height * state.zoom;
      ctx.fillRect(p0.x, p0.y, pw, ph);
      ctx.strokeRect(p0.x, p0.y, pw, ph);
      labelPos = p0;
    } else if (type === "ellipse") {
      const cx = coords.x + coords.width / 2;
      const cy = coords.y + coords.height / 2;
      const c = worldToScreen(cx, cy);
      ctx.beginPath();
      ctx.ellipse(c.x, c.y, Math.max(1, (coords.width / 2) * state.zoom), Math.max(1, (coords.height / 2) * state.zoom), 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
      labelPos = worldToScreen(coords.x, coords.y);
    } else if (type === "polygon" && coords.points?.length >= 2) {
      ctx.beginPath();
      coords.points.forEach((pt, idx) => {
        const sp = worldToScreen(pt[0], pt[1]);
        if (idx === 0) ctx.moveTo(sp.x, sp.y);
        else ctx.lineTo(sp.x, sp.y);
      });
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
      labelPos = worldToScreen(coords.points[0][0], coords.points[0][1]);
    }
    if (labelPos && label) {
      ctx.setLineDash([]);
      ctx.font = "600 10.5px Inter, sans-serif";
      const tw = ctx.measureText(label).width + 10;
      ctx.fillStyle = "rgba(16,18,22,0.82)";
      ctx.fillRect(labelPos.x, labelPos.y - 18, tw, 17);
      ctx.fillStyle = color;
      ctx.fillText(label, labelPos.x + 5, labelPos.y - 6);
    }
    ctx.restore();
  }

  function updateScaleBar(mppX) {
    const targetPx = 110;
    const targetUm = targetPx / Math.max(state.zoom, 1e-4) * mppX;
    const niceSteps = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000];
    let chosen = niceSteps[0];
    for (const st of niceSteps) {
      if (st <= targetUm * 1.4) chosen = st;
    }
    const barPx = Math.max(30, Math.min(200, (chosen / mppX) * state.zoom));
    $("scale-bar-line").style.width = `${Math.round(barPx)}px`;
    $("scale-bar-label").textContent = chosen >= 1000 ? `${chosen / 1000} mm` : `${chosen} µm`;
  }

  function updateMinimapRect(s, tl, br) {
    const box = $("minimap-box");
    const mw = box.clientWidth;
    const mh = box.clientHeight;
    const scale = Math.min(mw / s.width, mh / s.height);
    const ox = (mw - s.width * scale) / 2;
    const oy = (mh - s.height * scale) / 2;
    const x0 = Math.max(0, tl.x);
    const y0 = Math.max(0, tl.y);
    const x1 = Math.min(s.width, br.x);
    const y1 = Math.min(s.height, br.y);
    const rect = $("minimap-rect");
    rect.style.left = `${ox + x0 * scale}px`;
    rect.style.top = `${oy + y0 * scale}px`;
    rect.style.width = `${Math.max(4, (x1 - x0) * scale)}px`;
    rect.style.height = `${Math.max(4, (y1 - y0) * scale)}px`;
  }

  // Minimap click-to-jump
  $("minimap-box").addEventListener("click", (e) => {
    const s = state.currentSlide;
    if (!s) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const scale = Math.min(rect.width / s.width, rect.height / s.height);
    const ox = (rect.width - s.width * scale) / 2;
    const oy = (rect.height - s.height * scale) / 2;
    state.camX = Math.max(0, Math.min(s.width, (e.clientX - rect.left - ox) / scale));
    state.camY = Math.max(0, Math.min(s.height, (e.clientY - rect.top - oy) / scale));
    scheduleRender();
  });

  // Viewer tools
  function setTool(tool) {
    state.tool = tool;
    state.polyPoints = [];
    document.querySelectorAll("[id^='tool-']").forEach((b) => b.classList.remove("active"));
    $(`tool-${tool}`).classList.add("active");
    wrap.classList.toggle("drawing", tool !== "pan");
  }
  ["pan", "rect", "ellipse", "poly"].forEach((t) => $(`tool-${t}`).addEventListener("click", () => setTool(t)));

  $("btn-zoom-in").addEventListener("click", () => { state.zoom = Math.min(4.0, state.zoom * 1.4); scheduleRender(); });
  $("btn-zoom-out").addEventListener("click", () => { state.zoom = Math.max(0.03, state.zoom / 1.4); scheduleRender(); });
  $("btn-zoom-fit").addEventListener("click", fitSlideToViewport);

  wrap.addEventListener("wheel", (e) => {
    if (!state.currentSlide) return;
    e.preventDefault();
    const r = wrap.getBoundingClientRect();
    const mx = e.clientX - r.left;
    const my = e.clientY - r.top;
    const before = screenToWorld(mx, my);
    const factor = e.deltaY < 0 ? 1.22 : 1 / 1.22;
    state.zoom = Math.max(0.03, Math.min(4.0, state.zoom * factor));
    const after = screenToWorld(mx, my);
    state.camX += before.x - after.x;
    state.camY += before.y - after.y;
    scheduleRender();
  }, { passive: false });

  wrap.addEventListener("mousedown", (e) => {
    if (!state.currentSlide || e.target !== canvas) return;
    const r = wrap.getBoundingClientRect();
    const mx = e.clientX - r.left;
    const my = e.clientY - r.top;
    const w = screenToWorld(mx, my);

    if (state.tool === "pan") {
      state.isPanning = true;
      state.panStartX = mx;
      state.panStartY = my;
      state.camStartX = state.camX;
      state.camStartY = state.camY;
      wrap.classList.add("panning");
    } else if (state.tool === "rect" || state.tool === "ellipse") {
      state.drawStart = w;
      state.drawCurrent = w;
    } else if (state.tool === "poly") {
      state.polyPoints.push([Math.round(w.x), Math.round(w.y)]);
      scheduleRender();
    }
  });

  window.addEventListener("mousemove", (e) => {
    if (!state.currentSlide) return;
    const r = wrap.getBoundingClientRect();
    const mx = e.clientX - r.left;
    const my = e.clientY - r.top;
    if (mx >= 0 && my >= 0 && mx <= r.width && my <= r.height) {
      const w = screenToWorld(mx, my);
      $("hud-pos").textContent = `${Math.round(w.x * state.currentSlide.mpp_x)}, ${Math.round(w.y * state.currentSlide.mpp_y)} µm`;
    }
    if (state.isPanning) {
      state.camX = state.camStartX - (mx - state.panStartX) / state.zoom;
      state.camY = state.camStartY - (my - state.panStartY) / state.zoom;
      scheduleRender();
    } else if (state.drawStart) {
      state.drawCurrent = screenToWorld(mx, my);
      scheduleRender();
    }
  });

  window.addEventListener("mouseup", () => {
    if (state.isPanning) {
      state.isPanning = false;
      wrap.classList.remove("panning");
    }
    if (state.drawStart && state.drawCurrent) {
      const x = Math.round(Math.max(0, Math.min(state.drawStart.x, state.drawCurrent.x)));
      const y = Math.round(Math.max(0, Math.min(state.drawStart.y, state.drawCurrent.y)));
      const width = Math.round(Math.abs(state.drawCurrent.x - state.drawStart.x));
      const height = Math.round(Math.abs(state.drawCurrent.y - state.drawStart.y));
      const gtype = state.tool === "rect" ? "rectangle" : "ellipse";
      state.drawStart = null;
      state.drawCurrent = null;
      if (width >= 20 && height >= 20) {
        state.activeRoi = { x, y, width, height, level: 0 };
        updateRoiBanners();
        state.pendingGeom = { geometry_type: gtype, coordinates: { x, y, width, height } };
        $("roi-name").value = `ROI ${state.annotations.length + 1}`;
        $("modal-roi").classList.add("open");
      }
      setTool("pan");
      scheduleRender();
    }
  });

  wrap.addEventListener("dblclick", () => {
    if (state.tool === "poly" && state.polyPoints.length >= 3) {
      const pts = state.polyPoints.slice();
      const xs = pts.map((p) => p[0]);
      const ys = pts.map((p) => p[1]);
      state.activeRoi = {
        x: Math.max(0, Math.min(...xs)),
        y: Math.max(0, Math.min(...ys)),
        width: Math.max(20, Math.max(...xs) - Math.min(...xs)),
        height: Math.max(20, Math.max(...ys) - Math.min(...ys)),
        level: 0,
      };
      updateRoiBanners();
      state.pendingGeom = { geometry_type: "polygon", coordinates: { points: pts } };
      $("roi-name").value = `Polygon ${state.annotations.length + 1}`;
      $("modal-roi").classList.add("open");
      setTool("pan");
      scheduleRender();
    }
  });

  function updateRoiBanners() {
    const html = state.activeRoi
      ? `Target: <strong>ROI (${state.activeRoi.width}×${state.activeRoi.height} px)</strong> <button type="button" class="btn btn-sm" id="clr-roi-btn" style="padding:1px 5px;float:right;" onclick="window._clearActiveRoi()">Clear</button>`
      : `Target: <strong>Current Viewport</strong> (lazy crop)`;
    $("proc-roi-banner").innerHTML = html;
    $("an-roi-banner").innerHTML = html;
  }
  window._clearActiveRoi = () => { state.activeRoi = null; updateRoiBanners(); scheduleRender(); };

  function getTargetRoiForBackend() {
    const s = state.currentSlide;
    if (state.activeRoi) {
      // Scale to an appropriate pyramid level if ROI is huge
      let lvl = 0;
      const levels = s.metadata.levels_info;
      for (const lv of levels) {
        if (Math.max(state.activeRoi.width, state.activeRoi.height) / lv.downsample <= 1024) {
          lvl = lv.level;
          break;
        }
        lvl = lv.level;
      }
      const ds = levels[lvl].downsample;
      return {
        x: Math.max(0, Math.round(state.activeRoi.x / ds)),
        y: Math.max(0, Math.round(state.activeRoi.y / ds)),
        width: Math.max(32, Math.round(state.activeRoi.width / ds)),
        height: Math.max(32, Math.round(state.activeRoi.height / ds)),
        level: lvl,
      };
    }
    const r = wrap.getBoundingClientRect();
    const tl = screenToWorld(0, 0);
    const br = screenToWorld(r.width, r.height);
    const lv = pickPyramidLevel(state.zoom);
    const x0 = Math.max(0, Math.floor(tl.x / lv.downsample));
    const y0 = Math.max(0, Math.floor(tl.y / lv.downsample));
    const x1 = Math.min(lv.width, Math.ceil(br.x / lv.downsample));
    const y1 = Math.min(lv.height, Math.ceil(br.y / lv.downsample));
    return {
      x: x0,
      y: y0,
      width: Math.max(32, Math.min(1024, x1 - x0)),
      height: Math.max(32, Math.min(1024, y1 - y0)),
      level: lv.level,
    };
  }

  // ── Annotations CRUD & Export ──────────────────────────────────────────
  $("form-roi").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.pendingGeom || !state.currentSlide) return;
    try {
      await api(`/api/slides/${encodeURIComponent(state.currentSlide.slide_id)}/annotations`, {
        method: "POST",
        json: {
          name: $("roi-name").value.trim(),
          classification: $("roi-class").value,
          geometry_type: state.pendingGeom.geometry_type,
          coordinates: state.pendingGeom.coordinates,
          notes: $("roi-notes").value.trim(),
        },
      });
      $("modal-roi").classList.remove("open");
      state.pendingGeom = null;
      await loadAnnotations();
      toast("Annotation saved", "ok");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  async function loadAnnotations() {
    if (!state.currentSlide) return;
    state.annotations = await api(`/api/slides/${encodeURIComponent(state.currentSlide.slide_id)}/annotations`);
    const list = $("rois-list");
    if (!state.annotations.length) {
      list.innerHTML = `<p style="font-size:11.5px;color:var(--text-muted);">No ROIs yet. Use the toolbar rectangle, ellipse, or polygon tools to annotate the slide.</p>`;
    } else {
      list.innerHTML = state.annotations.map((a) => `
        <div class="ann-item">
          <div class="ann-item-head">
            <span class="ann-item-name">${esc(a.name)}</span>
            <span class="badge badge-neutral">${esc(a.classification)}</span>
          </div>
          <div class="ann-item-meta">${esc(a.geometry_type)} · ${a.area_um2 ? a.area_um2.toLocaleString() : 0} µm²</div>
          <div class="ann-item-actions">
            <button type="button" class="btn btn-sm" onclick="window._focusAnnotation('${esc(a.id)}')">Focus</button>
            <button type="button" class="btn btn-sm btn-danger" onclick="window._deleteAnnotation('${esc(a.id)}')">Delete</button>
          </div>
        </div>
      `).join("");
    }
    scheduleRender();
  }

  window._focusAnnotation = (id) => {
    const a = state.annotations.find((x) => x.id === id);
    if (!a) return;
    const c = a.coordinates;
    if (a.geometry_type === "polygon") {
      const xs = c.points.map((p) => p[0]);
      const ys = c.points.map((p) => p[1]);
      state.activeRoi = { x: Math.min(...xs), y: Math.min(...ys), width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys), level: 0 };
    } else {
      state.activeRoi = { x: c.x, y: c.y, width: c.width, height: c.height, level: 0 };
    }
    state.camX = state.activeRoi.x + state.activeRoi.width / 2;
    state.camY = state.activeRoi.y + state.activeRoi.height / 2;
    updateRoiBanners();
    scheduleRender();
  };

  window._deleteAnnotation = async (id) => {
    try {
      await api(`/api/annotations/${encodeURIComponent(id)}`, { method: "DELETE" });
      await loadAnnotations();
      toast("Annotation deleted", "ok");
    } catch (err) { toast(err.message, "err"); }
  };

  $("btn-export-geojson").addEventListener("click", async () => {
    if (!state.currentSlide) return;
    try {
      const text = await api(`/api/slides/${encodeURIComponent(state.currentSlide.slide_id)}/annotations/export/geojson`);
      downloadBlob(JSON.stringify(text, null, 2), `${state.currentSlide.slide_id}_annotations.geojson`, "application/geo+json");
      toast("Exported QuPath-compatible GeoJSON", "ok");
    } catch (err) { toast(err.message, "err"); }
  });

  function downloadBlob(content, filename, mime) {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = filename; a.click();
    URL.revokeObjectURL(url);
  }

  // ── Classical Image Processing Panel ───────────────────────────────────
  function renderProcessingParams() {
    const op = $("proc-op").value;
    const container = $("proc-params");
    if (op === "normalize") {
      container.innerHTML = `
        <div class="field"><label for="p-norm-method">Method</label>
          <select id="p-norm-method" class="select">
            <option value="reinhard">Reinhard (CIE Lab matching)</option>
            <option value="macenko">Macenko (OD SVD stain normalization)</option>
            <option value="gray_world">Gray-World White Balance</option>
          </select>
        </div>
        <div class="field"><label for="p-norm-preset">Target Preset (Reinhard)</label>
          <select id="p-norm-preset" class="select">
            <option value="he_standard">Standard H&amp;E</option>
            <option value="masson_balanced">Masson Balanced</option>
            <option value="bright_neutral">Bright Neutral</option>
          </select>
        </div>`;
    } else if (op === "stain_deconvolution") {
      const opts = state.stains.map((s) => `<option value="${esc(s.stain)}">${esc(s.stain)}</option>`).join("");
      container.innerHTML = `
        <div class="field"><label for="p-stain">Stain Matrix (Ruifrok &amp; Johnston)</label><select id="p-stain" class="select">${opts}</select></div>
        <div class="field"><label for="p-ch">Channel</label>
          <select id="p-ch" class="select">
            <option value="0">Channel 0 (Primary / Hematoxylin / Elastin)</option>
            <option value="1">Channel 1 (Secondary / Eosin / DAB / Muscle)</option>
            <option value="2">Channel 2 (Tertiary / Collagen / Residual)</option>
          </select>
        </div>
        <div class="field"><label for="p-mode">Display Mode</label>
          <select id="p-mode" class="select">
            <option value="rgb_reconstructed">Reconstructed RGB Stain</option>
            <option value="intensity">Optical Density Grayscale</option>
          </select>
        </div>`;
    } else if (op === "filter") {
      container.innerHTML = `
        <div class="field"><label for="p-flt-method">Filter</label>
          <select id="p-flt-method" class="select">
            <option value="gaussian">Gaussian Smoothing</option>
            <option value="median">Median Denoising</option>
            <option value="unsharp">Unsharp Mask (Sharpen)</option>
            <option value="sobel">Sobel Edge Magnitude</option>
            <option value="clahe">CLAHE Local Contrast</option>
          </select>
        </div>
        <div class="field"><label for="p-flt-val">Strength (σ / kernel / clip)</label>
          <input id="p-flt-val" class="input" type="number" step="0.1" value="1.5" />
        </div>`;
    } else if (op === "threshold") {
      container.innerHTML = `
        <div class="field"><label for="p-thr-method">Threshold Method</label>
          <select id="p-thr-method" class="select">
            <option value="otsu">Otsu (Automatic Global)</option>
            <option value="adaptive">Adaptive Local</option>
            <option value="yen">Yen</option>
            <option value="triangle">Triangle</option>
            <option value="multi_otsu">Multi-Otsu (3 classes)</option>
            <option value="manual">Manual Global</option>
          </select>
        </div>
        <div class="field"><label for="p-thr-src">Input Channel</label>
          <select id="p-thr-src" class="select">
            <option value="grayscale">Luminance Grayscale</option>
            <option value="saturation">HSV Saturation</option>
            <option value="od_mean">Optical Density Mean</option>
          </select>
        </div>
        <div class="field"><label for="p-thr-morph">Morphology</label>
          <select id="p-thr-morph" class="select">
            <option value="none">None</option>
            <option value="open">Opening (remove speckles)</option>
            <option value="close">Closing (bridge gaps)</option>
            <option value="open_close">Open + Close</option>
            <option value="fill_holes">Fill Holes</option>
          </select>
        </div>
        <div class="field"><label for="p-thr-val">Manual Threshold (0.0–1.0)</label><input id="p-thr-val" class="input" type="number" step="0.02" min="0" max="1" value="0.72" /></div>`;
    }
  }
  $("proc-op").addEventListener("change", renderProcessingParams);

  $("btn-run-process").addEventListener("click", async () => {
    if (!state.currentSlide) return toast("Select a slide first", "err");
    const op = $("proc-op").value;
    let params = {};
    if (op === "normalize") params = { method: $("p-norm-method").value, preset: $("p-norm-preset").value };
    if (op === "stain_deconvolution") params = { stain: $("p-stain").value, channel: Number($("p-ch").value), output_mode: $("p-mode").value };
    if (op === "filter") {
      const m = $("p-flt-method").value;
      const v = Number($("p-flt-val").value);
      params = { method: m, sigma: v, size: Math.round(v) * 2 + 1, amount: v, clip_limit: Math.min(0.15, Math.max(0.01, v / 50)) };
    }
    if (op === "threshold") {
      params = { method: $("p-thr-method").value, source: $("p-thr-src").value, morph: $("p-thr-morph").value, threshold: Number($("p-thr-val").value) };
    }
    $("btn-run-process").disabled = true;
    try {
      const res = await api(`/api/slides/${encodeURIComponent(state.currentSlide.slide_id)}/process`, {
        method: "POST",
        json: { roi: getTargetRoiForBackend(), operation: op, params },
      });
      renderCompareWidget("proc-result-area", res.original_jpeg_b64, res.processed_jpeg_b64, res.execution_ms, res.stats);
      toast(`Processed in ${res.execution_ms} ms`, "ok");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      $("btn-run-process").disabled = false;
    }
  });

  function renderCompareWidget(containerId, origB64, procB64, ms, stats) {
    const kv = Object.entries(stats || {})
      .filter(([, v]) => typeof v !== "object")
      .slice(0, 6)
      .map(([k, v]) => `<div class="kv-card"><span>${esc(k)}</span><strong>${esc(v)}</strong></div>`).join("");
    $(containerId).innerHTML = `
      <div class="result-preview-wrap">
        <div class="compare-stage">
          <img src="data:image/jpeg;base64,${origB64}" alt="Original ROI" />
          <div class="compare-after" id="${containerId}-after" style="clip-path: inset(0 0 0 50%);">
            <img src="data:image/jpeg;base64,${procB64}" alt="Processed ROI" />
          </div>
        </div>
        <div class="compare-labels"><span>Original</span><span>${ms} ms</span><span>Processed</span></div>
      </div>
      <input type="range" class="compare-slider-input" min="0" max="100" value="50"
        oninput="document.getElementById('${containerId}-after').style.clipPath='inset(0 0 0 '+(100-this.value)+'%)'" />
      <div class="kv-grid">${kv}</div>`;
  }

  // ── Automatic Quantitative Analysis Plugins ────────────────────────────
  function renderPluginSelector() {
    const sel = $("an-plugin");
    sel.innerHTML = state.plugins.map((p) => `<option value="${esc(p.name)}">${esc(p.label)}</option>`).join("");
    renderPluginParams();
  }
  function renderPluginParams() {
    const p = state.plugins.find((x) => x.name === $("an-plugin").value);
    if (!p) return;
    $("an-plugin-desc").textContent = p.description;
    $("an-params").innerHTML = p.parameters.map((param) => {
      if (param.type === "select") {
        const opts = param.options.map((o) => `<option value="${esc(o)}" ${o === param.default ? "selected" : ""}>${esc(o)}</option>`).join("");
        return `<div class="field"><label>${esc(param.label)}</label><select class="select" data-an-param="${esc(param.name)}">${opts}</select></div>`;
      }
      return `<div class="field"><label>${esc(param.label)}</label><input class="input" type="number" data-an-param="${esc(param.name)}" value="${param.default}" step="${param.step || 1}" min="${param.min ?? ""}" max="${param.max ?? ""}" /></div>`;
    }).join("");
  }
  $("an-plugin").addEventListener("change", renderPluginParams);

  $("btn-run-analysis").addEventListener("click", async () => {
    if (!state.currentSlide) return toast("Select a slide first", "err");
    const params = {};
    document.querySelectorAll("[data-an-param]").forEach((el) => {
      params[el.dataset.anParam] = el.tagName === "INPUT" ? Number(el.value) : el.value;
    });
    $("btn-run-analysis").disabled = true;
    try {
      const res = await api(`/api/slides/${encodeURIComponent(state.currentSlide.slide_id)}/analyze`, {
        method: "POST",
        json: { roi: getTargetRoiForBackend(), plugin_name: $("an-plugin").value, params },
      });
      const metrics = res.metrics || {};
      const kv = Object.entries(metrics)
        .filter(([, v]) => !Array.isArray(v))
        .map(([k, v]) => `<div class="kv-card"><span>${esc(k.replaceAll("_", " "))}</span><strong>${esc(v)}</strong></div>`).join("");
      let histSvg = "";
      if (Array.isArray(metrics.orientation_histogram_12bin)) {
        const bars = metrics.orientation_histogram_12bin.map((v, i) => {
          const h = Math.round(v * 220);
          return `<rect x="${i * 22 + 8}" y="${62 - Math.min(54, h)}" width="16" height="${Math.max(2, Math.min(54, h))}" rx="2" fill="#14b8a6" />`;
        }).join("");
        histSvg = `<div style="margin-top:8px;"><div class="section-label">Orientation Distribution (0°–180°)</div><svg class="chart-svg" viewBox="0 0 280 72">${bars}</svg></div>`;
      }
      $("an-result-area").innerHTML = `
        <div class="result-preview-wrap">
          <img src="data:image/jpeg;base64,${res.overlay_jpeg_b64}" style="width:100%;display:block;" alt="Analysis overlay" />
          <div class="compare-labels"><span>${esc(res.job_id)}</span><span>${res.execution_ms} ms</span></div>
        </div>
        <div class="kv-grid">${kv}</div>
        ${histSvg}
        <p style="font-size:10.5px;color:var(--text-muted);margin:8px 0 0;">${esc(res.notes)}</p>`;
      toast(`Extracted metrics (${res.job_id})`, "ok");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      $("btn-run-analysis").disabled = false;
    }
  });

  $("btn-export-csv").addEventListener("click", async () => {
    try {
      const csvText = await api("/api/analysis/jobs/export/csv");
      downloadBlob(csvText, "wsi_analysis_results.csv", "text/csv");
      toast("Exported analysis CSV", "ok");
    } catch (err) { toast(err.message, "err"); }
  });

  // ── Slide Info & Label/Macro ───────────────────────────────────────────
  function renderSlideInfo() {
    const s = state.currentSlide;
    if (!s) return;
    const isClinician = state.user.role === "clinician";
    const lvRows = (s.metadata.levels_info || []).map((l) => `<tr><td>${l.level}</td><td><code>${l.width}×${l.height}</code></td><td>${l.downsample.toFixed(1)}×</td></tr>`).join("");
    let assocHtml = "";
    if (isClinician && (s.has_label || s.has_macro)) {
      if (s.has_label) {
        assocHtml += `<div class="section-label" style="margin-top:10px;">Associated Slide Label (Clinical PII)</div>
          <div class="assoc-img-box"><img src="/api/slides/${encodeURIComponent(s.slide_id)}/associated/label.jpg?token=${encodeURIComponent(state.token)}" alt="Slide label" /></div>`;
      }
      if (s.has_macro) {
        assocHtml += `<div class="section-label" style="margin-top:10px;">Associated Macro Image</div>
          <div class="assoc-img-box"><img src="/api/slides/${encodeURIComponent(s.slide_id)}/associated/macro.jpg?token=${encodeURIComponent(state.token)}" alt="Macro slide image" /></div>`;
      }
    } else if (!s.has_label && !s.has_macro) {
      assocHtml = `<div class="callout ok" style="margin-top:10px;font-size:11px;">Label &amp; macro IFDs absent / stripped by anonymization pipeline.</div>`;
    } else {
      assocHtml = `<div class="callout warn" style="margin-top:10px;font-size:11px;">Label &amp; macro access restricted to clinicians (HDS boundary).</div>`;
    }

    $("slide-info-content").innerHTML = `
      <div class="section-block">
        <div class="section-label">Slide Summary</div>
        <div class="kv-grid">
          <div class="kv-card"><span>Slide ID</span><strong style="font-size:11px;">${esc(s.slide_id)}</strong></div>
          <div class="kv-card"><span>Zone</span><strong style="font-size:11px;">${esc(s.zone)}</strong></div>
          <div class="kv-card"><span>Stain</span><strong style="font-size:11px;">${esc(s.stain)}</strong></div>
          <div class="kv-card"><span>Pixel Size</span><strong style="font-size:11px;">${s.mpp_x} µm/px</strong></div>
        </div>
        ${s.pseudonym_key ? `<div style="margin-top:8px;"><div class="section-label">Pseudonym Key</div><div class="mono-box">${esc(s.pseudonym_key)}</div></div>` : ""}
        <div style="margin-top:8px;"><div class="section-label">Encryption (At Rest)</div><div class="mono-box">AES-256-GCM · ${esc(s.kms_key_id || "none")}</div></div>
        <div style="margin-top:8px;"><div class="section-label">SHA-256 Integrity</div><div class="mono-box">${esc(s.sha256)}</div></div>
      </div>
      <div class="section-block">
        <div class="section-label">Pyramid Levels (${esc(s.metadata.backend)})</div>
        <table class="data-table"><thead><tr><th>Lvl</th><th>Dimensions</th><th>Scale</th></tr></thead><tbody>${lvRows}</tbody></table>
      </div>
      ${assocHtml}`;
  }

  // ── Import & Synthetic Generation ──────────────────────────────────────
  $("form-import").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData();
    fd.append("file", $("imp-file").files[0]);
    fd.append("display_name", $("imp-name").value.trim());
    fd.append("stain", $("imp-stain").value);
    fd.append("organ", $("imp-organ").value.trim());
    fd.append("zone", $("imp-zone").value);
    fd.append("mpp_x", $("imp-mpp").value);
    fd.append("mpp_y", $("imp-mpp").value);
    try {
      const res = await api("/api/slides/import", { method: "POST", body: fd });
      $("modal-import").classList.remove("open");
      toast(`Imported & encrypted ${res.slide.slide_id}`, "ok");
      await loadSlides(res.slide.slide_id);
    } catch (err) { toast(err.message, "err"); }
  });

  $("form-synth").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button[type='submit']");
    btn.disabled = true;
    btn.textContent = "Generating...";
    try {
      const s = await api("/api/slides/generate-synthetic", {
        method: "POST",
        json: { kind: $("syn-kind").value, size: Number($("syn-size").value), zone: $("syn-zone").value, case_id: $("syn-case").value.trim() },
      });
      $("modal-synth").classList.remove("open");
      toast(`Generated pyramidal WSI ${s.slide_id}`, "ok");
      await loadSlides(s.slide_id);
    } catch (err) { toast(err.message, "err"); }
    finally { btn.disabled = false; btn.textContent = "Generate Pyramid"; }
  });

  // ── View 2: Anonymization & Vault ──────────────────────────────────────
  async function loadAnonymizationView() {
    const isClinician = state.user.role === "clinician";
    $("anon-access-notice").innerHTML = isClinician
      ? `<div class="callout ok"><strong>CHU Clinical Access Active:</strong> You can inspect patient metadata, delete slide label/macro IFDs, and view the encrypted re-identification key vault.</div>`
      : `<div class="callout warn"><strong>Research / Admin Perimeter Enforced:</strong> Clinical-zone slides and the re-identification key table are strictly blocked (HTTP 403 + audited DENY) outside the clinician role.</div>`;

    const slides = await api("/api/slides");
    const clinical = slides.filter((s) => s.zone === "clinical");
    $("anon-slides-tbody").innerHTML = clinical.length
      ? clinical.map((s) => `
        <tr>
          <td><code>${esc(s.slide_id)}</code></td>
          <td>${esc(s.organ)} · ${esc(s.stain)}</td>
          <td><code>${s.width}×${s.height}</code></td>
          <td>${s.has_label ? '<span class="badge badge-clinical">LABEL</span>' : ''} ${s.has_macro ? '<span class="badge badge-clinical">MACRO</span>' : ''}</td>
          <td><span class="badge badge-danger">IDENTIFIABLE</span></td>
          <td style="display:flex;gap:6px;">
            <button class="btn btn-sm" onclick="window._auditSlidePII('${esc(s.slide_id)}')">Inspect PII</button>
            <button class="btn btn-sm btn-primary" onclick="window._anonymizeSlide('${esc(s.slide_id)}')">Anonymize →</button>
          </td>
        </tr>`).join("")
      : `<tr><td colspan="6" style="text-align:center;padding:18px;color:var(--text-muted);">${isClinician ? "No clinical slides found." : "Hidden from non-clinician role (HDS boundary enforced)."}</td></tr>`;

    if (isClinician) {
      const vault = await api("/api/vault/reidentification");
      $("vault-table-wrap").innerHTML = vault.length
        ? `<table class="data-table"><thead><tr><th>Pseudonym Key</th><th>Original Case ID (Decrypted)</th><th>Clinical → Anon ID</th><th>Scrubbed Tags / IFDs</th><th>KMS Key</th></tr></thead><tbody>${vault.map((v) => `
            <tr>
              <td><code>${esc(v.pseudonym_key)}</code></td>
              <td><strong style="color:#fcd34d;">${esc(v.original_case_id)}</strong></td>
              <td><code>${esc(v.original_slide_id)}</code> → <code>${esc(v.pseudonym_slide_id)}</code></td>
              <td>${v.scrubbed_tags_count} tags, ${v.removed_ifds.length} IFDs removed</td>
              <td><code>${esc(v.encryption_key_id)}</code></td>
            </tr>`).join("")}</tbody></table>`
        : `<p style="color:var(--text-muted);">Vault empty.</p>`;
    } else {
      try {
        await api("/api/vault/reidentification");
      } catch (err) {
        $("vault-table-wrap").innerHTML = `<div class="callout danger"><strong>Access Denied (${err.status || 403}):</strong> ${esc(err.message)} — Event recorded in tamper-evident audit log.</div>`;
      }
    }
  }
  $("btn-refresh-anon").addEventListener("click", loadAnonymizationView);

  window._auditSlidePII = async (id) => {
    try {
      const r = await api(`/api/slides/${encodeURIComponent(id)}/pii-audit`);
      $("anon-report-box").innerHTML = `
        <div class="callout warn">
          <strong>PII Audit for <code>${esc(id)}</code>:</strong> ${r.pii_tag_findings.length} metadata tag findings, ${r.associated_ifds.length} associated label/macro IFDs detected.
          <pre class="code-block">${esc(JSON.stringify(r, null, 2))}</pre>
        </div>`;
    } catch (err) { toast(err.message, "err"); }
  };

  window._anonymizeSlide = async (id) => {
    try {
      toast(`Anonymizing ${id} (streaming tiles)...`);
      const r = await api(`/api/slides/${encodeURIComponent(id)}/anonymize`, { method: "POST" });
      $("anon-report-box").innerHTML = `
        <div class="callout ok">
          <strong>Anonymization Complete:</strong> Created <code>${esc(r.new_slide.slide_id)}</code> (Pseudonym <code>${esc(r.pseudonym_key)}</code>).
          Scrubbed <strong>${r.scrubbed_tags_count}</strong> tags and deleted <strong>${r.removed_ifds.length}</strong> associated IFDs.
          Residual PII detected in output: <strong>${r.audit_after.pii_detected ? "YES" : "ZERO (Verified Clean)"}</strong>.
        </div>`;
      await loadSlides();
      await loadAnonymizationView();
      toast(`Pseudonymized → ${r.new_slide.slide_id}`, "ok");
    } catch (err) { toast(err.message, "err"); }
  };

  // ── View 3: Security, KMS & Audit Log ──────────────────────────────────
  async function loadSecurityView() {
    const comp = await api("/api/compliance/overview");
    $("security-stats-row").innerHTML = `
      <div class="stat-tile"><label>Audit Entries</label><strong>${comp.audit_entries}</strong><small>${comp.audit_chain_valid ? "SHA-256 chain intact" : "TAMPERED"}</small></div>
      <div class="stat-tile"><label>Encrypted Vault Blobs</label><strong>${comp.encrypted_vault_blobs}</strong><small>AES-256-GCM chunked</small></div>
      <div class="stat-tile"><label>Active Master KEK</label><strong style="font-size:12px;">${esc(comp.active_kms_key)}</strong><small>Envelope encryption</small></div>
      <div class="stat-tile"><label>Transport Security</label><strong style="font-size:14px;">TLS 1.2+ / 1.3</strong><small>Scripts + Nginx proxy</small></div>`;

    const canAudit = state.user.permissions.includes("audit:read");
    $("btn-verify-chain").style.display = canAudit ? "inline-flex" : "none";
    $("btn-rotate-kms").style.display = state.user.permissions.includes("kms:manage") ? "inline-flex" : "none";

    if (canAudit) {
      const [kmsData, users] = await Promise.all([api("/api/kms/keys"), api("/api/admin/users")]);
      $("kms-keys-wrap").innerHTML = `<table class="data-table"><thead><tr><th>Key ID</th><th>Algorithm</th><th>Status</th></tr></thead><tbody>${kmsData.keys.map((k) => `<tr><td><code>${esc(k.key_id)}</code></td><td>${esc(k.algorithm)}</td><td><span class="badge ${k.status === "active" ? "badge-ok" : "badge-neutral"}">${esc(k.status)}</span></td></tr>`).join("")}</tbody></table>`;
      $("users-wrap").innerHTML = `<table class="data-table"><thead><tr><th>Username</th><th>Full Name</th><th>Role</th></tr></thead><tbody>${users.map((u) => `<tr><td><code>${esc(u.username)}</code></td><td>${esc(u.full_name)}</td><td><span class="badge ${u.role === "clinician" ? "badge-clinical" : u.role === "researcher" ? "badge-anon" : "badge-ok"}">${esc(u.role)}</span></td></tr>`).join("")}</tbody></table>`;
      await loadAuditRows();
    } else {
      $("kms-keys-wrap").innerHTML = `<div class="callout warn">Admin role required to inspect KMS key ring.</div>`;
      $("users-wrap").innerHTML = `<div class="callout warn">Admin role required to manage RBAC accounts.</div>`;
      $("audit-tbody").innerHTML = `<tr><td colspan="7" style="text-align:center;padding:18px;color:var(--text-muted);">Sign in as <code>admin</code> to inspect the tamper-evident audit trail.</td></tr>`;
    }
  }

  async function loadAuditRows() {
    const q = new URLSearchParams({ limit: "120" });
    if ($("audit-filter-action").value.trim()) q.set("action", $("audit-filter-action").value.trim());
    if ($("audit-filter-outcome").value) q.set("outcome", $("audit-filter-outcome").value);
    const rows = await api(`/api/audit?${q}`);
    $("audit-tbody").innerHTML = rows.map((r) => `
      <tr>
        <td><code>${r.seq}</code></td>
        <td><code>${esc(r.timestamp.replace("T", " ").slice(0, 19))}</code></td>
        <td><strong>${esc(r.actor)}</strong> <span class="badge badge-neutral">${esc(r.role)}</span></td>
        <td><code>${esc(r.action)}</code></td>
        <td><code>${esc(r.resource_id || r.resource_type)}</code></td>
        <td><span class="badge ${r.outcome === "ALLOW" ? "badge-ok" : "badge-danger"}">${esc(r.outcome)}</span></td>
        <td><code>${esc(r.entry_hash.slice(0, 14))}…</code></td>
      </tr>`).join("");
  }
  $("btn-audit-filter").addEventListener("click", loadAuditRows);

  $("btn-verify-chain").addEventListener("click", async () => {
    try {
      const r = await api("/api/audit/verify");
      $("audit-verify-banner").innerHTML = r.valid
        ? `<div class="callout ok"><strong>Audit Chain Verified:</strong> All <strong>${r.checked_entries}</strong> entries intact. Head hash: <code>${esc(r.head_hash)}</code></div>`
        : `<div class="callout danger"><strong>Tampering Detected!</strong> Broken at seq #${r.broken_at_seq}: ${esc(r.reason)}</div>`;
      toast(r.valid ? "Audit chain intact" : "Audit chain broken!", r.valid ? "ok" : "err");
    } catch (err) { toast(err.message, "err"); }
  });

  $("btn-rotate-kms").addEventListener("click", async () => {
    try {
      const r = await api("/api/kms/rotate", { method: "POST" });
      toast(`Rotated master KEK → ${r.new_active_key_id}`, "ok");
      await loadSecurityView();
    } catch (err) { toast(err.message, "err"); }
  });

  // ── View 4: Compliance ─────────────────────────────────────────────────
  async function loadComplianceView() {
    const comp = await api("/api/compliance/overview");
    const statusBadge = (v) => {
      if (v.startsWith("ALLOWED")) return `<span class="badge badge-ok">${esc(v)}</span>`;
      if (v.startsWith("CONDITIONAL")) return `<span class="badge badge-clinical">${esc(v)}</span>`;
      return `<span class="badge badge-danger">${esc(v)}</span>`;
    };
    $("placement-matrix-tbody").innerHTML = comp.data_placement_matrix.map((row) => `
      <tr>
        <td><strong>${esc(row.data_class)}</strong></td>
        <td>${statusBadge(row.chu_hds)}</td>
        <td>${statusBadge(row.ccub_mesobfc)}</td>
        <td>${statusBadge(row.commercial_hds)}</td>
        <td>${esc(row.note)}</td>
      </tr>`).join("");
    $("hds-activities-tbody").innerHTML = comp.hds_activities.map((a) => `
      <tr>
        <td><code>${a.id}</code></td>
        <td><strong>${esc(a.activity)}</strong></td>
        <td>${esc(a.host_responsibility)}</td>
        <td><span class="badge badge-ok">${esc(a.status)}</span></td>
      </tr>`).join("");
  }

  // ── View 5: Benchmarks & HPC ───────────────────────────────────────────
  async function loadBenchmarksView() {
    const data = await api("/api/benchmarks");
    if (!data.available || !data.runs?.length) {
      $("benchmark-summary-stats").innerHTML = `<div class="callout warn">Benchmark results not generated yet. Run <code>python3 benchmarks/run_benchmark.py</code> to populate real measurements.</div>`;
      return;
    }
    const largest = data.runs[data.runs.length - 1];
    $("benchmark-summary-stats").innerHTML = `
      <div class="stat-tile"><label>Largest Tested Pyramid</label><strong>${largest.size}×${largest.size}</strong><small>${formatBytes(largest.file_size_bytes)} on disk</small></div>
      <div class="stat-tile"><label>Memory Reduction</label><strong>${largest.memory_savings_factor.toFixed(1)}×</strong><small>Lazy vs. naive full-load</small></div>
      <div class="stat-tile"><label>Tile Latency (p50)</label><strong>${largest.tile_latency_p50_ms.toFixed(2)} ms</strong><small>Byte-offset JPEG decode</small></div>
      <div class="stat-tile"><label>Read Throughput</label><strong>${largest.throughput_mpix_s.toFixed(1)} MP/s</strong><small>Cold random 256×256 tiles</small></div>`;

    $("bench-tbody").innerHTML = data.runs.map((r) => `
      <tr>
        <td><code>${r.size}×${r.size}</code></td>
        <td>${formatBytes(r.file_size_bytes)}</td>
        <td>${r.levels}</td>
        <td>${r.lazy_open_ms.toFixed(2)} ms</td>
        <td>${r.tile_latency_p50_ms.toFixed(2)} / ${r.tile_latency_p95_ms.toFixed(2)} ms</td>
        <td>${r.throughput_mpix_s.toFixed(1)} MPix/s</td>
        <td><strong style="color:#86efac;">${r.lazy_peak_mb.toFixed(2)} MB</strong></td>
        <td><strong style="color:#fca5a5;">${r.naive_estimated_mb.toFixed(1)} MB</strong></td>
      </tr>`).join("");

    // SVG Bar Chart: Memory (Lazy vs Naive)
    const maxMem = Math.max(...data.runs.map((r) => r.naive_estimated_mb), 1);
    const memBars = data.runs.map((r, i) => {
      const gx = 55 + i * 95;
      const nh = Math.max(4, (r.naive_estimated_mb / maxMem) * 125);
      const lh = Math.max(3, (r.lazy_peak_mb / maxMem) * 125);
      return `
        <rect x="${gx}" y="${150 - nh}" width="26" height="${nh}" rx="3" fill="#ef4444" fill-opacity="0.75"/>
        <rect x="${gx + 30}" y="${150 - lh}" width="26" height="${lh}" rx="3" fill="#14b8a6"/>
        <text x="${gx + 28}" y="168" text-anchor="middle" fill="#a1abbd" font-size="10">${r.size}²</text>
        <text x="${gx + 13}" y="${145 - nh}" text-anchor="middle" fill="#fca5a5" font-size="9">${r.naive_estimated_mb.toFixed(0)}</text>
        <text x="${gx + 43}" y="${145 - lh}" text-anchor="middle" fill="#5eead4" font-size="9">${r.lazy_peak_mb.toFixed(1)}</text>`;
    }).join("");

    // SVG Bar Chart: Tile Latency p50 vs p95
    const maxLat = Math.max(...data.runs.map((r) => r.tile_latency_p95_ms), 1);
    const latBars = data.runs.map((r, i) => {
      const gx = 55 + i * 95;
      const h95 = Math.max(4, (r.tile_latency_p95_ms / maxLat) * 125);
      const h50 = Math.max(3, (r.tile_latency_p50_ms / maxLat) * 125);
      return `
        <rect x="${gx}" y="${150 - h95}" width="26" height="${h95}" rx="3" fill="#f59e0b" fill-opacity="0.75"/>
        <rect x="${gx + 30}" y="${150 - h50}" width="26" height="${h50}" rx="3" fill="#38bdf8"/>
        <text x="${gx + 28}" y="168" text-anchor="middle" fill="#a1abbd" font-size="10">${r.size}²</text>
        <text x="${gx + 13}" y="${145 - h95}" text-anchor="middle" fill="#fcd34d" font-size="9">${r.tile_latency_p95_ms.toFixed(1)}</text>
        <text x="${gx + 43}" y="${145 - h50}" text-anchor="middle" fill="#7dd3fc" font-size="9">${r.tile_latency_p50_ms.toFixed(1)}</text>`;
    }).join("");

    $("benchmark-charts").innerHTML = `
      <div class="panel-card">
        <h3>Peak Memory: Lazy Tile Reader vs. Naive Full-Image Load (MB)</h3>
        <svg class="chart-svg" viewBox="0 0 460 185">${memBars}
          <rect x="290" y="10" width="10" height="10" rx="2" fill="#ef4444"/><text x="305" y="19" fill="#a1abbd" font-size="10">Naive full load</text>
          <rect x="382" y="10" width="10" height="10" rx="2" fill="#14b8a6"/><text x="397" y="19" fill="#a1abbd" font-size="10">Lazy tile</text>
        </svg>
      </div>
      <div class="panel-card">
        <h3>Random Cold Tile Latency: p50 vs. p95 (ms)</h3>
        <svg class="chart-svg" viewBox="0 0 460 185">${latBars}
          <rect x="315" y="10" width="10" height="10" rx="2" fill="#f59e0b"/><text x="330" y="19" fill="#a1abbd" font-size="10">p95 ms</text>
          <rect x="382" y="10" width="10" height="10" rx="2" fill="#38bdf8"/><text x="397" y="19" fill="#a1abbd" font-size="10">p50 ms</text>
        </svg>
      </div>`;

    populateBatchChecklists();
  }

  function populateBatchChecklists() {
    const sBox = $("batch-slides-checklist");
    const pBox = $("batch-plugins-checklist");
    if (!sBox || !pBox) return;
    sBox.innerHTML = state.slides.map((s) => `
      <label style="display:flex;align-items:center;gap:7px;font-size:11.5px;cursor:pointer;">
        <input type="checkbox" class="batch-slide-cb" value="${esc(s.slide_id)}" ${s.zone === "pseudonymized" ? "checked" : ""} />
        <code>${esc(s.slide_id)}</code> <span style="color:var(--text-muted);">${esc(s.stain)}</span>
        <span class="badge ${s.zone === "clinical" ? "badge-clinical" : "badge-anon"}" style="margin-left:auto;">${esc(s.zone)}</span>
      </label>`).join("");
    pBox.innerHTML = state.plugins.map((p, idx) => `
      <label style="display:flex;align-items:center;gap:7px;font-size:11.5px;cursor:pointer;">
        <input type="checkbox" class="batch-plugin-cb" value="${esc(p.name)}" ${idx < 3 ? "checked" : ""} />
        <strong>${esc(p.label)}</strong>
      </label>`).join("");
  }

  $("btn-batch-run")?.addEventListener("click", async () => {
    const slideIds = Array.from(document.querySelectorAll(".batch-slide-cb:checked")).map((el) => el.value);
    const plugins = Array.from(document.querySelectorAll(".batch-plugin-cb:checked")).map((el) => el.value);
    if (!slideIds.length || !plugins.length) return toast("Select at least one slide and one plugin", "err");
    const btn = $("btn-batch-run");
    btn.disabled = true;
    btn.textContent = "Running Batch...";
    try {
      const res = await api("/api/analysis/batch", {
        method: "POST",
        json: { slide_ids: slideIds, plugins, level: 1, roi_size: 1024 },
      });
      $("batch-results-area").innerHTML = `
        <div class="callout ok"><strong>Batch Complete (<code>${esc(res.batch_id)}</code>):</strong> ${res.completed_jobs} jobs executed, ${res.skipped.length} skipped.</div>
        <div style="overflow-x:auto;"><table class="data-table"><thead><tr><th>Job</th><th>Slide</th><th>Plugin</th><th>Time (ms)</th><th>Key Metrics</th></tr></thead><tbody>${res.results.map((r) => `
          <tr>
            <td><code>${esc(r.job_id)}</code></td>
            <td><code>${esc(r.slide_id)}</code> <span class="badge badge-neutral">${esc(r.stain)}</span></td>
            <td><code>${esc(r.plugin)}</code></td>
            <td>${r.execution_ms} ms</td>
            <td><code>${esc(JSON.stringify(r.metrics))}</code></td>
          </tr>`).join("")}</tbody></table></div>`;
      toast(`Cohort batch complete (${res.completed_jobs} jobs)`, "ok");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "Run Cohort Batch";
    }
  });

  $("btn-batch-csv")?.addEventListener("click", async () => {
    try {
      const csvText = await api("/api/analysis/jobs/export/csv");
      downloadBlob(csvText, "wsi_cohort_batch_results.csv", "text/csv");
      toast("Exported cohort CSV", "ok");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // ── Session bootstrap ──────────────────────────────────────────────────
  (async () => {
    if (state.token) {
      try {
        state.user = await api("/api/auth/me");
        await enterApp();
      } catch {
        logout();
      }
    }
  })();
})();
