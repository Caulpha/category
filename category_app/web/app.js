(() => {
  "use strict";

  const main = document.getElementById("main");
  const searchForm = document.getElementById("search-form");
  const searchInput = document.getElementById("search-input");
  const navLinks = Array.from(document.querySelectorAll("[data-nav]"));
  const adminNav = document.getElementById("admin-nav");
  const accountSlot = document.getElementById("account-slot");
  const footerMode = document.getElementById("footer-mode");
  const progressBar = document.getElementById("reading-progress");
  const progressFill = progressBar ? progressBar.querySelector("span") : null;
  const frameMeasures = new Set();
  let frameCleanups = [];
  let renderSequence = 0;
  let progressFrame = 0;
  let adminFlash = null;
  let editorState = null;
  const auth = {
    loaded: false,
    setupRequired: false,
    viewer: null,
  };

  const ESCAPES = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  };

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ESCAPES[char]);
  }

  async function api(path, params, options = {}) {
    let url = path;
    if (params) {
      const query = new URLSearchParams(params).toString();
      if (query) url += `?${query}`;
    }
    const request = {
      method: options.method || "GET",
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    };
    if (options.body !== undefined) {
      request.headers["Content-Type"] = "application/json";
      request.body = JSON.stringify(options.body);
    }
    let response;
    try {
      response = await fetch(url, request);
    } catch (error) {
      throw new Error("无法连接服务，请确认 Category 阅读服务正在运行。");
    }
    let data = {};
    try {
      data = await response.json();
    } catch (error) {
      data = {};
    }
    if (!response.ok) {
      const failure = new Error(data.error || `请求失败（${response.status}）`);
      failure.status = response.status;
      throw failure;
    }
    return data;
  }

  function setMain(html) {
    main.innerHTML = html;
  }

  function setTitle(title) {
    document.title = title ? `${title} · Category Reader` : "Category Reader";
  }

  function setNav(name) {
    for (const link of navLinks) {
      if (link.dataset.nav === name) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
  }

  function accountName(viewer) {
    return String(viewer.display_name || viewer.username || "");
  }

  function showAccountError(message) {
    if (!accountSlot) return;
    const note = document.createElement("span");
    note.className = "account-error";
    note.setAttribute("role", "alert");
    note.textContent = message;
    accountSlot.appendChild(note);
    window.setTimeout(() => note.remove(), 5000);
  }

  async function ensureAuth() {
    if (!auth.loaded) {
      const data = await api("/api/auth/status");
      auth.setupRequired = Boolean(data.setup_required);
      auth.viewer = data.viewer || null;
      auth.loaded = true;
    }
    renderAccount();
  }

  function renderAccount() {
    const viewer = auth.viewer;
    if (adminNav) adminNav.hidden = !(viewer && viewer.is_owner);
    if (accountSlot) {
      if (!auth.loaded) {
        accountSlot.innerHTML = "";
      } else if (!viewer) {
        accountSlot.innerHTML = `<a class="account-link" href="#/login">登录</a>`;
      } else {
        accountSlot.innerHTML = `
          <span class="account-name" title="${esc(viewer.username)}">${esc(accountName(viewer))}</span>
          <span class="account-role">${viewer.is_owner ? "所有者" : "读者"}</span>
          <button type="button" class="account-logout" data-logout
            title="退出登录（${esc(accountName(viewer))}）" aria-label="退出登录">退出</button>`;
      }
    }
    if (footerMode) {
      footerMode.textContent = auth.setupRequired
        ? "初始化"
        : viewer
          ? viewer.is_owner ? "所有者 · 可编辑" : "读者 · 只读模式"
          : "只读模式";
    }
    document.body.classList.toggle("setup-mode", Boolean(auth.setupRequired));
    const logout = accountSlot && accountSlot.querySelector("[data-logout]");
    if (logout) logout.addEventListener("click", handleLogout);
  }

  function confirmLeaveEditor() {
    if (!editorState || !editorState.dirty) return true;
    return window.confirm("当前修改尚未保存，确定离开编辑页吗？");
  }

  async function handleLogout(event) {
    if (!confirmLeaveEditor()) return;
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await api("/api/auth/logout", null, { method: "POST" });
      editorState = null;
      auth.viewer = null;
      auth.setupRequired = false;
      renderAccount();
      const hash = window.location.hash;
      if (hash.startsWith("#/admin") || hash.startsWith("#/setup")
          || /^#\/file\/\d+\/edit$/.test(hash)) {
        go("#/");
      } else {
        void renderRoute();
      }
    } catch (error) {
      button.disabled = false;
      showAccountError(error instanceof Error ? error.message : "退出失败。");
    }
  }

  function showFormError(node, message) {
    if (!node) return;
    node.textContent = message || "";
    node.hidden = !message;
  }

  function safeNext(value) {
    if (!value || !value.startsWith("#/") || value.startsWith("#//")) return null;
    return value;
  }

  function go(hash) {
    if (window.location.hash === hash) {
      void renderRoute();
    } else {
      window.location.hash = hash;
    }
  }

  function scopeLabel(scope) {
    if (scope === "public") return "公开";
    if (scope === "group") return "组成员";
    return "仅所有者";
  }

  function scopeSelect(role, current) {
    const value = ["owner", "group", "public"].includes(current) ? current : "owner";
    return `<select data-role="${role}">${
      ["owner", "group", "public"].map((scope) =>
        `<option value="${scope}"${scope === value ? " selected" : ""}>${scopeLabel(scope)}</option>`
      ).join("")
    }</select>`;
  }

  function groupSelect(role, groups, current, disabled) {
    const value = Number(current) || null;
    const choices = groups.map((group) =>
      `<option value="${Number(group.group_id)}"${Number(group.group_id) === value ? " selected" : ""}>${esc(group.group_name)}</option>`
    ).join("");
    return `<select data-role="${role}"${disabled ? " disabled" : ""}>
      <option value="">选择组</option>${choices}
    </select>`;
  }

  function loadingHtml(message = "正在加载…") {
    return `<section class="state loading" aria-live="polite">
      <span class="spinner" aria-hidden="true"></span>
      <p>${esc(message)}</p>
    </section>`;
  }

  function errorHtml(message) {
    return `<section class="state error" role="alert">
      <h2>没有打开</h2>
      <p>${esc(message)}</p>
      <a class="button ghost" href="#/">回到首页</a>
    </section>`;
  }

  function updateReadingProgress() {
    progressFrame = 0;
    if (!progressBar || !progressFill) return;
    const active = Boolean(main.querySelector(".reader-shell"));
    progressBar.hidden = !active;
    if (!active) return;
    const max = document.documentElement.scrollHeight - window.innerHeight;
    const ratio = max > 0 ? Math.min(1, Math.max(0, window.scrollY / max)) : 0;
    progressFill.style.transform = `scaleX(${ratio})`;
  }

  function scheduleReadingProgress() {
    if (progressFrame) return;
    progressFrame = window.requestAnimationFrame(updateReadingProgress);
  }

  function formatLabel(file) {
    const path = String(file.path || "").toLowerCase();
    switch (file.preview) {
      case "document":
        if (path.endsWith(".multae")) return "MULTAE 文档";
        if (path.endsWith(".md") || path.endsWith(".markdown")) return "Markdown";
        return "文档";
      case "pdf":
        return "PDF";
      case "image":
        return "图片";
      default: {
        const extension = path.includes(".") ? path.split(".").pop() : "";
        return extension ? `${extension.toUpperCase()} 文件` : "文件";
      }
    }
  }

  function dirname(path) {
    const value = String(path || "");
    const index = value.lastIndexOf("/");
    return index > 0 ? value.slice(0, index) : "";
  }

  function basename(path) {
    const value = String(path || "");
    return value.slice(value.lastIndexOf("/") + 1);
  }

  function folderLabel(folder) {
    return folder || "根目录";
  }

  function folderHref(folder) {
    return folder
      ? `#/files?folder=${encodeURIComponent(folder)}`
      : "#/files?folder=";
  }

  function inFolder(file, folder) {
    const parent = dirname(file.path);
    if (!folder) return parent === "";
    return parent === folder || parent.startsWith(`${folder}/`);
  }

  function collectFolders(files) {
    const counts = new Map();
    for (const file of files) {
      const folder = dirname(file.path);
      if (!folder) continue;
      let current = "";
      for (const part of folder.split("/")) {
        current = current ? `${current}/${part}` : part;
        counts.set(current, (counts.get(current) || 0) + 1);
      }
    }
    return [...counts.entries()].sort(([left], [right]) =>
      left.localeCompare(right, "zh-Hans-CN")
    );
  }

  function folderTrail(folder) {
    const pieces = [`<a href="${folderHref("")}">根目录</a>`];
    if (!folder) return pieces.join("");
    let current = "";
    for (const part of folder.split("/")) {
      current = current ? `${current}/${part}` : part;
      pieces.push(
        `<span class="path-sep" aria-hidden="true">/</span>` +
        `<a href="${folderHref(current)}">${esc(part)}</a>`
      );
    }
    return pieces.join("");
  }

  function readerPath(file) {
    const filename = basename(file.path);
    const trail = folderTrail(dirname(file.path));
    if (!filename || file.title === filename) return trail;
    return `${trail}<span class="path-sep" aria-hidden="true">/</span><span>${esc(filename)}</span>`;
  }

  function previewIcon(file) {
    if (file.preview === "pdf") return "PDF";
    if (file.preview === "image") return "图";
    if (file.preview === "document") {
      return file.path.toLowerCase().endsWith(".multae") ? "MUL" : "文";
    }
    const extension = file.path.includes(".") ? file.path.split(".").pop() : "";
    return extension ? extension.slice(0, 3).toUpperCase() : "档";
  }

  function fileCard(file) {
    const preview = esc(file.preview);
    return `<a class="file-card" href="#/file/${Number(file.file_id)}">
      <span class="file-icon" data-preview="${preview}" aria-hidden="true">${esc(previewIcon(file))}</span>
      <span class="file-card-body">
        <span class="file-title">${esc(file.title)}</span>
        ${file.path && file.path !== file.title
          ? `<span class="file-path">${esc(file.path)}</span>`
          : ""}
        <span class="file-meta">
          <span>${esc(formatLabel(file))}</span>
        </span>
      </span>
    </a>`;
  }

  function tagChip(tag) {
    const info = tag.tag_info ? ` title="${esc(tag.tag_info)}"` : "";
    const relation = tag.is_relation ? " is-relation" : "";
    return `<a class="tag-chip${relation}" href="#/tag/${Number(tag.tag_id)}"${info}>
      <span class="hash" aria-hidden="true">#</span>${esc(tag.tag_name)}
    </a>`;
  }

  function relationTagLink(edge) {
    if (!edge.relation) return `<span class="relation-link">关联</span>`;
    if (edge.relation_id) {
      return `<a class="relation-link" href="#/tag/${Number(edge.relation_id)}">${esc(edge.relation)}</a>`;
    }
    return `<span class="relation-link">${esc(edge.relation)}</span>`;
  }

  function fileEdgeSection(title, edges) {
    if (!edges.length) return "";
    const rows = edges.map((edge) => `<li>
      ${relationTagLink(edge)}
      <span class="arrow" aria-hidden="true">→</span>
      <a href="#/file/${Number(edge.file_id)}">${esc(edge.title)}</a>
    </li>`).join("");
    return `<section class="edge-section">
      <h2>${esc(title)}</h2>
      <ul class="edge-list">${rows}</ul>
    </section>`;
  }

  function tagEdgeSection(title, edges) {
    if (!edges.length) return "";
    const rows = edges.map((edge) => `<li>
      ${relationTagLink(edge)}
      <span class="arrow" aria-hidden="true">→</span>
      <a href="#/tag/${Number(edge.tag_id)}">#${esc(edge.name)}</a>
    </li>`).join("");
    return `<section class="edge-section">
      <h2>${esc(title)}</h2>
      <ul class="edge-list">${rows}</ul>
    </section>`;
  }

  function pairSection(title, pairs, kind) {
    if (!pairs.length) return "";
    const rows = pairs.map((pair) => {
      const src = kind === "file"
        ? `<a href="#/file/${Number(pair.src_id)}">${esc(pair.src_name)}</a>`
        : `<a href="#/tag/${Number(pair.src_id)}">#${esc(pair.src_name)}</a>`;
      const dst = kind === "file"
        ? `<a href="#/file/${Number(pair.dst_id)}">${esc(pair.dst_name)}</a>`
        : `<a href="#/tag/${Number(pair.dst_id)}">#${esc(pair.dst_name)}</a>`;
      return `<li>${src}<span class="arrow" aria-hidden="true">→</span>${dst}</li>`;
    }).join("");
    return `<section class="pair-section">
      <h2>${esc(title)}</h2>
      <ul class="pair-list">${rows}</ul>
    </section>`;
  }

  function parseRoute() {
    const raw = window.location.hash.replace(/^#/, "") || "/";
    const separator = raw.indexOf("?");
    const pathPart = separator === -1 ? raw : raw.slice(0, separator);
    const queryPart = separator === -1 ? "" : raw.slice(separator + 1);
    const path = pathPart.startsWith("/") ? pathPart : `/${pathPart}`;
    return {
      parts: path.split("/").filter(Boolean),
      params: new URLSearchParams(queryPart),
    };
  }

  function integerSegment(parts, index) {
    if (!parts[index] || !/^\d+$/.test(parts[index])) return null;
    const value = Number(parts[index]);
    return Number.isSafeInteger(value) ? value : null;
  }

  function syncSearchInput(query) {
    if (query !== undefined && document.activeElement !== searchInput) {
      searchInput.value = query;
    }
  }

  async function renderHome(sequence) {
    const [library, fileData, tagData] = await Promise.all([
      api("/api/library"),
      api("/api/files"),
      api("/api/tags"),
    ]);
    if (sequence !== renderSequence) return;

    const files = [...fileData.files].sort((left, right) =>
      String(left.title).localeCompare(String(right.title), "zh-Hans-CN")
    );
    const recent = [...files].sort((left, right) => right.file_id - left.file_id).slice(0, 6);
    const tags = tagData.tags;
    setTitle("");

    setMain(`
      <section class="hero">
        <div class="hero-copy">
          <p class="eyebrow">YOUR LOCAL KNOWLEDGE</p>
          <h1>把零散的笔记，<br>读成一条线索。</h1>
          <p class="hero-lead">Category 的阅读与编辑入口：按标签浏览、搜索文件，并直接打开 Markdown 与 .multae 笔记。所有者可以在浏览器里修改文本文件。</p>
          <div class="hero-actions">
            <a class="button primary" href="#/files">浏览全部文件</a>
            <a class="button ghost" href="#/tags">查看标签</a>
          </div>
        </div>
        <div class="stat-grid" aria-label="知识库统计">
          <div class="stat"><strong>${esc(library.files ?? 0)}</strong><span>个文件</span></div>
          <div class="stat"><strong>${esc(library.tags ?? 0)}</strong><span>个标签</span></div>
          <div class="stat"><strong>${esc(library.relations ?? 0)}</strong><span>条关系</span></div>
        </div>
      </section>

      <section class="section">
        <div class="section-head">
          <h2>标签索引</h2>
          <a href="#/tags">全部标签 →</a>
        </div>
        ${tags.length
          ? `<div class="tag-cloud">${tags.map(tagChip).join("")}</div>`
          : `<p class="search-summary">还没有标签。</p>`}
      </section>

      <section class="section">
        <div class="section-head">
          <h2>文件</h2>
          <a href="#/files">全部文件 →</a>
        </div>
        ${recent.length
          ? `<div class="file-grid">${recent.map(fileCard).join("")}</div>`
          : `<section class="state"><p>知识库里还没有文件。</p></section>`}
      </section>
    `);
  }

  function folderChips(files, hasFolder, folder) {
    const chips = [
      `<a class="folder-chip" href="#/files"${!hasFolder ? ' aria-current="page"' : ""}>全部 <span class="folder-count">${files.length}</span></a>`,
    ];
    const rootCount = files.filter((file) => !dirname(file.path)).length;
    if (rootCount) {
      chips.push(
        `<a class="folder-chip" href="${folderHref("")}"${hasFolder && !folder ? ' aria-current="page"' : ""}>根目录 <span class="folder-count">${rootCount}</span></a>`
      );
    }
    for (const [path, count] of collectFolders(files)) {
      chips.push(
        `<a class="folder-chip" href="${folderHref(path)}"${hasFolder && folder === path ? ' aria-current="page"' : ""}>${esc(path)} <span class="folder-count">${count}</span></a>`
      );
    }
    if (chips.length <= 1) return "";
    return `<nav class="folder-bar" aria-label="按文件夹筛选">${chips.join("")}</nav>`;
  }

  async function renderFiles(sequence, params) {
    const data = await api("/api/files");
    if (sequence !== renderSequence) return;
    const files = [...data.files].sort((left, right) =>
      String(left.title).localeCompare(String(right.title), "zh-Hans-CN")
    );
    const hasFolder = params.has("folder");
    const folder = hasFolder ? params.get("folder") || "" : "";
    const visible = hasFolder ? files.filter((file) => inFolder(file, folder)) : files;
    const title = folderLabel(folder);
    setTitle(hasFolder ? `${title} · 文件` : "文件");
    setMain(`
      <header class="page-head">
        <div>
          <p class="eyebrow">${hasFolder ? "FOLDER" : "LIBRARY"}</p>
          <h1>${esc(hasFolder ? title : "全部文件")}</h1>
        </div>
        <span class="page-count">${hasFolder ? `${visible.length} / ${files.length}` : files.length} 个文件</span>
      </header>
      ${folderChips(files, hasFolder, folder)}
      ${visible.length
        ? `<div class="file-grid">${visible.map(fileCard).join("")}</div>`
        : `<section class="state"><p>${files.length ? "这个文件夹下还没有文件。" : "知识库里还没有文件。"}</p></section>`}
    `);
  }

  async function renderTags(sequence) {
    const data = await api("/api/tags");
    if (sequence !== renderSequence) return;
    const tags = data.tags;
    setTitle("标签");
    setMain(`
      <header class="page-head">
        <div>
          <p class="eyebrow">INDEX</p>
          <h1>全部标签</h1>
        </div>
        <span class="page-count">${esc(tags.length)} 个标签</span>
      </header>
      ${tags.length
        ? `<div class="panel"><div class="tag-cloud">${tags.map(tagChip).join("")}</div></div>`
        : `<section class="state"><p>还没有标签。</p></section>`}
    `);
  }

  async function renderSearch(sequence, query) {
    syncSearchInput(query);
    if (!query.trim()) {
      setTitle("搜索");
      setMain(`<section class="state">
        <h2>搜索知识库</h2>
        <p>输入文件名、路径或标签名，按回车开始查找。</p>
      </section>`);
      return;
    }
    setTitle(`搜索：${query}`);
    const data = await api("/api/search", { q: query });
    if (sequence !== renderSequence) return;
    const files = data.files;
    const tags = data.tags;
    setMain(`
      <header class="page-head">
        <div>
          <p class="eyebrow">SEARCH</p>
          <h1>搜索结果</h1>
        </div>
        <span class="page-count">${esc(files.length + tags.length)} 项</span>
      </header>
      <p class="search-summary">关键词：<strong>${esc(query)}</strong></p>
      ${!files.length && !tags.length
        ? `<section class="state"><p>没有找到匹配的文件或标签。</p></section>`
        : ""}
      ${tags.length
        ? `<section class="search-section">
            <h2>标签</h2>
            <div class="tag-cloud">${tags.map(tagChip).join("")}</div>
          </section>`
        : ""}
      ${files.length
        ? `<section class="search-section">
            <h2>文件</h2>
            <div class="file-grid">${files.map(fileCard).join("")}</div>
          </section>`
        : ""}
    `);
  }

  function viewerHtml(file, canDownload) {
    const fileId = Number(file.file_id);
    if (file.preview === "document") {
      return `<iframe class="reader-frame" data-preview="document"
        src="/api/files/${fileId}/content"
        title="${esc(file.title)}" loading="lazy"></iframe>`;
    }
    if (file.preview === "pdf") {
      return `<iframe class="reader-frame" data-preview="pdf"
        src="/api/files/${fileId}/raw"
        title="${esc(file.title)}" loading="lazy"></iframe>`;
    }
    if (file.preview === "image") {
      return `<div class="reader-image-wrap">
        <img class="reader-image" src="/api/files/${fileId}/raw"
          alt="${esc(file.title)}" loading="lazy">
      </div>`;
    }
    return `<div class="reader-download">
      <p>${canDownload
        ? "这个文件类型无法在浏览器里直接预览，可以下载后查看。"
        : "这个文件类型无法在浏览器里直接预览，当前账户也没有下载权限。"}</p>
      ${canDownload
        ? `<a class="button primary" href="/api/files/${fileId}/raw?download=1">下载文件</a>`
        : ""}
    </div>`;
  }

  function clearReaderFrames() {
    for (const cleanup of frameCleanups) {
      try {
        cleanup();
      } catch (error) {
        // The old page may already be gone.
      }
    }
    frameCleanups = [];
    frameMeasures.clear();
  }

  function fitReaderFrame(frame) {
    let observer = null;
    let started = false;

    const measure = () => {
      if (!frame.isConnected) return;
      const contentDocument = frame.contentDocument;
      if (!contentDocument || !contentDocument.body) return;
      const height = contentDocument.body.scrollHeight;
      if (!height) return;
      frame.style.height = `${Math.ceil(height) + 2}px`;
      frame.classList.add("is-measured");
      scheduleReadingProgress();
    };

    const start = () => {
      if (started) return;
      started = true;
      measure();
      const contentDocument = frame.contentDocument;
      if (!contentDocument || !contentDocument.body) return;
      if ("ResizeObserver" in window) {
        observer = new ResizeObserver(measure);
        observer.observe(contentDocument.body);
      }
      const contentWindow = frame.contentWindow;
      if (contentWindow && contentWindow.document.fonts
          && contentWindow.document.fonts.ready) {
        contentWindow.document.fonts.ready.then(measure).catch(() => {});
      }
    };

    frame.addEventListener("load", start);
    frameMeasures.add(measure);
    frameCleanups.push(() => {
      frame.removeEventListener("load", start);
      if (observer) observer.disconnect();
      frameMeasures.delete(measure);
    });
  }

  function setupReaderFrames() {
    main.querySelectorAll("iframe.reader-frame[data-preview='document']")
      .forEach(fitReaderFrame);
  }

  async function renderFile(sequence, fileId) {
    setTitle("文件");
    const data = await api(`/api/files/${fileId}`);
    if (sequence !== renderSequence) return;
    const file = data.file;
    const canDownload = data.can_download !== false;
    const canEdit = data.can_edit === true;
    const folder = dirname(file.path);
    setTitle(file.title);
    const tags = data.tags;
    const edges = [
      fileEdgeSection("此文件指向", data.edges_out),
      fileEdgeSection("指向此文件", data.edges_in),
    ].filter(Boolean).join("");
    setMain(`
      <a class="back-link" href="${folderHref(folder)}">← ${folder ? "返回文件夹" : "根目录"}</a>
      <article class="reader-shell">
        <header class="reader-head">
          <div>
            <p class="eyebrow">${esc(formatLabel(file))}</p>
            <h1>${esc(file.title)}</h1>
            <nav class="reader-path" aria-label="文件所在文件夹">${readerPath(file)}</nav>
          </div>
          <div class="reader-actions">
            ${canEdit
              ? `<a class="button primary" href="#/file/${Number(file.file_id)}/edit">编辑</a>`
              : ""}
            <a class="button ghost" href="/api/files/${Number(file.file_id)}/raw"
              target="_blank" rel="noopener">打开原文件</a>
            ${canDownload
              ? `<a class="button ${canEdit ? "ghost" : "primary"}" href="/api/files/${Number(file.file_id)}/raw?download=1">下载</a>`
              : `<span class="reader-permission-note">仅在线阅读</span>`}
          </div>
        </header>
        ${tags.length
          ? `<div class="reader-tags">${tags.map(tagChip).join("")}</div>`
          : ""}
        <div class="reader-body">${viewerHtml(file, canDownload)}</div>
        ${edges ? `<div class="reader-extra">${edges}</div>` : ""}
      </article>
    `);
    setupReaderFrames();
  }

  async function renderFileEdit(sequence, fileId) {
    setTitle("编辑文件");
    editorState = null;
    const data = await api(`/api/files/${fileId}/edit`);
    if (sequence !== renderSequence) return;
    const file = data.file;
    setTitle(`${file.title} · 编辑`);
    editorState = {
      fileId,
      hash: window.location.hash,
      original: data.content,
      dirty: false,
    };
    setMain(`
      <a class="back-link" href="#/file/${Number(file.file_id)}">← 返回文件</a>
      <form id="file-edit-form" class="editor-shell" data-file-id="${Number(file.file_id)}">
        <header class="reader-head editor-head">
          <div>
            <p class="eyebrow">编辑 · ${esc(formatLabel(file))}</p>
            <h1>${esc(file.title)}</h1>
            <nav class="reader-path" aria-label="文件所在文件夹">${readerPath(file)}</nav>
          </div>
          <div class="editor-actions">
            <span class="editor-status" data-editor-status role="status">没有未保存的更改</span>
            <button type="submit" class="button primary" data-editor-save disabled>保存</button>
          </div>
        </header>
        <div class="editor-body">
          <label class="sr-only" for="file-edit-content">编辑 ${esc(file.title)}</label>
          <textarea id="file-edit-content" name="content" class="editor-textarea"
            spellcheck="false" autocapitalize="off" autocomplete="off" autofocus></textarea>
          <input type="hidden" name="base_sha256" value="${esc(data.sha256)}">
          <div class="editor-foot">
            <p class="editor-hint">保存会覆盖磁盘上的文件并创建历史快照。仅支持 UTF-8 文本，最大 8 MB。</p>
            <button type="button" class="button ghost editor-reload" data-editor-reload hidden>放弃修改并重新加载</button>
            <p class="form-error" data-editor-error role="alert" hidden></p>
          </div>
        </div>
      </form>
    `);
    const form = document.getElementById("file-edit-form");
    const textarea = document.getElementById("file-edit-content");
    if (!form || !textarea) return;
    textarea.value = data.content;
    const saveButton = form.querySelector("[data-editor-save]");
    const reloadButton = form.querySelector("[data-editor-reload]");
    const statusNode = form.querySelector("[data-editor-status]");
    const errorNode = form.querySelector("[data-editor-error]");
    const baseField = form.querySelector("input[name='base_sha256']");

    const setEditorStatus = (message, kind = "") => {
      if (!statusNode) return;
      statusNode.textContent = message;
      statusNode.dataset.kind = kind;
    };

    const updateDirty = () => {
      if (!editorState) return;
      editorState.dirty = textarea.value !== editorState.original;
      if (saveButton) saveButton.disabled = !editorState.dirty;
      setEditorStatus(
        editorState.dirty ? "有未保存的更改" : "没有未保存的更改",
        editorState.dirty ? "dirty" : ""
      );
    };

    textarea.addEventListener("input", () => {
      showFormError(errorNode, "");
      if (reloadButton) reloadButton.hidden = true;
      updateDirty();
    });

    if (reloadButton) {
      reloadButton.addEventListener("click", async () => {
        if (!editorState) return;
        if (editorState.dirty && !window.confirm("放弃当前未保存的修改并重新加载最新内容？")) return;
        reloadButton.hidden = true;
        editorState = null;
        setMain(loadingHtml("正在重新加载…"));
        await renderRoute();
      });
    }

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (sequence !== renderSequence || !editorState || !editorState.dirty) return;
      if (reloadButton) reloadButton.hidden = true;
      showFormError(errorNode, "");
      if (saveButton) saveButton.disabled = true;
      textarea.readOnly = true;
      setEditorStatus("正在保存…", "saving");
      try {
        const result = await api(`/api/files/${fileId}/edit`, null, {
          method: "POST",
          body: {
            content: textarea.value,
            base_sha256: baseField ? baseField.value : "",
          },
        });
        if (sequence !== renderSequence) return;
        editorState.original = textarea.value;
        editorState.dirty = false;
        if (baseField) baseField.value = result.sha256;
        if (saveButton) saveButton.disabled = true;
        setEditorStatus(
          result.changed ? "已保存" : "没有需要保存的更改",
          "success"
        );
      } catch (error) {
        if (sequence !== renderSequence) return;
        showFormError(errorNode, error instanceof Error ? error.message : "保存失败。");
        setEditorStatus("保存失败", "error");
        if (saveButton) saveButton.disabled = !editorState.dirty;
        if (reloadButton && error && error.status === 409) reloadButton.hidden = false;
      } finally {
        textarea.readOnly = false;
      }
    });
  }

  async function renderTag(sequence, tagId) {
    setTitle("标签");
    const data = await api(`/api/tags/${tagId}`);
    if (sequence !== renderSequence) return;
    const tag = data.tag;
    const files = data.files;
    setTitle(`#${tag.tag_name}`);
    const flags = [];
    if (tag.transitive) flags.push("传递");
    if (tag.reflexive) flags.push("自反");
    if (tag.is_symmetric) flags.push("对称");
    const relationSections = [
      tagEdgeSection("出边", data.edges_out),
      tagEdgeSection("入边", data.edges_in),
      pairSection("关系标签的标签对", data.rel_tag_edges, "tag"),
      pairSection("关系标签的文件对", data.rel_file_edges, "file"),
    ].filter(Boolean).join("");
    setMain(`
      <a class="back-link" href="#/tags">← 全部标签</a>
      <header class="tag-head">
        <div>
          <p class="eyebrow">TAG</p>
          <h1><span class="hash">#</span>${esc(tag.tag_name)}</h1>
          ${tag.tag_info ? `<p class="tag-info">${esc(tag.tag_info)}</p>` : ""}
          ${flags.length
            ? `<div class="tag-flags">${flags.map((flag) => `<span class="flag">${esc(flag)}</span>`).join("")}</div>`
            : ""}
        </div>
      </header>
      <section class="tag-section">
        <div class="section-head">
          <h2>包含的文件</h2>
          <span class="page-count">${esc(files.length)} 个文件</span>
        </div>
        ${files.length
          ? `<div class="file-grid">${files.map(fileCard).join("")}</div>`
          : `<section class="state"><p>这个标签下还没有文件。</p></section>`}
      </section>
      ${relationSections ? `<section class="tag-section tag-pairs">${relationSections}</section>` : ""}
    `);
  }

  function authShell(eyebrow, title, lead, content, foot = "") {
    return `<section class="auth-page">
      <div class="auth-card">
        <p class="eyebrow">${esc(eyebrow)}</p>
        <h1>${esc(title)}</h1>
        <p class="auth-lead">${esc(lead)}</p>
        ${content}
        ${foot}
      </div>
    </section>`;
  }

  function setFormBusy(form, busy) {
    for (const control of form.querySelectorAll("input, select, button")) {
      control.disabled = busy;
    }
  }

  async function renderSetup(sequence) {
    setTitle("初始化知识库");
    setNav(null);
    setMain(authShell(
      "FIRST RUN",
      "创建知识库所有者",
      "这个账户可以管理读者、组和资源可见范围。为了安全，首次初始化只能从运行服务的本机完成。",
      `<form id="setup-form" class="auth-form">
        <label class="field">用户名
          <input name="username" autocomplete="username" autocapitalize="none"
            spellcheck="false" required autofocus>
        </label>
        <label class="field">显示名称（可选）
          <input name="display_name" autocomplete="name">
        </label>
        <label class="field">密码
          <input name="password" type="password" autocomplete="new-password"
            minlength="8" required>
        </label>
        <p class="form-hint">至少 8 位。用户名会统一转为小写。</p>
        <p class="form-error" role="alert" hidden></p>
        <button type="submit" class="button primary auth-submit">创建所有者并进入</button>
      </form>`
    ));
    const form = document.getElementById("setup-form");
    if (!form) return;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (sequence !== renderSequence) return;
      const data = new FormData(form);
      const errorNode = form.querySelector(".form-error");
      const button = form.querySelector("button[type='submit']");
      showFormError(errorNode, "");
      setFormBusy(form, true);
      try {
        const result = await api("/api/auth/setup", null, {
          method: "POST",
          body: {
            username: String(data.get("username") || "").trim(),
            display_name: String(data.get("display_name") || "").trim(),
            password: String(data.get("password") || ""),
          },
        });
        if (sequence !== renderSequence) return;
        auth.loaded = true;
        auth.setupRequired = false;
        auth.viewer = result.viewer || null;
        renderAccount();
        go("#/");
      } catch (error) {
        showFormError(errorNode, error instanceof Error ? error.message : "初始化失败。");
        setFormBusy(form, false);
        button.disabled = false;
      }
    });
  }

  async function renderLogin(sequence, params) {
    const next = safeNext(params.get("next"));
    setTitle("登录");
    setNav(null);
    setMain(authShell(
      "SIGN IN",
      "登录知识库",
      "使用所有者或读者账户登录。读者只能看到所有者授权的内容。",
      `<form id="login-form" class="auth-form">
        <label class="field">用户名
          <input name="username" autocomplete="username" autocapitalize="none"
            spellcheck="false" required autofocus>
        </label>
        <label class="field">密码
          <input name="password" type="password" autocomplete="current-password" required>
        </label>
        <p class="form-error" role="alert" hidden></p>
        <button type="submit" class="button primary auth-submit">登录</button>
      </form>`,
      `<p class="auth-foot"><a href="#/">← 返回首页</a><span>还没有账户？请联系库所有者。</span></p>`
    ));
    const form = document.getElementById("login-form");
    if (!form) return;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (sequence !== renderSequence) return;
      const data = new FormData(form);
      const errorNode = form.querySelector(".form-error");
      const button = form.querySelector("button[type='submit']");
      showFormError(errorNode, "");
      setFormBusy(form, true);
      try {
        const result = await api("/api/auth/login", null, {
          method: "POST",
          body: {
            username: String(data.get("username") || "").trim(),
            password: String(data.get("password") || ""),
          },
        });
        if (sequence !== renderSequence) return;
        auth.loaded = true;
        auth.setupRequired = false;
        auth.viewer = result.viewer || null;
        renderAccount();
        go(next || "#/");
      } catch (error) {
        showFormError(errorNode, error instanceof Error ? error.message : "登录失败。");
        setFormBusy(form, false);
        button.disabled = false;
      }
    });
  }

  function adminAccountRows(accounts) {
    return accounts.map((account) => `<li class="account-row">
      <span class="account-identity">
        <strong>${esc(accountName(account))}</strong>
        <span class="account-username">@${esc(account.username)}</span>
      </span>
      <span class="role-pill${account.is_owner ? " is-owner" : ""}">${account.is_owner ? "所有者" : "读者"}</span>
    </li>`).join("");
  }

  function adminGroupCards(groups, accounts) {
    if (!groups.length) {
      return `<p class="admin-empty">还没有组。把需要共享资源的读者放进同一个组。</p>`;
    }
    return groups.map((group) => {
      const members = new Set((group.member_ids || []).map(Number));
      const choices = accounts.map((account) => {
        const groupOwner = Number(account.account_id) === Number(group.owner_account_id);
        const checked = groupOwner || members.has(Number(account.account_id));
        return `<label class="member-option">
          <input type="checkbox" data-group-member
            data-group-id="${Number(group.group_id)}"
            data-account-id="${Number(account.account_id)}"
            ${checked ? "checked " : ""}${groupOwner ? "disabled " : ""}>
          <span>${esc(accountName(account))}</span>${groupOwner ? `<em>创建者</em>` : ""}
        </label>`;
      }).join("");
      return `<div class="group-card">
        <div class="group-head">
          <h3>${esc(group.group_name)}</h3>
          <span class="group-count">${(group.member_ids || []).length} 位成员</span>
        </div>
        <div class="member-list">${choices}</div>
      </div>`;
    }).join("");
  }

  function adminFileAclForm(file, groups) {
    const permission = file.permissions || {};
    const readScope = permission.read_scope || "owner";
    const downloadScope = permission.download_scope || "owner";
    return `<form class="acl-form" data-acl-file="${Number(file.file_id)}">
      <div class="acl-title">
        <strong>${esc(file.title)}</strong>
        ${file.path && file.path !== file.title ? `<span>${esc(file.path)}</span>` : ""}
      </div>
      <label class="acl-control">
        <span>读取</span>${scopeSelect("read-scope", readScope)}
      </label>
      <label class="acl-control acl-group-control">
        <span>读取组</span>${groupSelect("read-group", groups, permission.read_group_id, readScope !== "group")}
      </label>
      <label class="acl-control">
        <span>下载</span>${scopeSelect("download-scope", downloadScope)}
      </label>
      <label class="acl-control acl-group-control">
        <span>下载组</span>${groupSelect("download-group", groups, permission.download_group_id, downloadScope !== "group")}
      </label>
      <button type="submit" class="button ghost acl-save">保存</button>
      <span class="acl-feedback" role="status" aria-live="polite"></span>
    </form>`;
  }

  function adminTagAclForm(tag, groups) {
    const permission = tag.permissions || {};
    const readScope = permission.read_scope || "owner";
    return `<form class="acl-form" data-acl-tag="${Number(tag.tag_id)}">
      <div class="acl-title">
        <strong>#${esc(tag.tag_name)}</strong>
        <span>${esc(tag.tag_info || "")}</span>
      </div>
      <label class="acl-control">
        <span>读取</span>${scopeSelect("read-scope", readScope)}
      </label>
      <label class="acl-control acl-group-control">
        <span>读取组</span>${groupSelect("read-group", groups, permission.read_group_id, readScope !== "group")}
      </label>
      <button type="submit" class="button ghost acl-save">保存</button>
      <span class="acl-feedback" role="status" aria-live="polite"></span>
    </form>`;
  }

  function syncAclForm(form) {
    const readScope = form.querySelector("[data-role='read-scope']");
    const readGroup = form.querySelector("[data-role='read-group']");
    if (readScope && readGroup) readGroup.disabled = readScope.value !== "group";
    const downloadScope = form.querySelector("[data-role='download-scope']");
    const downloadGroup = form.querySelector("[data-role='download-group']");
    if (downloadScope && downloadGroup) downloadGroup.disabled = downloadScope.value !== "group";
  }

  function setAdminStatus(message, kind = "info") {
    const node = document.getElementById("admin-status");
    if (!node) return;
    node.textContent = message;
    node.dataset.kind = kind;
    node.hidden = !message;
  }

  async function refreshAdmin(message, kind = "success") {
    adminFlash = { message, kind };
    await renderRoute();
  }

  async function renderAdmin(sequence) {
    setTitle("访问权限");
    if (!auth.viewer || !auth.viewer.is_owner) {
      setNav(null);
      setMain(`<section class="state">
        <h2>需要所有者权限</h2>
        <p>${auth.viewer
          ? "当前登录账户是读者，只能阅读已授权的内容。"
          : "请先登录库所有者账户。"}</p>
        ${auth.viewer
          ? `<a class="button ghost" href="#/">回到首页</a>`
          : `<a class="button primary" href="#/login?next=${encodeURIComponent("#/admin")}">登录</a>`}
      </section>`);
      return;
    }
    const data = await api("/api/admin");
    if (sequence !== renderSequence) return;
    const accounts = data.accounts || [];
    const groups = data.groups || [];
    const files = [...(data.files || [])].sort((left, right) =>
      String(left.title).localeCompare(String(right.title), "zh-Hans-CN"));
    const tags = [...(data.tags || [])].sort((left, right) =>
      String(left.tag_name).localeCompare(String(right.tag_name), "zh-Hans-CN"));
    const flash = adminFlash;
    adminFlash = null;
    const readers = accounts.filter((account) => !account.is_owner);
    const readerChoices = readers.length
      ? readers.map((account) => `<label class="member-option">
          <input type="checkbox" name="member" value="${Number(account.account_id)}">
          <span>${esc(accountName(account))}</span>
        </label>`).join("")
      : `<span class="admin-empty">还没有读者账户。</span>`;
    setNav("admin");
    setMain(`
      <header class="page-head">
        <div>
          <p class="eyebrow">ACCESS CONTROL</p>
          <h1>访问权限</h1>
        </div>
        <span class="page-count">${accounts.length} 个账户 · ${groups.length} 个组</span>
      </header>
      <p class="admin-lead">资源默认仅所有者可见。把文件或标签开放给某个组、或设为公开后，读者才会看到它们及其相关关系。</p>
      <p class="admin-status" id="admin-status" role="status" aria-live="polite"
        ${flash ? `data-kind="${esc(flash.kind)}"` : "hidden"}>${flash ? esc(flash.message) : ""}</p>

      <section class="admin-section">
        <div class="section-head">
          <h2>读者账户</h2>
          <span class="page-count">${readers.length} 位读者</span>
        </div>
        <div class="admin-panel">
          <ul class="account-list">${adminAccountRows(accounts)}</ul>
          <form id="admin-account-form" class="admin-form">
            <h3>创建读者</h3>
            <div class="admin-form-grid">
              <label class="field">用户名
                <input name="username" autocomplete="off" autocapitalize="none" spellcheck="false" required>
              </label>
              <label class="field">显示名称（可选）
                <input name="display_name" autocomplete="off">
              </label>
              <label class="field">初始密码
                <input name="password" type="password" autocomplete="new-password"
                  minlength="8" required>
              </label>
            </div>
            <p class="form-error" role="alert" hidden></p>
            <button type="submit" class="button primary">创建读者</button>
          </form>
        </div>
      </section>

      <section class="admin-section">
        <div class="section-head">
          <h2>组</h2>
          <span class="page-count">${groups.length} 个组</span>
        </div>
        <div class="admin-panel">
          <div class="group-list">${adminGroupCards(groups, accounts)}</div>
          <form id="admin-group-form" class="admin-form">
            <h3>创建组</h3>
            <div class="admin-form-row">
              <label class="field">组名
                <input name="group_name" autocomplete="off" required>
              </label>
            </div>
            <div class="member-picker">${readerChoices}</div>
            <p class="form-error" role="alert" hidden></p>
            <button type="submit" class="button primary">创建组</button>
          </form>
        </div>
      </section>

      <section class="admin-section">
        <div class="section-head">
          <h2>文件权限</h2>
          <span class="page-count">${files.length} 个文件</span>
        </div>
        <p class="admin-hint">“读取”决定读者能否打开和在线阅读文件；“下载”不能比读取更宽。</p>
        <div class="admin-panel acl-list">
          ${files.length
            ? files.map((file) => adminFileAclForm(file, groups)).join("")
            : `<p class="admin-empty">知识库里还没有文件。</p>`}
        </div>
      </section>

      <section class="admin-section">
        <div class="section-head">
          <h2>标签权限</h2>
          <span class="page-count">${tags.length} 个标签</span>
        </div>
        <div class="admin-panel acl-list">
          ${tags.length
            ? tags.map((tag) => adminTagAclForm(tag, groups)).join("")
            : `<p class="admin-empty">知识库里还没有标签。</p>`}
        </div>
      </section>
    `);

    const accountForm = document.getElementById("admin-account-form");
    if (accountForm) {
      accountForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (sequence !== renderSequence) return;
        const data = new FormData(accountForm);
        const errorNode = accountForm.querySelector(".form-error");
        const button = accountForm.querySelector("button[type='submit']");
        showFormError(errorNode, "");
        button.disabled = true;
        const username = String(data.get("username") || "").trim();
        try {
          const result = await api("/api/admin/accounts", null, {
            method: "POST",
            body: {
              username,
              display_name: String(data.get("display_name") || "").trim(),
              password: String(data.get("password") || ""),
            },
          });
          if (sequence !== renderSequence) return;
          const created = result.account && result.account.username;
          await refreshAdmin(`已创建读者账户 ${created || username}。`);
        } catch (error) {
          showFormError(errorNode, error instanceof Error ? error.message : "创建读者失败。");
          button.disabled = false;
        }
      });
    }

    const groupForm = document.getElementById("admin-group-form");
    if (groupForm) {
      groupForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (sequence !== renderSequence) return;
        const data = new FormData(groupForm);
        const errorNode = groupForm.querySelector(".form-error");
        const button = groupForm.querySelector("button[type='submit']");
        showFormError(errorNode, "");
        button.disabled = true;
        const groupName = String(data.get("group_name") || "").trim();
        try {
          await api("/api/admin/groups", null, {
            method: "POST",
            body: {
              group_name: groupName,
              member_ids: data.getAll("member").map((value) => Number(value)),
            },
          });
          if (sequence !== renderSequence) return;
          await refreshAdmin(`已创建组 ${groupName}。`);
        } catch (error) {
          showFormError(errorNode, error instanceof Error ? error.message : "创建组失败。");
          button.disabled = false;
        }
      });
    }

    for (const input of main.querySelectorAll("input[data-group-member]")) {
      input.addEventListener("change", async () => {
        const groupId = Number(input.dataset.groupId);
        const accountId = Number(input.dataset.accountId);
        const present = input.checked;
        input.disabled = true;
        try {
          await api(`/api/admin/groups/${groupId}/members`, null, {
            method: "POST",
            body: { account_id: accountId, present },
          });
          const card = input.closest(".group-card");
          const count = card ? card.querySelectorAll("input[data-group-member]:checked").length : 0;
          const label = card && card.querySelector(".group-count");
          if (label) label.textContent = `${count} 位成员`;
          setAdminStatus("已更新组成员。", "success");
        } catch (error) {
          input.checked = !present;
          setAdminStatus(error instanceof Error ? error.message : "更新组成员失败。", "error");
        } finally {
          input.disabled = false;
        }
      });
    }

    for (const form of main.querySelectorAll(".acl-form")) {
      syncAclForm(form);
      form.addEventListener("change", (event) => {
        if (event.target instanceof HTMLSelectElement) syncAclForm(form);
      });
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const readScope = form.querySelector("[data-role='read-scope']");
        const readGroup = form.querySelector("[data-role='read-group']");
        const downloadScope = form.querySelector("[data-role='download-scope']");
        const downloadGroup = form.querySelector("[data-role='download-group']");
        const body = {
          read_scope: readScope ? readScope.value : "owner",
          read_group_id: readScope && readScope.value === "group" && readGroup
            ? Number(readGroup.value) || null
            : null,
        };
        let url;
        if (form.dataset.aclFile) {
          url = `/api/files/${Number(form.dataset.aclFile)}/acl`;
          body.download_scope = downloadScope ? downloadScope.value : "owner";
          body.download_group_id = body.download_scope === "group" && downloadGroup
            ? Number(downloadGroup.value) || null
            : null;
        } else if (form.dataset.aclTag) {
          url = `/api/tags/${Number(form.dataset.aclTag)}/acl`;
        } else {
          return;
        }
        const button = form.querySelector("button[type='submit']");
        const feedback = form.querySelector(".acl-feedback");
        if (feedback) {
          feedback.textContent = "";
          feedback.dataset.kind = "";
        }
        button.disabled = true;
        try {
          await api(url, null, { method: "POST", body });
          if (feedback) {
            feedback.textContent = "已保存";
            feedback.dataset.kind = "success";
          }
        } catch (error) {
          if (feedback) {
            feedback.textContent = error instanceof Error ? error.message : "保存失败。";
            feedback.dataset.kind = "error";
          }
        } finally {
          button.disabled = false;
        }
      });
    }
  }

  async function renderRoute() {
    const sequence = ++renderSequence;
    const route = parseRoute();
    const staysInEditor = Boolean(editorState)
      && route.parts.length === 3
      && route.parts[0] === "file"
      && route.parts[2] === "edit"
      && route.parts[1] === String(editorState.fileId);
    if (editorState && !staysInEditor) editorState = null;
    clearReaderFrames();
    window.scrollTo({ top: 0, behavior: "auto" });
    syncSearchInput(route.parts[0] === "search" ? route.params.get("q") || "" : "");

    try {
      try {
        await ensureAuth();
      } catch (error) {
        if (sequence !== renderSequence) return;
        auth.loaded = false;
        renderAccount();
        setNav(null);
        setMain(errorHtml(error instanceof Error ? error.message : "无法确认访问身份。"));
        return;
      }
      if (sequence !== renderSequence) return;
      const authView = auth.setupRequired
        || route.parts[0] === "setup"
        || route.parts[0] === "login";
      document.body.classList.toggle("auth-view", authView);
      if (auth.setupRequired) {
        setMain(loadingHtml("正在准备初始化…"));
        await renderSetup(sequence);
        return;
      }
      if (!route.parts.length) {
        setNav("home");
        setMain(loadingHtml("正在打开知识库…"));
        await renderHome(sequence);
        return;
      }
      const [section, argument, extra] = route.parts;
      if (section === "setup" && !argument) {
        setNav(null);
        setMain(`<section class="state">
          <h2>已经初始化</h2>
          <p>知识库已经拥有所有者，可以直接登录。</p>
          ${auth.viewer
            ? `<a class="button primary" href="#/">回到首页</a>`
            : `<a class="button primary" href="#/login">去登录</a>`}
        </section>`);
        return;
      }
      if (section === "login" && !argument) {
        if (auth.viewer) {
          const next = safeNext(route.params.get("next"));
          go(next || "#/");
          return;
        }
        setNav(null);
        setMain(loadingHtml("正在打开登录页…"));
        await renderLogin(sequence, route.params);
        return;
      }
      if (section === "admin" && !argument) {
        setNav(auth.viewer && auth.viewer.is_owner ? "admin" : null);
        setMain(loadingHtml("正在读取权限设置…"));
        await renderAdmin(sequence);
        return;
      }
      if (section === "files" && !argument) {
        setNav("files");
        setMain(loadingHtml());
        await renderFiles(sequence, route.params);
        return;
      }
      if (section === "tags" && !argument) {
        setNav("tags");
        setMain(loadingHtml());
        await renderTags(sequence);
        return;
      }
      if (section === "search" && !argument) {
        setNav(null);
        setMain(loadingHtml());
        await renderSearch(sequence, route.params.get("q") || "");
        return;
      }
      if (section === "file" && argument && extra === "edit" && route.parts.length === 3) {
        const fileId = integerSegment(route.parts, 1);
        if (fileId === null) {
          setNav(null);
          setMain(errorHtml("文件地址无效。"));
          return;
        }
        setNav("files");
        setMain(loadingHtml("正在打开编辑器…"));
        await renderFileEdit(sequence, fileId);
        return;
      }
      if (section === "file" && argument && !extra) {
        const fileId = integerSegment(route.parts, 1);
        if (fileId === null) {
          setNav(null);
          setMain(errorHtml("文件地址无效。"));
          return;
        }
        setNav("files");
        setMain(loadingHtml("正在打开文件…"));
        await renderFile(sequence, fileId);
        return;
      }
      if (section === "tag" && argument && !extra) {
        const tagId = integerSegment(route.parts, 1);
        if (tagId === null) {
          setNav(null);
          setMain(errorHtml("标签地址无效。"));
          return;
        }
        setNav("tags");
        setMain(loadingHtml("正在打开标签…"));
        await renderTag(sequence, tagId);
        return;
      }
      setNav(null);
      setMain(errorHtml("没有这个页面。"));
    } catch (error) {
      if (sequence !== renderSequence) return;
      setMain(errorHtml(error instanceof Error ? error.message : "加载失败。"));
    } finally {
      scheduleReadingProgress();
    }
  }

  function handleContentMessage(event) {
    if (event.origin !== window.location.origin) return;
    const message = event.data;
    if (!message || message.source !== "category-reader") return;
    if (message.type === "open-file") {
      const fileId = Number(message.fileId);
      if (Number.isSafeInteger(fileId) && fileId > 0) {
        window.location.hash = `#/file/${fileId}`;
      }
      return;
    }
    if (message.type === "open-link" && typeof message.href === "string") {
      const href = message.href;
      if (/^(https?:|mailto:)/i.test(href)) {
        window.open(href, "_blank", "noopener");
      } else if (/^\/api\/files\/\d+\//.test(href)) {
        window.open(href, "_blank", "noopener");
      } else if (href.startsWith("#")) {
        const frame = main.querySelector("iframe.reader-frame");
        const target = frame && frame.contentDocument
          ? frame.contentDocument.getElementById(href.slice(1))
          : null;
        if (target) target.scrollIntoView({ block: "start", behavior: "smooth" });
      }
    }
  }

  searchForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const query = searchInput.value.trim();
    window.location.hash = query
      ? `#/search?q=${encodeURIComponent(query)}`
      : "#/search";
  });

  window.addEventListener("message", handleContentMessage);
  window.addEventListener("hashchange", () => {
    if (editorState && editorState.dirty && !confirmLeaveEditor()) {
      window.history.replaceState(null, "", editorState.hash);
      return;
    }
    void renderRoute();
  });
  window.addEventListener("beforeunload", (event) => {
    if (!editorState || !editorState.dirty) return;
    event.preventDefault();
    event.returnValue = "";
  });
  window.addEventListener("scroll", scheduleReadingProgress, { passive: true });
  window.addEventListener("resize", () => {
    for (const measure of frameMeasures) measure();
    scheduleReadingProgress();
  });
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented) return;
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s"
        && document.getElementById("file-edit-form")) {
      event.preventDefault();
      const save = main.querySelector("[data-editor-save]");
      if (save && !save.disabled) save.click();
      return;
    }
    const target = event.target;
    const editable = target instanceof Element
      && Boolean(target.closest("input, textarea, select, [contenteditable='true']"));
    if (!editable && !event.ctrlKey && !event.metaKey && !event.altKey
        && event.key === "/") {
      event.preventDefault();
      searchInput.focus();
      searchInput.select();
    }
    if (event.key === "Escape" && document.activeElement === searchInput) {
      searchInput.blur();
    }
  });

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/service-worker.js", {
        updateViaCache: "none",
      }).catch(() => {});
    });
  }

  void renderRoute();
})();
