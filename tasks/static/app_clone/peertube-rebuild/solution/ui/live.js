"use strict";

/** Playback state for a single room; no saved viewer timestamp is used. */
const livePlayback = { generation: 0, timer: null, source: null, buffer: null, url: null, lastSequence: null, edge: null, voted: false };

/** Release the current MediaSource and invalidate asynchronous work. */
function resetLiveMedia() {
  livePlayback.generation++;
  clearTimeout(livePlayback.timer);
  const video = element("livePlayer");
  video.pause();
  video.removeAttribute("src");
  video.load();
  if (livePlayback.url) URL.revokeObjectURL(livePlayback.url);
  Object.assign(livePlayback, { source: null, buffer: null, url: null, lastSequence: null, edge: null });
}

/** Leave a public live route and cancel its playback polling. */
function closeLive() {
  resetLiveMedia();
  state.liveId = null;
  element("liveStreamKey").value = "";
  if (location.pathname.startsWith("/live/")) history.replaceState(null, "", "/app");
}

/** Open a live resource from a channel list or direct public URL. */
async function openLive(id) {
  resetLiveMedia();
  state.liveId = id;
  history.replaceState(null, "", `/live/${id}`);
  showView("liveWatch");
  element("liveWatchTitle").textContent = `Live stream ${id}`;
  element("liveStatus").textContent = "loading";
  await restartLive();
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
  element("livePublisherTools").hidden = true;
  element("liveStreamKey").value = "";
  try {
    const room = await api(`/api/lives/${id}`);
    if (generation !== livePlayback.generation) return;
    element("liveWatchTitle").textContent = room.title;
    const owner = state.user?.id === room.owner_id;
    if (owner) {
      const details = await api(`/api/lives/${id}/credentials`);
      if (generation !== livePlayback.generation) return;
      element("livePublisherTools").hidden = false;
      element("liveStreamKey").value = details.stream_key;
      element("liveStreamKey").type = "password";
      element("revealLiveKey").textContent = "Show key";
      element("livePublishCommand").textContent = `On the server, set PEERTUBE_STREAM_KEY and run: python3 solution/publish_live.py --live-id ${id} --input ~/test-videos/spring.webm`;
    }
    element("liveCommentForm").hidden = !state.user;
    element("liveSignInHint").hidden = !!state.user;
    await liveTick(id, generation);
  } catch (error) { if (generation === livePlayback.generation) notice(error.message,true); }
}

/** Fetch a media asset through the public rolling-window endpoint. */
async function mediaBytes(url) {
  const response = await fetch(url, {cache:"no-store"});
  if (!response.ok) throw new Error(`Live media HTTP ${response.status}`);
  return response.arrayBuffer();
}

/** Wait for one asynchronous SourceBuffer append to finish. */
function appendLive(buffer, bytes) {
  return new Promise((resolve,reject) => {
    const done = () => { buffer.removeEventListener("error", failed); resolve(); };
    const failed = () => { buffer.removeEventListener("updateend", done); reject(new Error("Unable to decode live media")); };
    buffer.addEventListener("updateend",done,{once:true});
    buffer.addEventListener("error",failed,{once:true});
    try { buffer.appendBuffer(bytes); } catch (error) { buffer.removeEventListener("updateend",done); buffer.removeEventListener("error",failed); reject(error); }
  });
}

/** Initialize a fresh MediaSource from the current codec and the newest complete fragment. */
async function joinLive(manifest, generation) {
  const video=element("livePlayer");
  const mime=`video/mp4; codecs="${manifest.codec}"`;
  if (!window.MediaSource || !MediaSource.isTypeSupported(mime)) throw new Error(`Browser cannot play ${mime}`);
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
  const init=await mediaBytes(manifest.init_url);
  if (generation!==livePlayback.generation) return;
  await appendLive(buffer,init);
  const newest=manifest.segments.at(-1);
  const bytes=await mediaBytes(newest.url);
  if (generation!==livePlayback.generation) return;
  await appendLive(buffer,bytes);
  if (generation!==livePlayback.generation) return;
  livePlayback.lastSequence=newest.sequence;
  if (buffer.buffered.length) {
    video.currentTime=buffer.buffered.start(0)+0.05;
    if (source.setLiveSeekableRange) source.setLiveSeekableRange(buffer.buffered.start(0),buffer.buffered.end(0));
  }
  video.play().catch(()=>{});
}

/** Append consecutive fragments, jumping to the live edge if the viewer falls behind. */
async function advanceLive(manifest,generation) {
  const video=element("livePlayer");
  const first=manifest.segments[0];
  if (!livePlayback.buffer || livePlayback.lastSequence<first.sequence-1 || manifest.live_edge-video.currentTime>8) {
    await joinLive(manifest,generation);
    return;
  }
  const buffer=livePlayback.buffer;
  for (const fragment of manifest.segments.filter(s=>s.sequence>livePlayback.lastSequence)) {
    const bytes=await mediaBytes(fragment.url);
    if (generation!==livePlayback.generation) return;
    await appendLive(buffer,bytes);
    if (generation!==livePlayback.generation) return;
    livePlayback.lastSequence=fragment.sequence;
  }
  if (buffer.buffered.length) {
    const start=buffer.buffered.start(0), end=buffer.buffered.end(buffer.buffered.length-1);
    if (livePlayback.source.setLiveSeekableRange) livePlayback.source.setLiveSeekableRange(Math.max(start,end-12),end);
    if (video.currentTime-start>20 && !buffer.updating) buffer.remove(start,video.currentTime-12);
  }
}

/** Update comments and the current user's upvote state from the server. */
async function refreshLiveInteractions(id,generation) {
  const result=await api(`/api/lives/${id}/interactions`);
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
  try {
    const manifest=await api(`/api/lives/${id}/manifest`);
    if (generation!==livePlayback.generation) return;
    const status=element("liveStatus");
    status.textContent=manifest.status;
    status.classList.toggle("active",manifest.status==="active");
    if (manifest.status==="active" && manifest.segments.length) {
      livePlayback.edge=manifest.live_edge;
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
    }
    await refreshLiveInteractions(id,generation);
  } catch (error) {
    if (generation===livePlayback.generation) element("liveClock").textContent=`Reconnecting: ${error.message}`;
  } finally {
    if (generation===livePlayback.generation) livePlayback.timer=setTimeout(()=>liveTick(id,generation),900);
  }
}

/** Wire the public live watch controls once during application initialization. */
function setupLiveUI() {
  element("liveBackButton").addEventListener("click",()=>showView("lives"));
  element("goLiveButton").addEventListener("click",restartLive);
  element("revealLiveKey").addEventListener("click",()=>{
    const key=element("liveStreamKey"); key.type=key.type==="password"?"text":"password";
    element("revealLiveKey").textContent=key.type==="password"?"Show key":"Hide key";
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
