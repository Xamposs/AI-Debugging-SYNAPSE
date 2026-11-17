"use strict";

for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("click", (event) => {
    if (event.target !== dialog) return;
    const bounds = dialog.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom) dialog.close();
  });
}

const globalNav = document.getElementById("global-nav");
if (globalNav && window.parent !== window) globalNav.hidden = true;

if (!document.body.classList.contains("hub-page")) {
  const quit = document.getElementById("quit-synapse");
  quit.addEventListener("click", async () => {
    if (!window.confirm("Quit SYNAPSE?")) return;
    quit.textContent = "Stopping…";
    quit.disabled = true;
    try {
      const response = await fetch("/api/shutdown", {method: "POST"});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
    } catch (error) {
      quit.disabled = false;
      quit.textContent = "Quit SYNAPSE";
      window.alert(`Could not quit: ${error.message}`);
    }
  });
}
