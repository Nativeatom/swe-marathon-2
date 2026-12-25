"use strict";

/** Local UI state. The session token remains in this browser tab only. */
const state = {
  token: sessionStorage.getItem("peertube_local_token") || "",
  user: null,
  channel: null,
  videos: [],
  following: [],
  profile: null,
  liveId: null,
  liveDirectory: null,
  selected: null,
  videoInteractions: null,
  videoInteractionRequest: 0,
  videoReply: null,
  videoInteractionBusy: false,
  privateObjectUrl: null,
  authMode: "login",
  refreshTimer: null,
};

// Older local demo processes serve the shared UI but lack the browser publisher.
const legacyDemo = ["8768", "8769"].includes(location.port) && typeof setupBroadcastUI !== "function";

/** Return a required page element by its stable ID. @param {string} id @returns {HTMLElement} */
function element(id) {
  const found = document.getElementById(id);
  if (!found) throw new Error(`Missing UI element: ${id}`);
  return found;
}

/** Show a short success or failure notice for an API action. @param {string} message @param {boolean} error @returns {void} */
function notice(message, error = false) {
  const box = element("notice");
  box.textContent = message;
  box.classList.toggle("error", error);
  box.hidden = false;
  clearTimeout(notice.timer);
  notice.timer = setTimeout(() => { box.hidden = true; }, 5000);
}

/** Call the same-origin JSON API and reject non-2xx responses with its public error. @param {string} path @param {RequestInit} options @returns {Promise<any>} */
async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (state.token && !headers.has("Authorization")) headers.set("Authorization", `Bearer ${state.token}`);
  if (options.body && typeof options.body === "string") headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers });
  const raw = await response.text();
  let data = {};
  if (raw) {
    try { data = JSON.parse(raw); } catch { throw new Error(`HTTP ${response.status}: invalid JSON response`); }
  }
  if (!response.ok) throw Object.assign(new Error(data.error || `HTTP ${response.status}`), {status: response.status});
  return data;
}

/** Select one workspace panel and update navigation. @param {string} name @returns {void} */
function showView(name) {
  if (legacyDemo && ["following", "followers", "broadcast"].includes(name)) {
    location.assign("http://127.0.0.1:8771/app?view=" + name);
    return;
  }
  if (name !== "liveWatch" && broadcast) endBroadcast();
  if (name !== "liveWatch" && state.liveId !== null) closeLive();
  if (name !== "lives") state.liveDirectory = null;
  if (name !== "profile" && state.profile) {
    state.profile = null;
    element("profileChannels").replaceChildren();
  }
  if (name === "lives") history.replaceState(null, "", "/lives");
  else if (["broadcast", "followers", "following"].includes(name)) history.replaceState(null, "", "/app?view=" + name);
  else if (name !== "profile" && (location.pathname === "/lives" || location.pathname.startsWith("/users/") || location.search)) history.replaceState(null, "", "/app");
  if (name !== "watch") element("player").pause();
  for (const view of ["browse", "watch", "channel", "upload", "lives", "following", "followers", "broadcast", "profile", "liveWatch"]) element(`${view}View`).hidden = view !== name;
  document.querySelectorAll("[data-view]").forEach(button => button.classList.toggle("active", button.dataset.view === name));
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/** Format seconds from video metadata for cards and details. @param {number|null|undefined} seconds @returns {string} */
function duration(seconds) {
  if (!Number.isFinite(seconds)) return "Processing";
  const total = Math.floor(seconds);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

/** Update the top bar with the active account or login action. @returns {void} */
function renderAccount() {
  element("authButton").textContent = state.user ? `${state.user.username} · Sign out` : "Sign in / Register";
}

/** Probe server readiness without changing any account or channel state. @returns {Promise<void>} */
async function refreshHealth() {
  const badge = element("healthBadge");
  try {
    await api("/health");
    badge.textContent = "Server online";
    badge.className = "health-badge good";
  } catch {
    badge.textContent = "Server unavailable";
    badge.className = "health-badge bad";
  }
}

/** Restore a tab session, clearing an expired token before other requests. @returns {Promise<void>} */
async function restoreAccount() {
  if (!state.token) { renderAccount(); return; }
  try { state.user = await api("/api/me"); }
  catch { state.token = ""; sessionStorage.removeItem("peertube_local_token"); }
  renderAccount();
}

/** Create one DOM node with safe text content and optional CSS class. @param {string} tag @param {string} text @param {string} className @returns {HTMLElement} */
function node(tag, text = "", className = "") {
  const result = document.createElement(tag);
  result.textContent = text;
  if (className) result.className = className;
  return result;
}

/** Render the current channel's name, ownership controls, and public link. @returns {void} */
function renderChannel() {
  const channel = state.channel;
  element("channelSummary").textContent = channel ? `${channel.name} · ID ${channel.id} · Owner ${channel.owner_id}` : "No channel selected.";
  element("channelHint").textContent = channel ? `Viewing ${channel.name}. Enter another ID to switch channels.` : "Enter a channel ID or create a channel in Channels.";
  element("videoHeading").textContent = channel ? `Videos from ${channel.name}` : "Channel videos";
  element("renameInput").value = channel?.name || "";
  element("renameChannelForm").hidden = !channel || channel.owner_id !== state.user?.id;
  const link = element("publicChannelLink");
  link.hidden = !channel;
  if (channel) link.href = `/channels/${channel.id}`;
  renderFollowButton();
}

/** Reflect the current channel's subscription state for the signed-in viewer. @returns {void} */
function renderFollowButton() {
  const liveButton = element("followLiveChannel");
  const channelId = Number(liveButton.dataset.channelId);
  liveButton.hidden = !state.user || !channelId || Number(liveButton.dataset.ownerId) === state.user.id;
  liveButton.textContent = state.following.some(item => item.id === channelId) ? "Unfollow" : "Follow channel";
  const button = element("followButton");
  const channel = state.channel;
  button.hidden = !channel || !state.user || channel.owner_id === state.user.id;
  const follows = channel && state.following.some(item => item.id === channel.id);
  button.textContent = follows ? "Unfollow" : "Follow channel";
  button.className = follows ? "button subtle" : "button primary";
}

function profileLink(userId, label) {
  const link = node("a", label, "profile-link");
  link.href = "/users/" + userId;
  return link;
}

/** Render the account's channel subscriptions and navigation to their videos. @returns {void} */
function renderFollowing() {
  const list = element("followingList");
  list.replaceChildren();
  if (!state.user || !state.following.length) {
    list.append(node("div", state.user ? "You have not followed any channels yet." : "Sign in to view your following list.", "empty card"));
    return;
  }
  for (const channel of state.following) {
    const row = node("article", "", "card following-row");
    const info = profileLink(channel.owner_id, "");
    info.append(node("h3", channel.name), node("p", `@${channel.owner_username} · Channel ${channel.id}`, "muted"));
    const actions = node("div", "", "follow-actions");
    actions.dataset.channelId = channel.id;
    const open = node("button", "View videos", "button dark");
    open.addEventListener("click", async () => {
      try { await loadChannel(channel.id); showView("browse"); }
      catch (error) { notice(error.message, true); }
    });
    const unfollow = node("button", "Unfollow", "button subtle");
    unfollow.addEventListener("click", () => changeFollow(channel.id, false, unfollow));
    actions.append(open, unfollow);
    row.append(info, actions);
    list.append(row);
  }
}

/** Retrieve only the current account's subscriptions and redraw the controls. @returns {Promise<void>} */
async function refreshFollowing() {
  const token = state.token;
  const following = state.user ? (await api("/api/me/following")).data : [];
  if (token !== state.token) return;
  state.following = following;
  renderFollowing();
  renderFollowButton();
  if (!element("followingView").hidden) await refreshFollowingLives();
  if (!element("profileView").hidden && state.profile) {
    renderProfile();
    await refreshFollowingLives();
  }
}

function renderRoomLinks(actions, rooms) {
  const active = rooms.filter(room => room.status === "active");
  const latest = rooms.find(room => room.replay_id && room.owner_id === state.user?.id);
  const visible = active.length ? active : latest ? [latest] : [];
  const prior = [...actions.querySelectorAll(".watch-followed")];
  if (prior.map(b => b.dataset.room + b.dataset.status).join() === visible.map(r => r.id + r.status).join()) return;
  prior.forEach(b => b.remove());
  for (const room of visible) {
    const label = room.status === "active" ? "Watch live" : "Watch replay";
    const button = node("button", label + " · " + room.title, "button primary watch-followed");
    button.dataset.room = room.id;
    button.dataset.status = room.status;
    button.addEventListener("click", () => room.replay_id ? openVideo(room.replay_id) : openLive(room.id));
    actions.prepend(button);
  }
}

async function refreshFollowingLives() {
  const panel = element("profileView").hidden ? element("followingList") : element("profileChannels");
  const targets = panel.querySelectorAll("[data-channel-id]");
  if (!targets.length) return;
  const token = state.token;
  const rooms = (await api("/api/lives")).data;
  if (token !== state.token) return;
  for (const actions of targets) {
    renderRoomLinks(actions, rooms.filter(room => room.channel_id === Number(actions.dataset.channelId)));
  }
}

async function openProfile(id) {
  const profile = await api("/api/users/" + id);
  state.profile = profile;
  showView("profile");
  renderProfile();
  await refreshFollowingLives();
}

function renderProfile() {
  const profile = state.profile;
  element("profileName").textContent = "@" + profile.username;
  const list = element("profileChannels");
  list.replaceChildren();
  if (!profile.channels.length) {
    list.append(node("p", "No channels yet.", "empty card"));
    return;
  }
  for (const channel of profile.channels) {
    const card = node("article", "", "card");
    const actions = node("div", "", "follow-actions");
    actions.dataset.channelId = channel.id;
    const videos = node("button", "View videos", "button dark");
    videos.addEventListener("click", async () => {
      try { await loadChannel(channel.id); showView("browse"); }
      catch (error) { notice(error.message, true); }
    });
    actions.append(videos);
    if (state.user && state.user.id !== profile.id) {
      const following = state.following.some(item => item.id === channel.id);
      const button = node("button", following ? "Unfollow" : "Follow channel", "button subtle");
      button.addEventListener("click", () => changeFollow(channel.id, !following, button));
      actions.append(button);
    }
    card.append(node("h2", channel.name), actions);
    list.append(card);
  }
}

/** Change a channel subscription using the authenticated session. @param {number} id @param {boolean} follow @param {HTMLButtonElement} button @returns {Promise<void>} */
async function changeFollow(id, follow, button) {
  if (!state.user) return;
  const room = livePlayback.room;
  const restricted = room?.audience === "followers" && room.channel_id === id && state.liveId === room.id;
  button.disabled = true;
  if (restricted && !follow) restrictLivePlayback("Updating your subscription…");
  try {
    await api(`/api/channels/${id}/follow`, { method: follow ? "PUT" : "DELETE" });
    if (restricted && !follow && state.liveId === room.id) {
      state.following = state.following.filter(channel => channel.id !== id);
      restrictLivePlayback("Follow this channel to watch this live stream.");
    }
    await refreshFollowing();
    if (restricted && follow && state.liveId === room.id) await restartLive();
    notice(follow ? "Channel followed" : "Channel unfollowed");
  } catch (error) {
    if (restricted && state.liveId === room.id) await restartLive();
    notice(error.message, true);
  }
  finally { button.disabled = false; }
}

/** Read one channel and its visible videos and live records by ID. @param {number} id @returns {Promise<void>} */
async function loadChannel(id) {
  const channel = await api(`/api/channels/${id}`);
  state.channel = channel;
  localStorage.setItem("peertube_local_channel", String(id));
  element("channelInput").value = String(id);
  renderChannel();
  await refreshVideos();
}

/** Build a video card without inserting untrusted title text as HTML. @param {object} video @returns {HTMLElement} */
function videoCard(video) {
  const card = node("button", "", "video-card");
  card.type = "button";
  const thumb = node("div", "", "thumb");
  if (video.status === "ready" && video.privacy === "public" && video.thumbnail_url) {
    const image = document.createElement("img");
    image.src = video.thumbnail_url;
    image.alt = `Thumbnail for ${video.title}`;
    image.loading = "lazy";
    thumb.append(image);
  } else thumb.append(node("span", "▶", "thumb-placeholder"));
  thumb.append(node("span", video.status === "ready" ? duration(video.metadata?.duration) : video.status, "thumb-status"));
  card.append(thumb, node("div", video.title, "video-title"), node("div", `${video.privacy === "private" ? "Private · " : ""}${video.status} · ID ${video.id.slice(0, 8)}`, "video-subtitle"));
  card.addEventListener("click", () => openVideo(video.id));
  return card;
}

/** Draw the current channel list after a fetch or search input change. @returns {void} */
function renderVideos() {
  const query = element("searchInput").value.trim().toLocaleLowerCase();
  const visible = state.videos.filter(video => video.title.toLocaleLowerCase().includes(query) || video.id.includes(query));
  element("videoGrid").replaceChildren(...visible.map(videoCard));
  element("videoCount").textContent = `${visible.length} video${visible.length === 1 ? '' : 's'}`;
  element("videoEmpty").hidden = visible.length > 0;
  element("videoEmpty").textContent = state.channel ? (query ? "No matching videos." : "No visible videos in this channel.") : "Open a channel to see its videos.";
}

/** Fetch visible videos for the selected channel. @returns {Promise<void>} */
async function refreshVideos() {
  if (!state.channel) { state.videos = []; renderVideos(); return; }
  const result = await api(`/api/channels/${state.channel.id}/videos`);
  state.videos = result.data;
  renderVideos();
}

/** Show the public directory even when the viewer arrived by a direct room link. */
async function refreshLives() {
  const target = element("liveList");
  const result = await api("/api/lives");
  const snapshot = JSON.stringify(result.data);
  if (snapshot === state.liveDirectory) return;
  state.liveDirectory = snapshot;
  if (!result.data.length) {
    target.textContent = "No live streams yet.";
    return;
  }
  const previous = new Map(Array.from(target.children, card => [card.dataset.liveId, card]));
  const cards = result.data.map(live => {
    const card = node("button", "", "video-card live-item");
    card.type = "button";
    card.dataset.liveId = live.id;
    const preview = node("div", "", "thumb");
    preview.append(node("span", "▶", "thumb-placeholder"));
    if (live.thumbnail_url) {
      const old = previous.get(String(live.id));
      const image = (live.status !== "active" && old?.querySelector("img")) || document.createElement("img");
      image.alt = "";
      image.loading = "lazy";
      image.onerror = () => image.remove();
      if (live.audience === "followers") {
        if (!image.src) loadLiveThumbnail(image, live.thumbnail_url);
      } else if (image.getAttribute("src") !== live.thumbnail_url) image.src = live.thumbnail_url;
      preview.append(image);
    }
    const label = live.replay_id ? "REPLAY" : live.status === "active" ? "LIVE" : live.status;
    preview.append(node("span", label, "thumb-status " + live.status));
    card.append(preview, node("div", live.title, "video-title"),
      node("div", "@" + live.owner_username + " · " + live.channel_name + (live.audience === "followers" ? " · Followers only" : ""), "video-subtitle"));
    card.addEventListener("click", () => openLive(live.id));
    return card;
  });
  target.replaceChildren(...cards);
}

async function loadLiveThumbnail(image, url) {
  try {
    const bytes = await mediaBytes(url);
    const src = URL.createObjectURL(new Blob([bytes], {type:"image/jpeg"}));
    image.onload = () => URL.revokeObjectURL(src);
    image.src = src;
  } catch { image.remove(); }
}

/** Release any private media Blob URL before changing the selected video. @returns {void} */
function clearPrivateObject() {
  if (state.privateObjectUrl) URL.revokeObjectURL(state.privateObjectUrl);
  state.privateObjectUrl = null;
  element("player").removeAttribute("src");
  element("player").load();
}

/** Reset the comment composer and selected reply when changing videos or accounts. */
function resetVideoReply() {
  state.videoReply = null;
  element("videoReplyTarget").hidden = true;
  element("videoCommentForm").reset();
}

/** Render controls and flat comment threads using only safe text nodes. */
function renderVideoInteractions(result) {
  state.videoInteractions = result;
  const signedIn = Boolean(state.user);
  for (const [id, rating, label, count] of [
    ["videoUpvoteButton", "like", "↑ Upvote", result.upvotes],
    ["videoDownvoteButton", "dislike", "↓ Downvote", result.downvotes],
  ]) {
    const button = element(id);
    button.textContent = label + " · " + count;
    button.setAttribute("aria-pressed", String(result.rating === rating));
    button.disabled = !signedIn || state.videoInteractionBusy;
  }
  element("videoSignInHint").hidden = signedIn;
  element("videoCommentForm").hidden = !signedIn;
  element("videoCommentHeading").textContent = result.comments.length + (result.comments.length === 1 ? " Comment" : " Comments");
  const list = element("videoComments");
  list.replaceChildren();
  if (!result.comments.length) list.append(node("p", "No comments yet.", "muted"));
  const replies = new Map();
  for (const comment of result.comments) {
    if (comment.parent_id !== null) {
      if (!replies.has(comment.parent_id)) replies.set(comment.parent_id, []);
      replies.get(comment.parent_id).push(comment);
    }
  }
  function commentRow(comment) {
    const row = node("article", "", "video-comment" + (comment.parent_id === null ? "" : " reply"));
    row.dataset.commentId = comment.id;
    const heading = node("div", "", "video-comment-header");
    heading.append(node("strong", "@" + comment.username), node("small", new Date(comment.created_at * 1000).toLocaleString()));
    const actions = node("div", "", "video-comment-actions");
    if (signedIn) {
      const reply = node("button", "Reply", "text-button");
      reply.addEventListener("click", () => {
        state.videoReply = comment.parent_id ?? comment.id;
        element("videoReplyLabel").textContent = "Replying to @" + comment.username;
        element("videoReplyTarget").hidden = false;
        element("videoCommentText").focus();
      });
      actions.append(reply);
    }
    if (comment.can_delete) {
      const remove = node("button", "Delete comment", "text-button");
      remove.addEventListener("click", () => {
        if (confirm("Delete this comment and its replies?")) changeVideoInteraction("/comments/" + comment.id, {method: "DELETE"});
      });
      actions.append(remove);
    }
    row.append(heading, node("p", comment.body), actions);
    return row;
  }
  for (const comment of result.comments.filter(comment => comment.parent_id === null)) {
    list.append(commentRow(comment));
    for (const reply of replies.get(comment.id) || []) list.append(commentRow(reply));
  }
  if (state.videoReply !== null && !result.comments.some(comment => comment.id === state.videoReply)) resetVideoReply();
}

/** Refresh the selected video's comments and rating without interrupting playback. */
async function refreshVideoInteractions() {
  const id = state.selected?.id;
  if (state.selected?.status !== "ready") return;
  const token = state.token;
  const request = ++state.videoInteractionRequest;
  try {
    const result = await api("/api/videos/" + id + "/interactions");
    if (request !== state.videoInteractionRequest || id !== state.selected?.id || token !== state.token) return;
    if (JSON.stringify(result) !== JSON.stringify(state.videoInteractions)) renderVideoInteractions(result);
    element("videoInteractionStatus").textContent = "";
  } catch (error) {
    if (request !== state.videoInteractionRequest || id !== state.selected?.id || token !== state.token) return;
    state.videoInteractions = null;
    element("videoComments").replaceChildren();
    element("videoUpvoteButton").disabled = true;
    element("videoDownvoteButton").disabled = true;
    element("videoCommentForm").hidden = true;
    element("videoInteractionStatus").textContent = "Unable to load interactions: " + error.message;
  }
}

/** Apply a mutation as the current account and refresh the shared result. */
async function changeVideoInteraction(suffix, options, clearComposer = false) {
  if (!state.user || !state.selected || state.videoInteractionBusy) return;
  const id = state.selected.id, token = state.token;
  state.videoInteractionBusy = true;
  state.videoInteractionRequest++;
  element("videoUpvoteButton").disabled = true;
  element("videoDownvoteButton").disabled = true;
  element("postVideoComment").disabled = true;
  try {
    await api("/api/videos/" + id + suffix, options);
    if (id === state.selected?.id && token === state.token && clearComposer) resetVideoReply();
  } catch (error) {
    notice(error.message, true);
  } finally {
    state.videoInteractionBusy = false;
    element("postVideoComment").disabled = false;
    state.videoInteractions = null;
    await refreshVideoInteractions();
  }
}

/** Render playback, status, metadata, and owner actions for one video record. @param {object} video @returns {void} */
function renderVideo(video) {
  clearPrivateObject();
  state.selected = video;
  element("backButton").textContent = video.source_live_id ? "← Back to live room" : "← Back to browse";
  state.videoInteractions = null;
  state.videoInteractionRequest++;
  resetVideoReply();
  element("videoComments").replaceChildren();
  element("videoUpvoteButton").disabled = true;
  element("videoDownvoteButton").disabled = true;
  element("videoUpvoteButton").setAttribute("aria-pressed", "false");
  element("videoDownvoteButton").setAttribute("aria-pressed", "false");
  element("videoUpvoteButton").textContent = "↑ Upvote";
  element("videoDownvoteButton").textContent = "↓ Downvote";
  element("videoCommentForm").hidden = true;
  element("videoInteractionStatus").textContent = "Loading interactions…";
  element("watchTitle").textContent = video.title;
  element("watchMeta").textContent = `ID ${video.id} · ${video.status} · ${video.privacy}`;
  const details = element("videoDetails");
  details.replaceChildren();
  const entries = [["Status", video.status], ["Visibility", video.privacy], ["Channel ID", video.channel_id], ["Duration", duration(video.metadata?.duration)], ["Dimensions", video.metadata?.width ? `${video.metadata.width} × ${video.metadata.height}` : "—"], ["Source codec", video.metadata?.video_codec || "—"]];
  if (video.source_live_id) entries.push(["Source live", video.source_live_id]);
  for (const [label, value] of entries) details.append(node("dt", label), node("dd", String(value)));
  const ready = video.status === "ready";
  element("videoInteractions").hidden = !ready;
  if (ready) refreshVideoInteractions();
  const privateVideo = video.privacy === "private" && !video.source_live_id;
  element("playerMessage").hidden = ready && !privateVideo;
  element("playerMessage").textContent = ready ? "Private video. Use the button below to load the media." : `Video status: ${video.status}${video.error ? ` · ${video.error}` : ""}`;
  element("player").hidden = !ready || privateVideo;
  if (ready && !privateVideo) element("player").src = video.media_url;
  element("privateLoadButton").hidden = !ready || !privateVideo;
  element("privateHelp").hidden = !ready || !privateVideo;
  const native = element("nativeWatchLink");
  native.hidden = video.privacy === "private";
  native.href = `/videos/${video.id}`;
  const ownerId = video.owner_id ?? (state.channel?.id === video.channel_id ? state.channel.owner_id : null);
  element("videoOwnerTools").hidden = ownerId !== state.user?.id;
  element("videoTitleEdit").value = video.title;
  element("videoPrivacyEdit").value = video.privacy;
  element("videoPrivacyEdit").disabled = !!video.source_live_id;
}

/** Read a video by its returned ID and open the watch panel. @param {string} id @returns {Promise<void>} */
async function openVideo(id) {
  try {
    const token = state.token;
    const video = await api(`/api/videos/${id}`);
    if (video.source_live_id) video.media_url = (await api(`/api/videos/${id}/playback`, {method:"POST"})).media_url;
    if (token !== state.token) return;
    renderVideo(video);
    showView("watch");
    if (video.source_live_id) {
      const player = element("player");
      player.play().catch(() => notice("Press Play to start your replay."));
    }
  } catch (error) { notice(`Unable to open video: ${error.message}`, true); }
}

/** Download a private video with the owner token into a temporary local Blob URL. @returns {Promise<void>} */
async function loadPrivateVideo() {
  if (!state.selected?.media_url || !state.token) return;
  const button = element("privateLoadButton");
  button.disabled = true;
  button.textContent = "Loading…";
  try {
    const response = await fetch(state.selected.media_url, { headers: { Authorization: `Bearer ${state.token}` } });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    clearPrivateObject();
    state.privateObjectUrl = URL.createObjectURL(await response.blob());
    element("player").src = state.privateObjectUrl;
    element("player").hidden = false;
    element("playerMessage").hidden = true;
  } catch (error) { notice(`Unable to load: ${error.message}`, true); }
  finally { button.disabled = false; button.textContent = "Load private video"; }
}

/** Submit a binary File with upload progress and return the accepted job. @param {number} channelId @param {string} title @param {File} file @returns {Promise<object>} */
function uploadFile(channelId, title, file) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/channels/${channelId}/upload?title=${encodeURIComponent(title)}`);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("Authorization", `Bearer ${state.token}`);
    xhr.upload.onprogress = event => {
      if (!event.lengthComputable) return;
      const percent = Math.round(event.loaded / event.total * 100);
      element("uploadProgress").style.width = `${percent}%`;
      element("uploadProgressText").textContent = `Uploading · ${percent}%`;
    };
    xhr.onerror = () => reject(new Error("Network connection interrupted"));
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText || "{}"); } catch { reject(new Error("Server response is not JSON")); return; }
      if (xhr.status !== 202) { reject(new Error(data.error || `HTTP ${xhr.status}`)); return; }
      resolve(data);
    };
    xhr.send(file);
  });
}

/** Change the login dialog between existing-account and registration modes. @param {string} mode @returns {void} */
function authMode(mode) {
  state.authMode = mode;
  element("loginTab").classList.toggle("active", mode === "login");
  element("registerTab").classList.toggle("active", mode === "register");
  element("authSubmit").textContent = mode === "login" ? "Sign in" : "Register";
  element("password").autocomplete = mode === "login" ? "current-password" : "new-password";
}

/** Handle registration or login from the account dialog. @param {SubmitEvent} event @returns {Promise<void>} */
async function submitAuth(event) {
  event.preventDefault();
  const credentials = { username: element("username").value.trim(), password: element("password").value };
  try {
    if (state.authMode === "register") await api("/api/register", { method: "POST", body: JSON.stringify(credentials) });
    const session = await api("/api/login", { method: "POST", body: JSON.stringify(credentials) });
    state.token = session.access_token;
    sessionStorage.setItem("peertube_local_token", state.token);
    state.user = await api("/api/me");
    renderAccount();
    element("authDialog").close();
    element("authForm").reset();
    await refreshFollowing();
    if (!element("broadcastView").hidden) await refreshCreator("broadcast");
    if (!element("followersView").hidden) await refreshCreator("followers");
    if (state.channel) await loadChannel(state.channel.id);
    if (state.liveId !== null) await restartLive();
    else if (!element("watchView").hidden && state.selected) {
      element("videoOwnerTools").hidden = state.selected.owner_id !== state.user.id;
      resetVideoReply();
      state.videoInteractions = null;
      await refreshVideoInteractions();
    }
    notice(`Signed in as ${state.user.username}`);
  } catch (error) { notice(`Account action failed: ${error.message}`, true); }
}

/** Log out the current token and redraw privacy-sensitive views. @returns {Promise<void>} */
async function logout() {
  if (broadcast) await endBroadcast();
  element("followersList").replaceChildren();
  element("liveCreateCard").hidden = true;
  try { await api("/api/logout", { method: "POST", body: "{}" }); }
  catch (error) { notice(`Sign-out request: ${error.message}`, true); }
  state.token = "";
  state.user = null;
  state.following = [];
  sessionStorage.removeItem("peertube_local_token");
  clearPrivateObject();
  renderAccount();
  renderFollowing();
  renderFollowButton();
  if (state.channel) await loadChannel(state.channel.id);
  if (state.liveId !== null) await restartLive();
  else showView("browse");
}

/** Wire the local test controls to the API and restore the saved channel. @returns {Promise<void>} */
async function initialize() {
  if (legacyDemo && ["/", "/app"].includes(location.pathname)) {
    location.replace("http://127.0.0.1:8771/app" + location.search);
    return;
  }
  document.querySelectorAll("[data-view]").forEach(button => button.addEventListener("click", async () => {
    showView(button.dataset.view);
    if (legacyDemo && ["following", "followers", "broadcast"].includes(button.dataset.view)) return;
    if (button.dataset.view === "following") {
      try { await refreshFollowing(); } catch (error) { notice(error.message, true); }
    } else if (button.dataset.view === "lives") {
      try { await refreshLives(); } catch (error) { notice(error.message, true); }
    } else if (["followers", "broadcast"].includes(button.dataset.view)) {
      await refreshCreator(button.dataset.view);
    }
  }));
  element("followButton").addEventListener("click", () => {
    if (!state.channel) return;
    const id = state.channel.id;
    const follow = !state.following.some(item => item.id === id);
    changeFollow(id, follow, element("followButton"));
  });
  element("searchInput").addEventListener("input", renderVideos);
  element("refreshButton").addEventListener("click", async () => { try { await refreshHealth(); if (!state.channel) throw new Error("Select a channel first"); await loadChannel(state.channel.id); notice("Channel refreshed"); } catch (error) { notice(error.message, true); } });
  element("openChannelButton").addEventListener("click", async () => { try { const id = Number(element("channelInput").value); if (!Number.isSafeInteger(id) || id < 1) throw new Error("Enter a valid channel ID"); await loadChannel(id); notice("Channel opened"); } catch (error) { notice(error.message, true); } });
  element("videoLookupForm").addEventListener("submit", event => { event.preventDefault(); openVideo(element("videoIdInput").value.trim()); });
  element("backButton").addEventListener("click", () => {
    if (state.selected?.source_live_id) openLive(state.selected.source_live_id);
    else showView("browse");
  });
  element("copyVideoId").addEventListener("click", async () => { if (state.selected) { await navigator.clipboard.writeText(state.selected.id); notice("Video ID copied"); } });
  element("privateLoadButton").addEventListener("click", loadPrivateVideo);
  element("refreshVideoComments").addEventListener("click", refreshVideoInteractions);
  element("cancelVideoReply").addEventListener("click", resetVideoReply);
  for (const [id, rating] of [["videoUpvoteButton", "like"], ["videoDownvoteButton", "dislike"]]) {
    element(id).addEventListener("click", () => {
      if (!state.videoInteractions) return;
      const options = state.videoInteractions.rating === rating ? {method: "DELETE"} :
        {method: "PUT", body: JSON.stringify({rating})};
      changeVideoInteraction("/rate", options);
    });
  }
  element("videoCommentForm").addEventListener("submit", event => {
    event.preventDefault();
    const body = {text: element("videoCommentText").value};
    if (state.videoReply !== null) body.parent_id = state.videoReply;
    changeVideoInteraction("/comments", {method: "POST", body: JSON.stringify(body)}, true);
  });
  element("authButton").addEventListener("click", () => { if (state.user) logout(); else element("authDialog").showModal(); });
  element("closeAuth").addEventListener("click", () => element("authDialog").close());
  element("loginTab").addEventListener("click", () => authMode("login"));
  element("registerTab").addEventListener("click", () => authMode("register"));
  element("authForm").addEventListener("submit", submitAuth);
  element("createChannelForm").addEventListener("submit", async event => { event.preventDefault(); try { const channel = await api("/api/channels", { method: "POST", body: JSON.stringify({ name: element("createChannelName").value.trim() }) }); await loadChannel(channel.id); element("createChannelForm").reset(); showView("channel"); notice("Channel created"); } catch (error) { notice(error.message, true); } });
  element("renameChannelForm").addEventListener("submit", async event => { event.preventDefault(); try { await api(`/api/channels/${state.channel.id}`, { method: "PATCH", body: JSON.stringify({ name: element("renameInput").value.trim() }) }); await loadChannel(state.channel.id); notice("Channel name updated"); } catch (error) { notice(error.message, true); } });
  if (typeof setupBroadcastUI === "function") setupBroadcastUI();
  element("uploadForm").addEventListener("submit", async event => { event.preventDefault(); const file = element("uploadFile").files[0]; if (!file || !state.channel || !state.token) { notice("Sign in, select a channel and choose a file", true); return; } const button = element("uploadButton"); button.disabled = true; element("uploadProgressWrap").hidden = false; element("uploadProgress").style.width = "0%"; try { const job = await uploadFile(state.channel.id, element("uploadTitle").value.trim(), file); notice(`Upload accepted: ${job.id}`); element("uploadForm").reset(); await refreshVideos(); await openVideo(job.id); } catch (error) { notice(`Upload failed: ${error.message}`, true); } finally { button.disabled = false; } });
  element("videoEditForm").addEventListener("submit", async event => { event.preventDefault(); try { const video = await api(`/api/videos/${state.selected.id}`, { method: "PUT", body: JSON.stringify({ title: element("videoTitleEdit").value.trim(), privacy: element("videoPrivacyEdit").value }) }); renderVideo(video); await refreshVideos(); notice("Video updated"); } catch (error) { notice(error.message, true); } });
  element("deleteVideoButton").addEventListener("click", async () => { if (!state.selected || !confirm(`Delete “${state.selected.title}”? This cannot be undone in the interface.`)) return; try { await api(`/api/videos/${state.selected.id}`, { method: "DELETE" }); clearPrivateObject(); await refreshVideos(); showView("browse"); notice("Video deleted"); } catch (error) { notice(error.message, true); } });
  await refreshHealth();
  await restoreAccount();
  await refreshFollowing();
  const saved = Number(localStorage.getItem("peertube_local_channel"));
  if (Number.isSafeInteger(saved) && saved > 0) { try { await loadChannel(saved); } catch { localStorage.removeItem("peertube_local_channel"); } }
  renderChannel();
  renderVideos();
  setupLiveUI();
  const livePath = location.pathname.match(/^\/live\/([1-9][0-9]*)$/);
  const profilePath = location.pathname.match(/^\/users\/([1-9][0-9]*)$/);
  const panel = new URLSearchParams(location.search).get("view");
  if (livePath) await openLive(Number(livePath[1]));
  else if (profilePath) await openProfile(profilePath[1]);
  else if (["following", "followers", "broadcast"].includes(panel)) {
    showView(panel);
    if (panel === "following") await refreshFollowingLives();
    else await refreshCreator(panel);
  }
  else if (location.pathname === "/lives") {
    showView("lives");
    await refreshLives();
  }
  state.refreshTimer = setInterval(async () => {
    if (document.hidden) return;
    try {
      if (state.channel && !element("browseView").hidden) await refreshVideos();
      if (!element("livesView").hidden) await refreshLives();
      if (!element("followingView").hidden) await refreshFollowingLives();
      if (!element("profileView").hidden) await refreshFollowingLives();
      if (!element("followersView").hidden && state.user) await refreshCreator("followers");
      if (state.selected && !element("watchView").hidden) {
        if (state.selected.status === "ready" && !state.videoInteractionBusy) await refreshVideoInteractions();
        else if (!["ready", "failed"].includes(state.selected.status)) {
          const id = state.selected.id;
          const video = await api("/api/videos/" + id);
          if (state.selected.id === id && video.status !== state.selected.status) renderVideo(video);
        }
      }
    } catch { /* Manual refresh remains available. */ }
  }, 5000);
}

initialize().catch(error => notice(`Unable to initialize interface: ${error.message}`, true));
