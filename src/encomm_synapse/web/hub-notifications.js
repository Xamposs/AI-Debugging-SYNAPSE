"use strict";

(() => {
  if (!location.pathname.startsWith("/p/") && location.pathname !== "/") return;
  if ("Notification" in window && Notification.permission === "default" && !localStorage.getItem("synapse-notifications-asked")) {
    localStorage.setItem("synapse-notifications-asked", "1");
    Notification.requestPermission();
  }
  const dialog = document.getElementById("notifications-dialog");
  if (dialog) {
    document.getElementById("notifications-open").addEventListener("click", async () => {
      const settings = await (await fetch("/api/hub/notifications")).json();
      for (const input of dialog.querySelectorAll("[data-kind]")) input.checked = settings[input.dataset.kind];
      dialog.showModal();
    });
    document.getElementById("notifications-close").addEventListener("click", () => dialog.close());
    document.getElementById("notifications-permission").addEventListener("click", () => {
      if ("Notification" in window) Notification.requestPermission();
    });
    dialog.addEventListener("change", async () => {
      const body = {};
      for (const input of dialog.querySelectorAll("[data-kind]")) body[input.dataset.kind] = input.checked;
      await fetch("/api/hub/notifications", {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    });
  }
  function connectHub() {
    const scheme = location.protocol === "https:" ? "wss:" : "ws:";
    const socket = new WebSocket(`${scheme}//${location.host}/api/hub/events`);
    socket.onmessage = (event) => {
      const item = JSON.parse(event.data);
      if (item.type === "count") {
        document.title = item.count ? `(${item.count}) SYNAPSE` : "SYNAPSE";
        return;
      }
      if (!("Notification" in window) || Notification.permission !== "granted") return;
      const key = `synapse-event-${item.project_id}-${item.seq}-${item.problem_id || item.kind}`;
      if (localStorage.getItem(key)) return;
      localStorage.setItem(key, "1");
      const notification = new Notification(item.project_name, {body: item.text, icon: "/static/synapse.png"});
      notification.onclick = () => {
        window.focus();
        location.href = `/p/${encodeURIComponent(item.project_id)}/` + (item.problem_id ? `?problem=${encodeURIComponent(item.problem_id)}` : "");
        notification.close();
      };
    };
    socket.onclose = () => window.setTimeout(connectHub, 3000);
  }
  connectHub();
})();
