"use strict";

/** Playback state for a single room; no saved viewer timestamp is used. */
const livePlayback = { room: null, generation: 0, timer: null, source: null, buffer: null, url: null, lastSequence: null, initUrl: null, initBytes: null, edge: null, voted: false };

/** Count each playing tab once, and expire abandoned sessions on the server. */
const viewerBridge = document.currentScript.dataset.viewerBridge;
let viewer = null;
let broadcast = null;

function showViewerCount(count) {
  const label = count === null ? "Viewers unavailable" : count + (count === 1 ? " viewer" : " viewers");
  if (element("liveViewers").textContent !== label) element("liveViewers").textContent = label;
}

function leaveViewer() {
  if (!viewer) return;
  clearInterval(viewer.timer);
  if (viewer.watching) {
    fetch(viewer.url, {method:"POST", keepalive:true, headers: viewer.headers,
      body:JSON.stringify({viewer_id: viewer.id, watching: false})}).catch(()=>{});
  }
  viewer = null;
  showViewerCount(0);
}

function startViewer(room) {
  const origin = room.viewers === undefined ? viewerBridge : "";
  const current = {
    id: crypto.randomUUID().replaceAll("-", ""),
    url: origin + "/api/lives/" + room.id + "/viewers",
    headers: !origin && state.token ? {Authorization:"Bearer " + state.token} : {},
    watching: false,
    request: 0,
  };
  viewer = current;
  async function heartbeat() {
    if (current !== viewer) return;
    const player = element("livePlayer");
    const watching = !player.paused && !player.hidden && player.readyState >= 2;
    const method = watching || current.watching ? "POST" : "GET";
    current.watching = watching;
    const request = ++current.request;
    try {
      const response = await fetch(current.url, {
        method, headers: current.headers, cache: "no-store", signal: AbortSignal.timeout(5000),
        body: method === "POST" ? JSON.stringify({viewer_id: current.id, watching}) : undefined,
      });
      if (!response.ok) throw new Error("Viewer count unavailable");
      const result = await response.json();
      if (viewer === current && request === current.request) showViewerCount(result.viewers);
    } catch {
      if (viewer === current && request === current.request) showViewerCount(null);
    }
  }
  current.timer = setInterval(heartbeat, 3000);
  heartbeat();
}

/** Release the current MediaSource and invalidate asynchronous work. */
function resetLiveMedia() {
  leaveViewer();
  livePlayback.generation++;
  clearTimeout(livePlayback.timer);
  const video = element("livePlayer");
  video.pause();
  video.removeAttribute("src");
  video.load();
  if (livePlayback.url) URL.revokeObjectURL(livePlayback.url);
  Object.assign(livePlayback, { source: null, buffer: null, url: null, lastSequence: null, initUrl: null, initBytes: null, edge: null });
  livePlayback.session = null;
  livePlayback.history = null;
}

/** Leave a public live route and cancel its playback polling. */
function closeLive() {
  if (broadcast) endBroadcast();
  resetLiveMedia();
  state.liveId = null;
  livePlayback.room = null;
  element("liveStreamKey").value = "";
  element("rtmpPublisherDetails").hidden = true;
  element("rtmpServerUrl").value = "";
  element("rtmpStreamKey").value = "";
  if (location.pathname.startsWith("/live/")) history.replaceState(null, "", "/app");
}

/** Open a live resource from a channel list or direct public URL. */
async function openLive(id) {
  resetLiveMedia();
  if (state.liveId !== id) livePlayback.room = null;
  state.liveId = id;
  history.replaceState(null, "", `/live/${id}`);
  showView("liveWatch");
  element("liveWatchTitle").textContent = `Live stream ${id}`;
  element("liveStatus").textContent = "loading";
  await restartLive();
}

/** Revoke this player's buffered media immediately and keep the channel action available. */
function restrictLivePlayback(message) {
  resetLiveMedia();
  livePlayback.voted = false;
  element("livePlayer").hidden = true;
  element("livePlayerMessage").hidden = false;
  element("livePlayerMessage").textContent = message;
  element("liveClock").textContent = "";
  element("liveStatus").textContent = "Followers only";
  element("liveStatus").classList.remove("active");
  element("goLiveButton").hidden = true;
  element("watchReplayButton").hidden = true;
  element("roomHistory").hidden = true;
  element("sessionList").replaceChildren();
  element("liveCommentForm").hidden = true;
  element("liveComments").replaceChildren();
  element("liveVoteButton").disabled = true;
  element("liveVoteButton").textContent = "↑ Upvote";
  element("liveVoteButton").setAttribute("aria-pressed", "false");
  renderFollowButton();
}

/** Clear playback after sign-in/out and join at the latest available media. */
async function restartLive() {
  if (state.liveId === null) return;
  resetLiveMedia();
  const id = state.liveId;
  const generation = livePlayback.generation;
  const video = element("livePlayer");
  video.hidden = true;
  element("livePlayerMessage").hidden = false;
  element("livePlayerMessage").textContent = "Waiting for live media…";
  element("watchReplayButton").hidden = true;
  element("restartRoom").hidden = true;
  element("roomHistory").hidden = true;
  element("sessionList").replaceChildren();
  element("goLiveButton").hidden = false;
  element("livePublisherTools").hidden = true;
  element("followLiveChannel").hidden = true;
  element("liveChannelName").textContent = "";
  element("broadcastControls").hidden = broadcast?.room !== id;
  element("liveStreamKey").value = "";
  element("rtmpPublisherDetails").hidden = true;
  element("rtmpServerUrl").value = "";
  element("rtmpStreamKey").value = "";
  try {
    const room = await api(`/api/lives/${id}`);
    if (generation !== livePlayback.generation) return;
    livePlayback.room = room;
    element("liveWatchTitle").textContent = room.title;
    const channelLabel = "@" + room.owner_username + " · " + room.channel_name;
    const name = element("liveChannelName");
    if (legacyDemo) name.textContent = channelLabel;
    else name.replaceChildren(profileLink(room.owner_id, channelLabel));
    element("followLiveChannel").dataset.channelId = room.channel_id;
    element("followLiveChannel").dataset.ownerId = room.owner_id;
    renderFollowButton();
    startViewer(room);
    const owner = state.user?.id === room.owner_id;
    if (owner && room.status === "offline" && broadcast?.room !== id) {
      const details = await api(`/api/lives/${id}/credentials`);
      if (generation !== livePlayback.generation) return;
      element("livePublisherTools").hidden = false;
      element("liveStreamKey").value = details.stream_key;
      element("liveStreamKey").type = "password";
      element("revealLiveKey").textContent = "Show key";
      element("rtmpPublisherDetails").hidden = !details.rtmp_url;
      if (details.rtmp_url) {
        element("rtmpServerUrl").value = details.rtmp_url;
        element("rtmpStreamKey").value = details.rtmp_stream_key;
        element("rtmpStreamKey").type = "password";
        element("revealRtmpKey").textContent = "Show RTMP key";
      }
      element("livePublishCommand").textContent = `On the server, set PEERTUBE_STREAM_KEY and run: python3 solution/publish_live.py --live-id ${id} --input ~/test-videos/spring.webm`;
    }
    element("liveCommentForm").hidden = !state.user;
    element("liveSignInHint").hidden = !!state.user;
    await liveTick(id, generation);
  } catch (error) {
    if (generation !== livePlayback.generation) return;
    if (error.status === 403 && livePlayback.room?.audience === "followers") {
      restrictLivePlayback(error.message);
      await refreshFollowing().catch(() => {});
      return;
    }
    element("livePlayerMessage").textContent = error.message;
    element("liveClock").textContent = "";
    element("liveStatus").textContent = "Unavailable";
    element("goLiveButton").hidden = true;
    element("liveCommentForm").hidden = true;
    element("liveVoteButton").disabled = true;
    element("liveComments").replaceChildren();
  }
}

async function refreshSessionHistory(id, generation, status) {
  const room = livePlayback.room;
  const owner = room.owner_id === state.user?.id;
  element("restartRoom").hidden = !owner || status !== "offline";
  const key = status + ":" + (livePlayback.session || "");
  if (livePlayback.history === key) return;
  const sessions = (await api(`/api/lives/${id}/sessions`)).data;
  if (generation !== livePlayback.generation) return;
  const rows = sessions.slice().reverse().map(session => {
    const row = node("div", "", "following-row");
    const label = node("div");
    label.append(node("strong", "Session " + session.number + " · " + session.status));
    if (session.started_at) label.append(node("div", new Date(session.started_at * 1000).toLocaleString(), "watch-meta"));
    row.append(label);
    if (session.replay_id) {
      const button = node("button", "Watch replay · " + duration(session.duration), "button subtle");
      button.dataset.videoId = session.replay_id;
      button.addEventListener("click", () => openVideo(session.replay_id));
      row.append(button);
    } else if (["queued", "processing"].includes(session.replay_status)) {
      row.append(node("span", "Preparing replay…", "helper"));
    }
    return row;
  });
  element("sessionList").replaceChildren(...rows);
  element("roomHistory").hidden = !sessions.length;
  if (!sessions.some(s => ["queued", "processing"].includes(s.replay_status))) livePlayback.history = key;
}

/** Fetch a media asset through the public rolling-window endpoint. */
async function mediaBytes(url) {
  const response = await fetch(url, {cache:"no-store",signal:AbortSignal.timeout(8000),
    headers: state.token ? {Authorization:"Bearer " + state.token} : {}});
  if (!response.ok) throw Object.assign(new Error(`Live media HTTP ${response.status}`), {status:response.status});
  return response.arrayBuffer();
}

/** Wait for a SourceBuffer mutation to finish or fail. */
function updateBuffer(buffer, operation) {
  return new Promise((resolve,reject) => {
    let timer;
    const cleanup = () => {
      clearTimeout(timer);
      buffer.removeEventListener("updateend",done);
      buffer.removeEventListener("error",failed);
      buffer.removeEventListener("abort",failed);
    };
    const done = () => { cleanup(); resolve(); };
    const failed = () => { cleanup(); reject(new Error("Unable to update live media")); };
    buffer.addEventListener("updateend",done);
    buffer.addEventListener("error",failed);
    buffer.addEventListener("abort",failed);
    timer=setTimeout(failed,5000);
    try { operation(); } catch (error) { cleanup(); reject(error); }
  });
}

function appendLive(buffer, bytes) {
  return updateBuffer(buffer,()=>buffer.appendBuffer(bytes));
}

/** Seek near the most recent buffered timestamp, with a small playback cushion. */
function seekLiveEdge(video,buffer) {
  if (!buffer.buffered.length) return;
  const last=buffer.buffered.length-1;
  const start=buffer.buffered.start(last), end=buffer.buffered.end(last);
  video.currentTime=Math.max(start+0.05,end-3);
}

/** Fetch only recent published fragments before replacing an existing player. */
async function joinLive(manifest, generation) {
  const video=element("livePlayer");
  const mime=`video/mp4; codecs="${manifest.codec}"`;
  if (!window.MediaSource || !MediaSource.isTypeSupported(mime)) throw new Error(`Browser cannot play ${mime}`);
  const recent=manifest.segments.slice(-2);
  const initPromise=livePlayback.initUrl===manifest.init_url && livePlayback.initBytes
    ? Promise.resolve(livePlayback.initBytes) : mediaBytes(manifest.init_url);
  const [init,...fragments]=await Promise.all([initPromise,...recent.map(s=>mediaBytes(s.url))]);
  if (generation!==livePlayback.generation) return;
  livePlayback.initUrl=manifest.init_url;
  livePlayback.initBytes=init;
  if (livePlayback.url) URL.revokeObjectURL(livePlayback.url);
  const source=new MediaSource();
  livePlayback.source=source;
  livePlayback.url=URL.createObjectURL(source);
  livePlayback.buffer=null;
  livePlayback.lastSequence=null;
  video.src=livePlayback.url;
  video.hidden=false;
  element("livePlayerMessage").hidden=true;
  await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error("Live player did not initialize")),5000);
    source.addEventListener("sourceopen",()=>{clearTimeout(timer);resolve();},{once:true});
  });
  if (generation!==livePlayback.generation) return;
  source.duration=Infinity;
  const buffer=source.addSourceBuffer(mime);
  livePlayback.buffer=buffer;
  await appendLive(buffer,init);
  for (let index=0; index<fragments.length; index++) {
    if (generation!==livePlayback.generation) return;
    await appendLive(buffer,fragments[index]);
    if (generation!==livePlayback.generation) return;
    livePlayback.lastSequence=recent[index].sequence;
  }
  seekLiveEdge(video,buffer);
  if (buffer.buffered.length && source.setLiveSeekableRange) {
    source.setLiveSeekableRange(buffer.buffered.start(0),buffer.buffered.end(buffer.buffered.length-1));
  }
  video.play().catch(()=>{});
}

/** Fetch missing fragments concurrently, append in sequence, and catch up in the same player. */
async function advanceLive(manifest,generation) {
  const video=element("livePlayer");
  const first=manifest.segments[0];
  if (!livePlayback.buffer || livePlayback.lastSequence===null || livePlayback.lastSequence<first.sequence-1) {
    await joinLive(manifest,generation);
    return;
  }
  const buffer=livePlayback.buffer;
  const missing=manifest.segments.filter(s=>s.sequence>livePlayback.lastSequence);
  if (missing.length>3) {
    await joinLive(manifest,generation);
    return;
  }
  const fragments=await Promise.all(missing.map(fragment=>mediaBytes(fragment.url)));
  for (let index=0; index<fragments.length; index++) {
    if (generation!==livePlayback.generation) return;
    await appendLive(buffer,fragments[index]);
    if (generation!==livePlayback.generation) return;
    livePlayback.lastSequence=missing[index].sequence;
  }
  if (generation!==livePlayback.generation || !buffer.buffered.length) return;
  const start=buffer.buffered.start(0), end=buffer.buffered.end(buffer.buffered.length-1);
  if (end-video.currentTime>8) seekLiveEdge(video,buffer);
  if (livePlayback.source.setLiveSeekableRange) livePlayback.source.setLiveSeekableRange(Math.max(start,end-12),end);
  if (video.currentTime-start>20 && !buffer.updating) {
    await updateBuffer(buffer,()=>buffer.remove(start,video.currentTime-12));
  }
}

/** Update comments and the current user's upvote state from the server. */
async function refreshLiveInteractions(id,generation) {
  const result=await api(`/api/lives/${id}/interactions`,{signal:AbortSignal.timeout(8000)});
  if (generation!==livePlayback.generation) return;
  livePlayback.voted=result.upvoted;
  const button=element("liveVoteButton");
  button.textContent=`↑ ${result.upvoted ? "Upvoted" : "Upvote"} · ${result.upvotes}`;
  button.setAttribute("aria-pressed",String(result.upvoted));
  button.disabled=!state.user || element("liveStatus").textContent!=="active";
  const target=element("liveComments");
  target.replaceChildren();
  if (!result.comments.length) target.append(node("p","No comments yet.","muted"));
  for (const comment of result.comments) {
    const row=node("div","","live-comment");
    row.append(node("strong",comment.username), node("small",duration(comment.stream_time)), node("p",comment.body));
    target.append(row);
  }
}

/** Poll a room's current media manifest and interaction state without keeping a saved position. */
async function liveTick(id,generation) {
  const tickStarted=performance.now();
  let shouldPoll=true;
  try {
    const manifest=await api(`/api/lives/${id}/manifest`,{signal:AbortSignal.timeout(8000)});
    if (generation!==livePlayback.generation) return;
    if (livePlayback.room?.permanent) {
      if (livePlayback.session && livePlayback.session !== manifest.session_id) {
        await restartLive();
        return;
      }
      livePlayback.session = manifest.session_id || null;
      await refreshSessionHistory(id, generation, manifest.status);
      if (generation !== livePlayback.generation) return;
      element("livePublisherTools").hidden = manifest.status !== "offline" || state.user?.id !== livePlayback.room.owner_id;
      element("goLiveButton").hidden = manifest.status !== "active";
      element("liveCommentForm").hidden = !state.user || manifest.status !== "active";
      element("liveSignInHint").hidden = !!state.user || manifest.status !== "active";
    }
    const status=element("liveStatus");
    status.textContent=manifest.status;
    status.classList.toggle("active",manifest.status==="active");
    const interactions=refreshLiveInteractions(id,generation).catch(()=>{});
    if (manifest.status==="active" && manifest.segments.length) {
      livePlayback.edge=manifest.live_edge;
      element("liveClock").textContent=`Playing ${duration(element("livePlayer").currentTime)} · Live edge ${duration(manifest.live_edge)}`;
      await advanceLive(manifest,generation);
      if (generation!==livePlayback.generation) return;
      const video=element("livePlayer");
      element("liveClock").textContent=`Playing ${duration(video.currentTime)} · Live edge ${duration(manifest.live_edge)}`;
      element("goLiveButton").disabled=false;
    } else {
      element("livePlayer").pause();
      element("livePlayer").hidden=true;
      element("livePlayerMessage").hidden=false;
      element("livePlayerMessage").textContent=manifest.status==="offline" ? "Waiting for the publisher…" : manifest.status==="starting" ? "Publisher connecting…" : `Stream ${manifest.status}`;
      element("liveClock").textContent=manifest.status==="completed" ? "Live stream ended" : "No active live media";
      element("goLiveButton").disabled=true;
      shouldPoll=!["completed","failed"].includes(manifest.status);
      if (!shouldPoll) {
        if (broadcast?.room === id) stopCapture(broadcast);
        leaveViewer();
        element("goLiveButton").hidden = true;
        const room = await api(`/api/lives/${id}`);
        if (generation !== livePlayback.generation) return;
        const button = element("watchReplayButton");
        button.hidden = !room.replay_id;
        button.dataset.videoId = room.replay_id || "";
        shouldPoll = ["queued", "processing"].includes(room.replay_status);
        if (shouldPoll) element("livePlayerMessage").textContent = "Preparing replay…";
        else if (room.replay_id) element("livePlayerMessage").textContent = "Replay ready";
        else if (room.replay_status) element("livePlayerMessage").textContent = "Recording unavailable";
        else if (room.status === "completed") element("livePlayerMessage").textContent = "The stream has ended. Only the broadcaster can watch the replay.";
      }
    }
    await interactions;
  } catch (error) {
    if (generation===livePlayback.generation && [401,403].includes(error.status)) {
      shouldPoll=false;
      if (error.status === 403 && livePlayback.room?.audience === "followers") {
        restrictLivePlayback("Follow this channel to watch this live stream.");
        await refreshFollowing().catch(() => {});
      } else await restartLive();
      return;
    }
    if (generation===livePlayback.generation) element("liveClock").textContent=`Reconnecting: ${error.message}`;
  } finally {
    if (shouldPoll && generation===livePlayback.generation) livePlayback.timer=setTimeout(()=>liveTick(id,generation),Math.max(100,900-(performance.now()-tickStarted)));
  }
}

/** Wire the public live watch controls once during application initialization. */
function setupLiveUI() {
  window.addEventListener("pagehide", leaveViewer);
  window.addEventListener("pageshow", event => {
    if (event.persisted && state.liveId !== null) restartLive();
  });
  element("liveBackButton").addEventListener("click",async()=>{
    showView("lives");
    try { await refreshLives(); } catch(error) { notice(error.message,true); }
  });
  element("goLiveButton").addEventListener("click",restartLive);
  element("restartRoom").addEventListener("click", () => {
    const room = livePlayback.room;
    showView("broadcast");
    refreshCreator("broadcast", room);
  });
  element("followLiveChannel").addEventListener("click", event => {
    const channelId = Number(event.currentTarget.dataset.channelId);
    changeFollow(channelId, !state.following.some(item => item.id === channelId), event.currentTarget);
  });
  element("watchReplayButton").addEventListener("click", event => openVideo(event.currentTarget.dataset.videoId));
  element("revealLiveKey").addEventListener("click",()=>{
    const key=element("liveStreamKey"); key.type=key.type==="password"?"text":"password";
    element("revealLiveKey").textContent=key.type==="password"?"Show key":"Hide key";
  });
  element("revealRtmpKey").addEventListener("click",()=>{
    const key=element("rtmpStreamKey");
    key.type=key.type==="password"?"text":"password";
    element("revealRtmpKey").textContent=key.type==="password"?"Show RTMP key":"Hide RTMP key";
  });
  element("liveVoteButton").addEventListener("click",async()=>{
    try { await api(`/api/lives/${state.liveId}/upvote`,{method:livePlayback.voted?"DELETE":"PUT"}); await refreshLiveInteractions(state.liveId,livePlayback.generation); }
    catch(error){notice(error.message,true);}
  });
  element("liveCommentForm").addEventListener("submit",async event=>{
    event.preventDefault();
    try { await api(`/api/lives/${state.liveId}/comments`,{method:"POST",body:JSON.stringify({text:element("liveCommentText").value})}); element("liveCommentForm").reset(); await refreshLiveInteractions(state.liveId,livePlayback.generation); }
    catch(error){notice(error.message,true);}
  });
}
