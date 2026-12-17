// Live chat: new messages arrive over a WebSocket. Without it the form still posts normally.
(() => {
  const root = document.getElementById("chat");
  const form = document.getElementById("chat-form");
  if (!root || !form || !("WebSocket" in window)) return;
  const list = document.getElementById("messages");
  const input = form.querySelector("textarea");
  const status = document.getElementById("chat-status");
  const me = Number(root.dataset.userId);
  // en-GB + h23 matches the server's "17 Dec, 14:05"; a bad timezone falls back to the browser's
  const options = { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
  let timeFormat;
  try {
    timeFormat = new Intl.DateTimeFormat("en-GB", { ...options, timeZone: root.dataset.timezone });
  } catch {
    timeFormat = new Intl.DateTimeFormat("en-GB", options);
  }
  let lastId = Number(root.dataset.lastId) || 0;
  let socket = null;
  let attempts = 0;
  let pending = null; // the text we sent and wait to see back; it stays in the box until then

  const nearBottom = () => window.innerHeight + window.scrollY >= document.body.scrollHeight - 80;

  function add(m) {
    if (m.id <= lastId) return; // already shown, e.g. resent after a reconnect
    lastId = m.id;
    const follow = nearBottom();
    document.getElementById("chat-empty")?.remove();
    const item = document.createElement("li");
    item.className = m.sender_id === me ? "mine" : "theirs";
    const meta = document.createElement("div");
    meta.className = "meta";
    const time = document.createElement("time");
    time.dateTime = m.created_at;
    time.textContent = timeFormat.format(new Date(m.created_at));
    meta.append(`${m.sender} · `, time);
    const text = document.createElement("p");
    text.textContent = m.text; // text, never HTML
    item.append(meta, text);
    list.append(item);
    if (m.sender_id === me && m.text === pending) {
      input.value = ""; // saved on the server: now it is safe to clear the box
      pending = null;
    }
    status.textContent = "";
    if (follow) item.scrollIntoView({ block: "nearest" }); // do not yank someone reading older messages
  }

  function connect() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const current = new WebSocket(`${scheme}://${location.host}/ws/appointments/${root.dataset.appointmentId}/chat/?after=${lastId}`);
    socket = current;
    let stable;
    current.onopen = () => {
      status.textContent = "";
      stable = setTimeout(() => { attempts = 0; }, 5000); // reset the backoff only for a connection that holds
    };
    current.onmessage = (event) => {
      let data;
      try { data = JSON.parse(event.data); } catch { return; }
      if (data.type === "message") add(data);
      else if (data.type === "error") { status.textContent = data.message; pending = null; } // text stays in the box
    };
    current.onclose = (event) => {
      clearTimeout(stable);
      socket = null;
      if (event.code === 4403) {
        status.textContent = "This chat is not available any more. Reload the page or log in again.";
        return; // reconnecting will not help
      }
      status.textContent = "Connection lost. Reconnecting…";
      setTimeout(connect, Math.min(30000, 1000 * 2 ** attempts++) * (0.5 + Math.random())); // jitter
    };
  }

  form.addEventListener("submit", (event) => {
    if (!socket || socket.readyState !== WebSocket.OPEN) return; // a normal POST instead
    event.preventDefault();
    const text = input.value.trim();
    if (!text) {
      status.textContent = "Write a message first.";
      return;
    }
    pending = text;
    socket.send(JSON.stringify({ text }));
  });

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) form.requestSubmit(); // Enter alone: new line
  });

  connect();
})();
