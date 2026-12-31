/* HelpDesk Pro — client helpers
   - Attachment dropzone: drag & drop, paste (Ctrl+V)
   - Clickable table rows, tabs, copy ticket ID, image lightbox, dept→employee filter */
(function () {
  "use strict";

  /* ---------- Fullscreen image lightbox (shared by uploaded + pending previews) ---------- */
  const lb = document.createElement("div");
  lb.className = "lightbox"; lb.innerHTML = "<img alt=''>";
  document.body.appendChild(lb);
  lb.addEventListener("click", () => lb.classList.remove("on"));
  document.addEventListener("keydown", (e) => e.key === "Escape" && lb.classList.remove("on"));
  function openLightbox(src) { lb.querySelector("img").src = src; lb.classList.add("on"); }

  /* ---------- Attachment dropzone (drag & drop, browse, paste) ---------- */
  function initDropzone(zone) {
    const input = zone.querySelector('input[type=file]');
    const previews = zone.parentElement.querySelector('.previews');
    const store = new DataTransfer();
    const MAX = 10 * 1024 * 1024;

    function sync() {
      input.files = store.files;
      previews.innerHTML = "";
      Array.from(store.files).forEach((f, i) => {
        const el = document.createElement("div");
        el.className = "pv";
        if (f.type.startsWith("image/")) {
          const url = URL.createObjectURL(f);
          const img = document.createElement("img");
          img.src = url;
          img.style.cursor = "zoom-in";
          img.title = "Click to view full screen";
          img.addEventListener("click", () => openLightbox(url));
          el.appendChild(img);
        } else {
          const ph = document.createElement("div");
          ph.className = "pv-file";
          ph.textContent = (f.name.split(".").pop() || "file").toUpperCase();
          el.appendChild(ph);
        }
        const nm = document.createElement("div");
        nm.className = "pv-name";
        nm.textContent = f.name + " · " + Math.max(1, Math.round(f.size / 1024)) + " KB";
        el.appendChild(nm);
        const rm = document.createElement("button");
        rm.type = "button"; rm.title = "Remove"; rm.textContent = "×";
        rm.onclick = () => { store.items.remove(i); sync(); };
        el.appendChild(rm);
        previews.appendChild(el);
      });
    }
    function add(files) {
      Array.from(files).forEach((f) => {
        if (f.size > MAX) { alert(f.name + " is larger than 10 MB."); return; }
        store.items.add(f);
      });
      sync();
    }

    input.addEventListener("change", () => {
      const picked = Array.from(input.files);
      input.files = store.files; // restore, then append
      add(picked);
    });
    zone.querySelector("[data-browse]")?.addEventListener("click", () => {
      const tmp = document.createElement("input");
      tmp.type = "file"; tmp.multiple = true; tmp.accept = input.accept;
      tmp.onchange = () => add(tmp.files);
      tmp.click();
    });

    ["dragenter", "dragover"].forEach((ev) => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add("drag"); }));
    ["dragleave", "drop"].forEach((ev) => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.remove("drag"); }));
    zone.addEventListener("drop", (e) => add(e.dataTransfer.files));

    // Paste screenshots from clipboard (PrtScr / Win+Shift+S / Cmd+Shift+4 then Ctrl+V)
    const form = zone.closest("form");
    (form || document).addEventListener("paste", (e) => {
      const items = Array.from(e.clipboardData?.items || []).filter((it) => it.kind === "file");
      if (!items.length) return;
      e.preventDefault();
      add(items.map((it, n) => {
        const f = it.getAsFile();
        const ext = (f.type.split("/")[1] || "png").replace("jpeg", "jpg");
        return new File([f], `pasted-screenshot-${Date.now()}-${n}.${ext}`, { type: f.type });
      }));
    });
  }
  document.querySelectorAll(".dropzone").forEach(initDropzone);

  /* ---------- Clickable rows ---------- */
  document.querySelectorAll("tr[data-href]").forEach((tr) =>
    tr.addEventListener("click", (e) => { if (!e.target.closest("a,button,input")) location.href = tr.dataset.href; }));

  /* ---------- Tabs ---------- */
  document.querySelectorAll("[data-tabs]").forEach((wrap) => {
    const tabs = wrap.querySelectorAll(".tab");
    const panes = wrap.querySelectorAll(".pane");
    tabs.forEach((tab) => tab.addEventListener("click", () => {
      tabs.forEach((t) => t.classList.toggle("on", t === tab));
      panes.forEach((p) => p.classList.toggle("on", p.id === tab.dataset.pane));
    }));
  });

  /* ---------- Copy ticket ID ---------- */
  document.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.dataset.copy); b.title = "Copied!"; } catch (_) {}
    const old = b.innerHTML; b.innerHTML = "✓"; setTimeout(() => (b.innerHTML = old), 1200);
  }));

  /* ---------- Lightbox for already-uploaded image attachments ---------- */
  document.querySelectorAll("a[data-lightbox]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault(); openLightbox(a.href);
  }));

  /* ---------- Admin: filter employees by department ---------- */
  const dept = document.getElementById("assign-dept");
  const emp = document.getElementById("assign-emp");
  if (dept && emp) {
    const all = Array.from(emp.options).filter((o) => o.value);
    const apply = () => {
      const cur = emp.value;
      emp.innerHTML = '<option value="">Select employee…</option>';
      all.filter((o) => !dept.value || o.dataset.dept === dept.value).forEach((o) => emp.appendChild(o));
      if (Array.from(emp.options).some((o) => o.value === cur)) emp.value = cur;
    };
    dept.addEventListener("change", apply); apply();
  }

  /* ---------- Notifications: select-to-delete ---------- */
  const notifToggle = document.getElementById("notif-select-toggle");
  const notifConfirm = document.getElementById("notif-delete-confirm");
  const notifSelectAllWrap = document.getElementById("notif-select-all-wrap");
  const notifSelectAll = document.getElementById("notif-select-all");
  if (notifToggle) {
    const checks = document.querySelectorAll(".notif-check");
    notifToggle.addEventListener("click", () => {
      checks.forEach((c) => (c.style.display = ""));
      notifToggle.style.display = "none";
      notifConfirm.style.display = "";
      notifSelectAllWrap.style.display = "";
    });
    notifSelectAll?.addEventListener("change", () => {
      checks.forEach((c) => (c.checked = notifSelectAll.checked));
    });
  }

  /* ---------- History search: clearing the box clears the results ---------- */
  document.querySelectorAll('form input[type="search"][name="q"]').forEach((input) => {
    const form = input.closest("form");
    if (!form) return;
    const clearIfEmpty = () => { if (input.value.trim() === "") form.submit(); };
    input.addEventListener("search", clearIfEmpty);
    input.addEventListener("input", clearIfEmpty);
  });

  /* ---------- Confirm dangerous actions ---------- */
  document.querySelectorAll("form[data-confirm]").forEach((f) =>
    f.addEventListener("submit", (e) => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));

  /* ---------- Live dashboard refresh ---------- */
  const liveMain = document.querySelector("main.content[data-live-refresh]");
  if (liveMain) {
    const intervalMs = parseInt(liveMain.dataset.liveRefresh, 10) || 20000;
    let busy = false;
    const typingInside = (root) => {
      const a = document.activeElement;
      return a && root.contains(a) && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.isContentEditable);
    };
    const refresh = async () => {
      if (busy || document.hidden) return;
      if (document.querySelector(".lightbox.open, .modal.open")) return;
      if (typingInside(liveMain)) return;
      busy = true;
      try {
        const res = await fetch(location.href, { headers: { "X-Live-Refresh": "1" }, credentials: "same-origin" });
        if (res.ok) {
          const doc = new DOMParser().parseFromString(await res.text(), "text/html");
          const newMain = doc.querySelector("main.content[data-live-refresh]");
          if (newMain && !typingInside(liveMain)) {
            const scrollTop = liveMain.scrollTop;
            liveMain.innerHTML = newMain.innerHTML;
            liveMain.scrollTop = scrollTop;
          }
          const newNav = doc.querySelector(".nav");
          const curNav = document.querySelector(".nav");
          if (newNav && curNav) curNav.innerHTML = newNav.innerHTML;
          const newBell = doc.querySelector(".bell");
          const curBell = document.querySelector(".bell");
          if (newBell && curBell) curBell.innerHTML = newBell.innerHTML;
        }
      } catch (_) {
        /* offline or request failed — try again next interval */
      } finally {
        busy = false;
      }
    };
    setInterval(refresh, intervalMs);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  }
})();
