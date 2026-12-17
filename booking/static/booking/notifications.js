// Live notifications (new or cancelled appointments). Only while a page of the site is open.
(() => {
  const box = document.getElementById("toasts");
  if (!box || !("WebSocket" in window)) return;
  let attempts = 0;

  function show(text) {
    const toast = document.createElement("div");
    toast.className = "toast";
    const message = document.createElement("p");
    message.textContent = text; // text, never HTML
    const close = document.createElement("button");
    close.type = "button";
    close.className = "secondary";
    close.textContent = "Dismiss";
    close.addEventListener("click", () => toast.remove());
    toast.append(message, close);
    box.append(toast);
    while (box.children.length > 3) box.firstElementChild.remove(); // keep the screen usable
    setTimeout(() => toast.remove(), 15000);
  }

  function connect() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const socket = new WebSocket(`${scheme}://${location.host}/ws/notifications/`);
    let stable;
    socket.onopen = () => { stable = setTimeout(() => { attempts = 0; }, 5000); };
    socket.onmessage = (event) => {
      let data;
      try { data = JSON.parse(event.data); } catch { return; }
      if (data.type === "notification") show(data.text);
    };
    socket.onclose = (event) => {
      clearTimeout(stable);
      if (event.code === 4403) return; // logged out: nothing to wait for
      setTimeout(connect, Math.min(30000, 1000 * 2 ** attempts++) * (0.5 + Math.random())); // jitter: tabs do not reconnect in lockstep
    };
  }

  connect();
})();
