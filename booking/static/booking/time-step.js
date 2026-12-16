// Up/Down arrows move a half-hour time field by 30 minutes,
// carrying into the hour (09:30 -> 10:00). Without this, browsers step the focused part only.
(() => {
  const STEP = 30;
  const toMinutes = (v) => { const [h, m] = v.split(":").map(Number); return h * 60 + m; };
  const pad = (n) => String(n).padStart(2, "0");

  function move(input, delta) {
    const min = input.min ? toMinutes(input.min) : 0;
    const max = input.max ? toMinutes(input.max) : 24 * 60 - STEP;
    const current = input.value ? toMinutes(input.value) : null;
    const start = input.min ? min : 9 * 60; // an empty field starts at its earliest time, or 09:00
    const next = current === null ? start : Math.min(max, Math.max(min, current + delta));
    input.value = `${pad(Math.floor(next / 60))}:${pad(next % 60)}`;
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  document.addEventListener("keydown", (event) => {
    const input = event.target;
    if (!input.matches?.("input.half-hour") || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
    if (event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    move(input, event.key === "ArrowUp" ? STEP : -STEP);
  });
})();
