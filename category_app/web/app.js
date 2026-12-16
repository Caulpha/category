(() => {
  "use strict";

  const main = document.getElementById("main");
  const searchForm = document.getElementById("search-form");
  const searchInput = document.getElementById("search-input");
  const navLinks = Array.from(document.querySelectorAll("[data-nav]"));
  const progressBar = document.getElementById("reading-progress");
  const progressFill = progressBar ? progressBar.querySelector("span") : null;
  const frameMeasures = new Set();
  let frameCleanups = [];
  let renderSequence = 0;
  let progressFrame = 0;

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

  async function api(path, params) {
    let url = path;
    if (params) {
      const query = new URLSearchParams(params).toString();
      if (query) url += `?${query}`;
    }
    let response;
    try {
      response = await fetch(url, { headers: { Accept: "application/json" } });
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
      throw new Error(data.error || `请求失败（${response.status}）`);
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
          <p class="hero-lead">Category 的只读阅读端：按标签浏览、搜索文件，并直接打开 Markdown 与 .multae 笔记。编辑和整理仍留在桌面端。</p>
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

  function viewerHtml(file) {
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
      <p>这个文件类型无法在浏览器里直接预览，可以下载后查看。</p>
      <a class="button primary" href="/api/files/${fileId}/raw?download=1">下载文件</a>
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
            <a class="button ghost" href="/api/files/${Number(file.file_id)}/raw"
              target="_blank" rel="noopener">打开原文件</a>
            <a class="button primary" href="/api/files/${Number(file.file_id)}/raw?download=1">下载</a>
          </div>
        </header>
        ${tags.length
          ? `<div class="reader-tags">${tags.map(tagChip).join("")}</div>`
          : ""}
        <div class="reader-body">${viewerHtml(file)}</div>
        ${edges ? `<div class="reader-extra">${edges}</div>` : ""}
      </article>
    `);
    setupReaderFrames();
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

  async function renderRoute() {
    const sequence = ++renderSequence;
    const route = parseRoute();
    clearReaderFrames();
    window.scrollTo({ top: 0, behavior: "auto" });
    syncSearchInput(route.parts[0] === "search" ? route.params.get("q") || "" : "");

    try {
      if (!route.parts.length) {
        setNav("home");
        setMain(loadingHtml("正在打开知识库…"));
        await renderHome(sequence);
        return;
      }
      const [section, argument, extra] = route.parts;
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
    void renderRoute();
  });
  window.addEventListener("scroll", scheduleReadingProgress, { passive: true });
  window.addEventListener("resize", () => {
    for (const measure of frameMeasures) measure();
    scheduleReadingProgress();
  });
  document.addEventListener("keydown", (event) => {
    if (event.defaultPrevented) return;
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
