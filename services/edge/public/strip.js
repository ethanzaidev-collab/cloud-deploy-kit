"use strict";
(() => {
  const REASONS = {
    no_key: "No model connected: sample questions work",
    daily_budget: "Today's model budget is used up: sample questions work",
    monthly_budget: "This month's model budget is used up: sample questions work",
    ledger_unavailable: "Model budget cannot be checked: sample questions work",
  };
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
    strip.dataset.mode = state.mode;
    about.textContent = state.full && !document.querySelector('[data-testid="stChatInput"]') ? FULL : ABOUT;
    const used = typeof state.used_today === "number" ? Math.min(1, Math.max(0, state.used_today)) : null;
    fill.style.width = state.mode === "offline" ? "100%" : `${(used ?? 0) * 100}%`;
    if (state.mode === "offline") budget.textContent = REASONS[state.reason] ?? "Offline mode: sample questions work";
    else if (state.mode === "live") budget.textContent = `Model budget used today: ${Math.round((used ?? 0) * 100)}%`;
    else budget.textContent = "";
  }
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 15000);
})();
