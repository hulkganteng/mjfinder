// Dashboard: live countdown to the submit window.
async function load() {
  try {
    const res = await fetch("/health");
    const j = await res.json();
    document.getElementById("countdown").textContent = j.window_state || "—";
  } catch (_) {}
}
setInterval(load, 30000);
load();