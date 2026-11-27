const sessionsNode = document.querySelector("#sessions");
const emptyNode = document.querySelector("#empty");
const template = document.querySelector("#sessionTemplate");
const healthNode = document.querySelector("#health");
let favoritesOnly = false;

function duration(session) {
  const seconds = Math.max(0, Number(session.end_wall_time_ns - session.start_wall_time_ns) / 1e9);
  const minutes = Math.floor(seconds / 60);
  const remainder = Math.round(seconds % 60).toString().padStart(2, "0");
  return `${minutes}:${remainder}`;
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok && response.status !== 202) throw new Error(`Request failed (${response.status})`);
  return response.json();
}

async function save(sessionId, body) {
  return api(`/api/sessions/${sessionId}`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
}

function renderSession(session) {
  const node = template.content.firstElementChild.cloneNode(true);
  const date = new Date(Number(session.start_wall_time_ns) / 1e6);
  node.querySelector(".session-date").textContent = date.toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
  node.querySelector(".session-title").textContent = session.title || "Untitled improvisation";
  node.querySelector(".duration").textContent = duration(session);
  node.querySelector(".notes-count").textContent = `${session.note_count} notes`;
  node.querySelector(".complete").textContent = session.complete ? "Complete" : "Recovered";
  node.querySelector(".download").href = `/api/sessions/${session.session_id}/midi`;

  const favorite = node.querySelector(".favorite");
  favorite.classList.toggle("on", Boolean(session.favorite));
  favorite.textContent = session.favorite ? "★" : "☆";
  favorite.addEventListener("click", async () => {
    session.favorite = session.favorite ? 0 : 1;
    await save(session.session_id, {favorite: Boolean(session.favorite)});
    favorite.classList.toggle("on", Boolean(session.favorite));
    favorite.textContent = session.favorite ? "★" : "☆";
    if (favoritesOnly && !session.favorite) node.remove();
  });

  const player = node.querySelector(".player");
  const previewState = node.querySelector(".preview-state");
  const play = node.querySelector(".play");
  if (session.audio_path) {
    player.src = `/api/sessions/${session.session_id}/audio`;
    player.classList.remove("hidden");
    play.classList.add("hidden");
  }
  play.addEventListener("click", async () => {
    play.disabled = true;
    previewState.textContent = "Rendering a piano preview…";
    await api(`/api/sessions/${session.session_id}/preview`, {method: "POST"});
    const check = async () => {
      const state = await api(`/api/sessions/${session.session_id}/preview`);
      if (state.state === "ready") {
        player.src = `/api/sessions/${session.session_id}/audio`;
        player.classList.remove("hidden");
        play.classList.add("hidden");
        previewState.textContent = "";
      } else if (state.state === "failed") {
        previewState.textContent = state.error || "Preview rendering failed.";
        play.disabled = false;
      } else {
        window.setTimeout(check, 1200);
      }
    };
    check();
  });

  const form = node.querySelector(".details");
  const title = node.querySelector(".title-input");
  const notes = node.querySelector(".notes-input");
  title.value = session.title || "";
  notes.value = session.notes || "";
  node.querySelector(".edit").addEventListener("click", () => form.classList.remove("hidden"));
  node.querySelector(".cancel").addEventListener("click", () => form.classList.add("hidden"));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const updated = await save(session.session_id, {title: title.value.trim(), notes: notes.value.trim()});
    node.querySelector(".session-title").textContent = updated.title || "Untitled improvisation";
    form.classList.add("hidden");
  });
  return node;
}

async function loadSessions() {
  sessionsNode.replaceChildren();
  const query = favoritesOnly ? "?favorite=true" : "";
  const data = await api(`/api/sessions${query}`);
  emptyNode.classList.toggle("hidden", data.sessions.length !== 0);
  for (const session of data.sessions) sessionsNode.append(renderSession(session));
}

async function loadHealth() {
  try {
    const health = await api("/api/health");
    const recorder = health.recorder || {};
    const devices = recorder.connected_devices?.length || 0;
    if (recorder.state === "running") {
      healthNode.textContent = `Recorder healthy · ${devices} MIDI input${devices === 1 ? "" : "s"}`;
      healthNode.classList.add("healthy");
    } else {
      healthNode.textContent = `Recorder ${recorder.state || "unknown"}`;
      healthNode.classList.remove("healthy");
    }
  } catch {
    healthNode.textContent = "Recorder status unavailable";
  }
}

document.querySelector("#allFilter").addEventListener("click", (event) => {
  favoritesOnly = false;
  document.querySelectorAll(".filter").forEach((item) => item.classList.remove("active"));
  event.currentTarget.classList.add("active");
  loadSessions();
});
document.querySelector("#favoriteFilter").addEventListener("click", (event) => {
  favoritesOnly = true;
  document.querySelectorAll(".filter").forEach((item) => item.classList.remove("active"));
  event.currentTarget.classList.add("active");
  loadSessions();
});
document.querySelector("#refresh").addEventListener("click", () => { loadSessions(); loadHealth(); });

loadSessions().catch((error) => { emptyNode.classList.remove("hidden"); emptyNode.querySelector("p").textContent = error.message; });
loadHealth();
window.setInterval(loadHealth, 15000);
