"use strict";
(() => {
  const WORKS = "Sample questions work.";
  const REASONS = {
    no_key: () => `No model connected. ${WORKS}`,
    daily_budget: (limit) => `Today's ${limit ? `${limit} ` : ""}model budget is used up. ${WORKS}`,
    monthly_budget: () => `This month's model budget is used up. ${WORKS}`,
    ledger_unavailable: () => `The model budget cannot be checked right now. ${WORKS}`,
  };
  const money = (usd) => `$${usd.toFixed(2)}`;
  const ABOUT = "Personal demo on synthetic data. Questions are logged: leave out personal details.";
  const FULL = "The demo is full at the moment. This page connects by itself when somebody leaves.";
  const strip = document.createElement("div");
  strip.id = "demo-strip";
  strip.setAttribute("role", "note");
  const about = document.createElement("span");
  about.textContent = ABOUT;
  const budget = document.createElement("span");
  budget.className = "budget";
  budget.setAttribute("aria-live", "polite");
  const line = document.createElement("div");
  line.className = "line";
  const fill = document.createElement("i");
  line.append(fill);
  strip.append(about, budget, line);
  document.body.prepend(strip);
  new ResizeObserver(() => {
    document.documentElement.style.setProperty("--demo-strip", `${strip.offsetHeight}px`);
  }).observe(strip);

  async function refresh() {
    let state = { mode: "unknown" };
    try {
      const reply = await fetch("/demo/status", { cache: "no-store" });
      if (reply.ok) state = await reply.json();
    } catch { /* shown as unknown below */ }
    if (state.mode === "paused") return location.reload(); // the edge now answers with the page that says so
    strip.dataset.mode = state.mode;
    about.textContent = state.full && !document.querySelector('[data-testid="stChatInput"]') ? FULL : ABOUT;
    const used = typeof state.used_today === "number" ? Math.min(1, Math.max(0, state.used_today)) : null;
    const limit = typeof state.limit_today_usd === "number" ? state.limit_today_usd : null;
    fill.style.width = state.mode === "offline" ? "100%" : `${(used ?? 0) * 100}%`;
    if (state.mode === "offline") budget.textContent = (REASONS[state.reason] ?? (() => `Offline mode. ${WORKS}`))(limit && money(limit));
    else if (state.mode === "live" && used !== null && limit) budget.textContent = `Model budget today: ${money(used * limit)} of ${money(limit)} used`;
    else budget.textContent = "";
  }
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 15000);
})();
