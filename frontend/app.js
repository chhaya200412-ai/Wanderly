const $ = (s) => document.querySelector(s);
const state = {
  token: localStorage.getItem("wanderly_token"), user: null,
  destination: "", category: "", q: "", mode: "login",
  openComments: new Set(), editingPost: null, feedSeq: 0
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function toast(message, type = "success") {
  const el = document.createElement("div");
  el.className = `toast ${type}`; el.textContent = message;
  $("#toast-region").append(el);
  setTimeout(() => el.remove(), 3200);
}
async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (state.token) headers.Authorization = "Bearer " + state.token;
  const res = await fetch("/api" + path, { ...opts, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && state.token && !["/login", "/signup", "/me"].some((x) => path.startsWith(x))) sessionExpired();
    const d = data.detail;
    throw new Error(typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg).join("; ") : "Request failed");
  }
  return data;
}

// Authentication
function sessionExpired() {
  state.token = null; state.user = null; state.openComments.clear();
  localStorage.removeItem("wanderly_token");
  renderAuthArea(); loadFeed(); openAuth("login");
  $("#auth-msg").textContent = "Your session expired. Please log in again.";
}
function renderAuthArea() {
  const el = $("#auth-area");
  if (state.user) {
    el.innerHTML = `<span class="welcome-user">Hello, <b>${esc(state.user.username)}</b></span><button id="logout" class="button-outline">Log out</button>`;
    $("#logout").onclick = logout;
    $("#composer").classList.remove("hidden");
  } else {
    el.innerHTML = `<button id="open-auth" class="button-dark">Join the community ↗</button>`;
    $("#open-auth").onclick = () => openAuth("login");
    $("#composer").classList.add("hidden");
  }
}
function openAuth(mode) {
  state.mode = mode;
  $("#auth-title").textContent = mode === "login" ? "Welcome back." : "Create your account.";
  $("#a-submit").textContent = mode === "login" ? "Log in" : "Create account";
  $("#a-switch").textContent = mode === "login" ? "New here? Create an account" : "Already a member? Log in";
  $("#auth-msg").textContent = "";
  $("#a-pass").setAttribute("autocomplete", mode === "login" ? "current-password" : "new-password");
  $("#auth-modal").classList.remove("hidden");
  $("#a-user").focus();
}
async function submitAuth() {
  try {
    const body = JSON.stringify({ username: $("#a-user").value.trim(), password: $("#a-pass").value });
    const data = await api(state.mode === "login" ? "/login" : "/signup", { method: "POST", body });
    state.token = data.token; localStorage.setItem("wanderly_token", data.token);
    state.user = data.user; $("#auth-modal").classList.add("hidden"); $("#a-pass").value = "";
    renderAuthArea(); await loadFeed(); toast(state.mode === "login" ? "Welcome back!" : "Your Wanderly account is ready.");
  } catch (e) { $("#auth-msg").textContent = e.message; }
}
async function logout() {
  try { await api("/logout", { method: "POST" }); } catch (e) { toast(e.message, "error"); }
  state.token = null; state.user = null; state.openComments.clear();
  localStorage.removeItem("wanderly_token"); renderAuthArea(); await loadFeed(); toast("You’ve been logged out.");
}

// Feed and posts
async function loadFeed() {
  const seq = ++state.feedSeq;
  try {
    const qs = new URLSearchParams({ destination: state.destination, category: state.category, q: state.q });
    const posts = await api("/posts?" + qs);
    if (seq !== state.feedSeq) return;   // a newer filter/search already replaced this request
    $("#feed").innerHTML = posts.length ? posts.map(postHtml).join("") :
      `<div class="empty-state"><span>✳</span><h3>No stories found just yet.</h3><p>Try another filter, or be the first to share a travel note.</p></div>`;
    for (const id of state.openComments) {
      const card = $(`.post[data-id="${id}"]`);
      if (card) await showComments(card, id);
    }
  } catch (e) { if (seq !== state.feedSeq) return; $("#feed").innerHTML = `<div class="card msg">${esc(e.message)}</div>`; }
}
function postHtml(p) {
  const own = state.user && Number(p.user_id) === Number(state.user.id);
  return `<article class="card post" data-id="${p.id}">
    <div class="post-topline"><span class="post-destination">⌖ ${esc(p.destination)}</span><span class="post-date">${p.updated_at ? "UPDATED STORY" : "COMMUNITY NOTE"}</span></div>
    <h3>${esc(p.title)}</h3>
    <div class="post-byline">A note by <b>${esc(p.username)}</b> <span>·</span> <span class="category-label">${esc(p.category)}</span></div>
    <p class="post-body">${esc(p.body)}</p>
    <div class="post-tags">${(p.tags || []).map((t) => `<span>#${esc(t)}</span>`).join("")}</div>
    <div class="post-actions">
      <button class="like-btn ${p.liked_by_me ? "liked" : ""}" aria-label="Like post">♡ <span>${p.like_count}</span> <small>appreciate</small></button>
      <button class="cmt-btn">☷ <span>${p.comment_count}</span> <small>conversation</small></button>
      ${own ? `<span class="action-spacer"></span><button class="edit-btn">Edit</button><button class="delete-btn">Delete</button>` : ""}
    </div>
    <div class="edit-area hidden"></div>
    <div class="comments hidden"></div>
  </article>`;
}
async function showComments(card, id) {
  const box = card.querySelector(".comments");
  try { renderComments(box, id, await api(`/posts/${id}/comments`)); }
  catch (e) { toast(e.message, "error"); }
}
async function onFeedClick(e) {
  const card = e.target.closest(".post");
  if (!card) return;
  const id = card.dataset.id;
  if (e.target.closest(".like-btn")) {
    if (!state.user) return openAuth("login");
    const btn = e.target.closest(".like-btn");
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      const r = await api(`/posts/${id}/like`, { method: "POST" });
      btn.classList.toggle("liked", r.liked);
      btn.querySelector("span").textContent = r.likes;
    } catch (err) { toast(err.message, "error"); }
    finally { btn.disabled = false; }
  } else if (e.target.closest(".cmt-btn")) {
    const box = card.querySelector(".comments");
    if (state.openComments.has(id)) { state.openComments.delete(id); box.classList.add("hidden"); }
    else { state.openComments.add(id); await showComments(card, id); }
  } else if (e.target.closest(".cmt-send")) {
    const box = card.querySelector(".comments"), input = box.querySelector("input");
    if (!input.value.trim()) return;
    try {
      const list = await api(`/posts/${id}/comments`, { method: "POST", body: JSON.stringify({ body: input.value.trim() }) });
      renderComments(box, id, list); toast("Comment added.");
      await refreshPostCounts(id);
    } catch (err) { toast(err.message, "error"); }
  } else if (e.target.closest(".edit-btn")) {
    openEditForm(card);
  } else if (e.target.closest(".delete-btn")) {
    if (!confirm("Delete this story permanently? Its likes and comments will also be removed.")) return;
    try { await api(`/posts/${id}`, { method: "DELETE" }); state.openComments.delete(id); await refreshAll(); toast("Story deleted."); }
    catch (err) { toast(err.message, "error"); }
  } else if (e.target.closest(".save-edit")) {
    await saveEdit(card);
  } else if (e.target.closest(".cancel-edit")) {
    card.querySelector(".edit-area").classList.add("hidden");
  } else if (e.target.closest(".comment-delete")) {
    const commentId = e.target.closest(".comment").dataset.commentId;
    if (!confirm("Delete your comment?")) return;
    try { const list = await api(`/comments/${commentId}`, { method: "DELETE" }); await showComments(card, id); await refreshPostCounts(id); toast("Comment deleted."); }
    catch (err) { toast(err.message, "error"); }
  }
}
async function refreshPostCounts(id) {
  const updated = await api(`/posts/${id}`);
  const card = $(`.post[data-id="${id}"]`);
  if (!card) return;
  card.querySelector(".like-btn span").textContent = updated.like_count;
  card.querySelector(".cmt-btn span").textContent = updated.comment_count;
}
function openEditForm(card) {
  const id = card.dataset.id;
  if (state.editingPost && state.editingPost !== id) {
    const previous = $(`.post[data-id="${state.editingPost}"] .edit-area`);
    if (previous) previous.classList.add("hidden");
  }
  state.editingPost = id;
  const title = card.querySelector("h3").textContent;
  const body = card.querySelector(".post-body").textContent;
  const destination = card.querySelector(".post-destination").textContent.replace(/^⌖\s*/, "");
  const category = card.querySelector(".category-label").textContent;
  const tags = [...card.querySelectorAll(".post-tags span")].map((x) => x.textContent.replace(/^#/, "")).join(", ");
  const area = card.querySelector(".edit-area");
  area.innerHTML = `<div class="edit-form"><div class="section-kicker">EDIT YOUR STORY</div>
    <input class="edit-title" value="${esc(title)}" maxlength="120">
    <div class="row"><input class="edit-dest" value="${esc(destination)}" maxlength="60"><select class="edit-cat">${$("#p-cat").innerHTML}</select></div>
    <textarea class="edit-body" rows="4">${esc(body)}</textarea><input class="edit-tags" value="${esc(tags)}">
    <div class="row"><button class="button-dark save-edit">Save changes</button><button class="button-outline cancel-edit">Cancel</button></div><div class="msg edit-msg"></div></div>`;
  area.querySelector(".edit-cat").value = category;
  area.classList.remove("hidden");
}
async function saveEdit(card) {
  const area = card.querySelector(".edit-area");
  const payload = {
    title: area.querySelector(".edit-title").value.trim(),
    body: area.querySelector(".edit-body").value.trim(),
    destination: area.querySelector(".edit-dest").value.trim(),
    category: area.querySelector(".edit-cat").value,
    tags: area.querySelector(".edit-tags").value.split(",")
  };
  try {
    await api(`/posts/${card.dataset.id}`, { method: "PUT", body: JSON.stringify(payload) });
    state.editingPost = null; await loadDestinations(); await refreshAll(); toast("Your story has been updated.");
  } catch (e) { area.querySelector(".edit-msg").textContent = e.message; }
}
function renderComments(box, id, list) {
  box.classList.remove("hidden");
  box.innerHTML = `<div class="comments-heading">THE CONVERSATION <span>${list.length} ${list.length === 1 ? "reply" : "replies"}</span></div>` +
    (list.length ? list.map((c) => `<div class="comment" data-comment-id="${c.id}"><div><b>${esc(c.username)}</b><p>${esc(c.body)}</p></div>${state.user && Number(c.user_id) === Number(state.user.id) ? `<button class="comment-delete" aria-label="Delete comment">×</button>` : ""}</div>`).join("") : `<p class="muted">No comments yet. Start the conversation.</p>`) +
    (state.user ? `<div class="comment-compose"><input placeholder="Add a thoughtful comment..." maxlength="1000"><button class="button-dark cmt-send">Send ↗</button></div>` : `<div class="muted">Log in to join the conversation.</div>`);
}

// Composer and AI suggestions
async function suggestTags() {
  const note = $("#suggest-note"); note.textContent = "Finding useful tags...";
  try {
    const r = await api("/ai/suggest-tags", { method: "POST", body: JSON.stringify({
      title: $("#p-title").value, body: $("#p-body").value, destination: $("#p-dest").value }) });
    $("#p-cat").value = r.category; $("#p-tags").value = r.tags.join(", ");
    note.textContent = r.source === "llm" ? "✦ Suggested by AI" : "Suggested by keyword rules";
  } catch (e) { note.textContent = e.message; }
}
async function createPost() {
  const msg = $("#composer-msg"); msg.textContent = "";
  try {
    await api("/posts", { method: "POST", body: JSON.stringify({
      title: $("#p-title").value, body: $("#p-body").value, destination: $("#p-dest").value,
      category: $("#p-cat").value, tags: $("#p-tags").value.split(",") }) });
    ["#p-title", "#p-body", "#p-tags"].forEach((s) => { $(s).value = ""; });
    $("#suggest-note").textContent = ""; await loadDestinations(); await refreshAll(); toast("Your travel note is published.");
  } catch (e) { msg.textContent = e.message; }
}

// Destination intelligence and listings
async function loadDestinationPanels() {
  const sum = $("#summary-card");
  if (state.destination) {
    try {
      const s = await api(`/destinations/${encodeURIComponent(state.destination)}/summary`);
      const list = (a) => a.length ? `<ul>${a.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<div class="muted">Not enough posts yet.</div>`;
      sum.innerHTML = `<div class="section-kicker">COMMUNITY INTELLIGENCE</div><h3>${esc(s.destination)}</h3>
        <p class="muted">A snapshot from ${s.post_count} community post(s)</p><h5>Worth knowing</h5>${list(s.top_tips)}
        <h5>Common mistakes</h5>${list(s.common_mistakes)}<h5>Best season</h5><p>${esc(s.best_season)}</p>
        <h5>Budget notes</h5><p>${esc(s.budget_range)}</p>
        <div class="source">${s.source === "llm" ? "Generated from community posts" : "Rule-based community summary"}</div>`;
      sum.classList.remove("hidden");
    } catch (e) { sum.innerHTML = `<p class="muted">${esc(e.message)}</p>`; sum.classList.remove("hidden"); }
  } else sum.classList.add("hidden");
  try {
    const items = await api("/listings?destination=" + encodeURIComponent(state.destination));
    $("#listings-card").innerHTML = `<div class="section-kicker">CURATED FOR THE CURIOUS</div><h3>Stay a little longer.</h3>` +
      (items.length ? items.map((l) => `<div class="listing"><div class="listing-kind">${esc(l.kind)}</div><b>${esc(l.name)}</b>${l.sponsored ? '<span class="badge">Sponsored</span>' : ""}
       <p>${esc(l.destination)} · ${esc(l.description)}</p><strong>${esc(l.price_text)}</strong>
       <a href="${esc(l.affiliate_url)}" target="_blank" rel="sponsored noopener">Explore option ↗</a></div>`).join("") : `<div class="muted">No recommendations for this destination yet.</div>`) +
      `<div class="source">Demo listings. Sponsored links are labelled.</div>`;
  } catch (e) { $("#listings-card").innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}

// Filters and startup
// The posts feed changes often (filters, likes); the side panels (AI summary, listings)
// only need refreshing when the destination or the set of posts changes.
function refreshAll() { return Promise.all([loadFeed(), loadDestinationPanels()]); }
async function loadDestinations() {
  const d = await api("/destinations");
  $("#dest-list").innerHTML = d.map((x) => `<option value="${esc(x.destination)}">`).join("");
}
function renderChips(cats) {
  $("#chips").innerHTML = cats.map((c) => `<button class="chip ${state.category === c ? "active" : ""}" data-c="${esc(c)}">${esc(c.replace("-", " "))}</button>`).join("");
  $("#p-cat").innerHTML = cats.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
}
async function init() {
  try {
    const cats = await api("/categories"); renderChips(cats);
    $("#chips").onclick = (e) => {
      const c = e.target.closest("[data-c]")?.dataset.c; if (!c) return;
      state.category = state.category === c ? "" : c; renderChips(cats); loadFeed();
    };
    $("#feed").onclick = onFeedClick;
    $("#dest-filter").onchange = (e) => { state.destination = e.target.value.trim(); refreshAll(); };
    let t; $("#search").oninput = (e) => { clearTimeout(t); t = setTimeout(() => { state.q = e.target.value.trim(); loadFeed(); }, 300); };
    $("#clear-filters").onclick = () => {
      Object.assign(state, { destination: "", category: "", q: "" });
      $("#dest-filter").value = ""; $("#search").value = ""; renderChips(cats); refreshAll();
    };
    $("#suggest-btn").onclick = suggestTags; $("#post-btn").onclick = createPost;
    $("#a-submit").onclick = submitAuth; $("#a-switch").onclick = () => openAuth(state.mode === "login" ? "signup" : "login");
    $("#a-close").onclick = () => $("#auth-modal").classList.add("hidden");
    $("#auth-modal").addEventListener("click", (e) => { if (e.target.id === "auth-modal") $("#auth-modal").classList.add("hidden"); });
    $("#a-pass").addEventListener("keydown", (e) => { if (e.key === "Enter") submitAuth(); });
    if (state.token) { try { state.user = await api("/me"); } catch { state.token = null; localStorage.removeItem("wanderly_token"); } }
    renderAuthArea(); await loadDestinations(); await refreshAll();
    api("/meta").then((m) => { if (m.demo_login) $("#demo-note").classList.remove("hidden"); }).catch(() => {});
  } catch (e) { $("#feed").innerHTML = `<div class="card msg">Could not load Wanderly: ${esc(e.message)}</div>`; }
}
init();
