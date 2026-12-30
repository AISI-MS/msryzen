// Splash screen renderer controller bound strictly to window.msryzenDesktop preload APIs.
"use strict";

const statusMessageEl = document.getElementById("status-message");
const activityBarEl = document.getElementById("activity-bar");
const noticesEl = document.getElementById("notices");
const errorPanelEl = document.getElementById("error-panel");
const errorTextEl = document.getElementById("error-text");
const logPathEl = document.getElementById("log-path");
const retryBtn = document.getElementById("retry-btn");
const openLogsBtn = document.getElementById("open-logs-btn");

const renderNotices = (notices) => {
  noticesEl.replaceChildren();
  noticesEl.hidden = !notices || notices.length === 0;
  if (!notices) {
    return;
  }
  for (const notice of notices) {
    const card = document.createElement("div");
    card.className = "notice";
    const title = document.createElement("h3");
    title.textContent = notice.title || "";
    const detail = document.createElement("p");
    detail.textContent = notice.detail || "";
    card.append(title, detail);
    noticesEl.append(card);
  }
};

const renderStatus = (status) => {
  if (!status) {
    return;
  }
  document.documentElement.dataset.phase = status.phase || "starting";
  statusMessageEl.textContent = status.message || "";
  activityBarEl.hidden = status.phase !== "starting";
  renderNotices(status.notices);

  const isFailed = status.phase === "failed";
  errorPanelEl.hidden = !isFailed;
  if (isFailed) {
    errorTextEl.textContent = status.error || "Unknown startup error.";
    logPathEl.textContent = status.logFile || "";
  }
};

const bridge = window.msryzenDesktop;
if (bridge) {
  bridge.onSplashStatus(renderStatus);
  void bridge.runtimeStatus().then(renderStatus).catch((err) => {
    renderStatus({
      phase: "failed",
      message: "无法读取运行时状态 / Unable to read runtime status",
      error: err && err.message ? err.message : String(err),
      logFile: "",
      notices: [],
    });
  });

  retryBtn.addEventListener("click", () => {
    void bridge.retryStartup();
  });
  openLogsBtn.addEventListener("click", () => {
    void bridge.openLogs();
  });
}
