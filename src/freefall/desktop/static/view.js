(() => {
  const TOKEN = window.__ATLAS_TOKEN__ || "";
  const $ = (id) => document.getElementById(id);
  let lastRawText = "";
  let lastTaskId = null;

  function safeUrl(raw) {
    try {
      const u = new URL(String(raw || ""));
      return u.protocol === "https:" || u.protocol === "http:" ? u.href : "";
    } catch {
      return "";
    }
  }

  function appendInline(parent, text) {
    // Safe inline parser for **bold**, `code`, and [label](https://...) — zero innerHTML.
    const re = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)\s]+\))/g;
    let last = 0;
    let m;
    while ((m = re.exec(text)) !== null) {
      if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
      const tok = m[0];
      if (tok.startsWith("**") && tok.endsWith("**")) {
        const strong = document.createElement("strong");
        strong.textContent = tok.slice(2, -2);
        parent.appendChild(strong);
      } else if (tok.startsWith("`") && tok.endsWith("`")) {
        const code = document.createElement("code");
        code.textContent = tok.slice(1, -1);
        parent.appendChild(code);
      } else {
        const lm = tok.match(/^\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)$/);
        const href = lm ? safeUrl(lm[2]) : "";
        if (lm && href) {
          const a = document.createElement("a");
          a.href = href;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = lm[1];
          parent.appendChild(a);
        } else {
          parent.appendChild(document.createTextNode(tok));
        }
      }
      last = re.lastIndex;
    }
    if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
  }

  function isTableSep(line) {
    return /^\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?$/.test(line.trim());
  }

  function splitTableRow(line) {
    return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  }

  function renderMarkdownSafe(container, raw) {
    container.innerHTML = "";
    const lines = String(raw || "").replace(/\r\n/g, "\n").split("\n");
    let i = 0;
    let listEl = null;
    let listTag = "";

    const flushList = () => { listEl = null; listTag = ""; };

    while (i < lines.length) {
      const line = lines[i];
      const trimmed = line.trim();

      if (!trimmed) {
        flushList();
        i++;
        continue;
      }

      // Table block
      if (trimmed.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        flushList();
        const wrap = document.createElement("div");
        wrap.className = "table-wrap";
        const table = document.createElement("table");
        const thead = document.createElement("thead");
        const htr = document.createElement("tr");
        splitTableRow(trimmed).forEach((cell) => {
          const th = document.createElement("th");
          appendInline(th, cell);
          htr.appendChild(th);
        });
        thead.appendChild(htr);
        table.appendChild(thead);
        const tbody = document.createElement("tbody");
        i += 2;
        while (i < lines.length && lines[i].trim().includes("|")) {
          const tr = document.createElement("tr");
          splitTableRow(lines[i]).forEach((cell) => {
            const td = document.createElement("td");
            appendInline(td, cell);
            tr.appendChild(td);
          });
          tbody.appendChild(tr);
          i++;
        }
        table.appendChild(tbody);
        wrap.appendChild(table);
        container.appendChild(wrap);
        continue;
      }

      // Headings
      const hm = trimmed.match(/^(#{1,3})\s+(.+)$/);
      if (hm) {
        flushList();
        const h = document.createElement(`h${hm[1].length}`);
        appendInline(h, hm[2]);
        container.appendChild(h);
        i++;
        continue;
      }

      // Bullet list
      const bm = trimmed.match(/^[-*•]\s+(.+)$/);
      if (bm) {
        if (listTag !== "ul") {
          listEl = document.createElement("ul");
          listTag = "ul";
          container.appendChild(listEl);
        }
        const li = document.createElement("li");
        appendInline(li, bm[1]);
        listEl.appendChild(li);
        i++;
        continue;
      }

      // Ordered list
      const om = trimmed.match(/^\d+[.)]\s+(.+)$/);
      if (om) {
        if (listTag !== "ol") {
          listEl = document.createElement("ol");
          listTag = "ol";
          container.appendChild(listEl);
        }
        const li = document.createElement("li");
        appendInline(li, om[1]);
        listEl.appendChild(li);
        i++;
        continue;
      }

      // Paragraph
      flushList();
      const p = document.createElement("p");
      appendInline(p, trimmed);
      container.appendChild(p);
      i++;
    }
  }

  function renderSources(research) {
    const sec = $("sourcesSection");
    const grid = $("sourcesGrid");
    grid.innerHTML = "";
    const items = (research && Array.isArray(research.results)) ? research.results : [];
    if (!items.length) {
      sec.hidden = true;
      return;
    }
    $("sourceKind").textContent = String(research.source || "web").replace(/_/g, " ");
    items.forEach((item) => {
      const card = document.createElement("div");
      card.className = "source-card";
      const title = document.createElement("h3");
      title.className = "source-title";
      title.textContent = String(item.title || "");
      card.appendChild(title);
      if (item.snippet) {
        const snip = document.createElement("p");
        snip.className = "source-snippet";
        snip.textContent = String(item.snippet);
        card.appendChild(snip);
      }
      const foot = document.createElement("div");
      foot.className = "source-foot";
      const pub = document.createElement("span");
      pub.textContent = String(item.published || "").slice(0, 22);
      foot.appendChild(pub);
      const href = safeUrl(item.url);
      if (href) {
        const a = document.createElement("a");
        a.className = "source-link";
        a.href = href;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = "Read →";
        foot.appendChild(a);
      }
      card.appendChild(foot);
      grid.appendChild(card);
    });
    sec.hidden = false;
  }

  async function loadView() {
    try {
      const res = await fetch("/api/latest_view", { headers: { "X-Atlas-Token": TOKEN } });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
      lastRawText = String(data.reply || "");
      lastTaskId = data.task_id;

      const hasPrompt = Boolean(data.prompt);
      $("promptCard").hidden = !hasPrompt;
      $("promptText").textContent = data.prompt || "";

      const meta = [];
      if (data.task_id) meta.push(`Task #${data.task_id}`);
      if (data.source) meta.push(data.source);
      $("metaBadge").textContent = meta.join(" · ") || "Full View";
      $("metaTime").textContent = data.ts ? new Date(data.ts * 1000).toLocaleTimeString() : "";

      const img = $("heroImg");
      const heroBox = $("heroBox");
      const safeImg = safeUrl(data.image_url);
      if (safeImg && safeImg.startsWith("https://")) {
        img.onerror = () => { heroBox.hidden = true; };
        img.src = safeImg;
        heroBox.hidden = false;
      } else {
        heroBox.hidden = true;
      }

      renderMarkdownSafe($("replyBody"), data.reply || "");
      renderSources(data.research);
    } catch (e) {
      $("replyBody").textContent = `Could not load full view: ${e.message}`;
    }
  }

  $("refreshBtn").addEventListener("click", loadView);
  $("copyBtn").addEventListener("click", async () => {
    if (!lastRawText) return;
    try {
      await navigator.clipboard.writeText(lastRawText);
      $("copyBtn").textContent = "Copied!";
      setTimeout(() => { $("copyBtn").textContent = "Copy"; }, 1200);
    } catch {}
  });
  $("themeBtn").addEventListener("click", () => {
    const cur = document.documentElement.dataset.theme;
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    $("themeBtn").textContent = next === "dark" ? "Light" : "Dark";
  });

  loadView();
  // Gently watch for newer replies while Full View stays open.
  setInterval(async () => {
    try {
      const res = await fetch("/api/latest_view", { headers: { "X-Atlas-Token": TOKEN } });
      if (!res.ok) return;
      const d = await res.json();
      if (d.task_id !== lastTaskId && d.reply !== lastRawText) loadView();
    } catch {}
  }, 2500);
})();
