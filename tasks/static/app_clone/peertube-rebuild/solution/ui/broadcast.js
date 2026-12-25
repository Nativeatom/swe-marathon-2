"use strict";

async function refreshCreator(view, room = null) {
  const token = state.token;
  const list = element("followersList");
  const form = element("liveCreateCard");
  const hint = element("broadcastHint");
  if (!state.user) {
    form.hidden = true;
    hint.textContent = "Sign in to start a stream.";
    list.replaceChildren(node("p", "Sign in to see your followers.", "empty card"));
    return;
  }
  try {
    const channels = (await api("/api/me/channels")).data;
    if (state.token !== token) return;
    if (view === "broadcast") {
      const select = element("broadcastChannel");
      form.dataset.room = room?.id || "";
      if (!room && element("liveTitle").readOnly) element("liveTitle").value = "";
      select.disabled = !!room;
      element("liveTitle").readOnly = !!room;
      element("broadcastAudience").disabled = !!room;
      element("permanentOption").hidden = !!room;
      element("permanentRoom").checked = !!room;
      element("broadcastFile").value = "";
      select.replaceChildren(...channels.map(c => new Option(c.name, c.id)), new Option("Create a channel", ""));
      if (channels.some(c => c.id === state.channel?.id)) select.value = state.channel.id;
      element("broadcastChannelName").value = state.user.username + " Studio";
      hint.textContent = channels.length ? "Select a channel and a source." : "Create your first channel and start broadcasting.";
      if (room) {
        select.value = room.channel_id;
        element("liveTitle").value = room.title;
        element("broadcastAudience").value = room.audience;
        hint.textContent = "Start a new session in the same room. Your channel, audience and link stay the same.";
      }
      form.hidden = false;
      updateBroadcastForm();
      return;
    }
    const cards = await Promise.all(channels.map(async channel => {
      const followers = (await api(`/api/channels/${channel.id}/followers`)).data;
      const card = node("article", "", "card");
      const users = node("ul");
      for (const follower of followers) {
        const row = node("li");
        row.append(profileLink(follower.id, "@" + follower.username));
        users.append(row);
      }
      card.append(node("h2", channel.name + " · " + followers.length + (followers.length === 1 ? " follower" : " followers")), users);
      return card;
    }));
    if (token === state.token) list.replaceChildren(...(cards.length ? cards : [node("p", "Create a channel in Go live to receive followers.", "empty card")]));
  } catch (error) {
    if (token !== state.token) return;
    const message = node("p", error.message, "empty card");
    if (view === "followers") list.replaceChildren(message);
    else { form.hidden = true; hint.replaceChildren(message); }
  }
}

function updateBroadcastForm() {
  const create = !element("broadcastChannel").value;
  element("newBroadcastChannel").hidden = !create;
  element("broadcastChannelName").required = create;
  const source = element("broadcastSource").value;
  element("broadcastFileWrap").hidden = source !== "file";
  element("broadcastFile").required = source === "file";
  element("startBroadcast").textContent = source === "external" ? "Create stream" : "Start live stream";
  element("broadcastHelp").textContent = {
    camera: "Allow camera and microphone access. Keep this page open while broadcasting.",
    file: "The video plays in real time. Keep this page open until the video ends or you stop the stream.",
    external: "Create a room to see your private publishing details.",
  }[source];
}

async function captureSource(source) {
  if (source === "camera") {
    const stream = await navigator.mediaDevices.getUserMedia({video: true, audio: true});
    return {stream};
  }
  const video = document.createElement("video");
  video.muted = true;
  video.src = URL.createObjectURL(element("broadcastFile").files[0]);
  try {
    await video.play();
    video.pause();
    const stream = video.captureStream();
    if (!stream.getVideoTracks().length) throw new Error("Choose a playable video file.");
    return {video, stream};
  } catch (error) {
    URL.revokeObjectURL(video.src);
    throw error;
  }
}

function stopCapture(job) {
  if (job.recorder?.state === "recording") job.recorder.stop();
  job.stream.getTracks().forEach(track => track.stop());
  if (job.video) {
    job.video.pause();
    URL.revokeObjectURL(job.video.src);
  }
  if (broadcast === job) {
    broadcast = null;
    element("broadcastControls").hidden = true;
  }
}

async function endBroadcast() {
  const job = broadcast;
  if (!job) return;
  stopCapture(job);
  await job.finished;
}

function record(job) {
  const recorder = job.recorder;
  const headers = {Authorization: "Bearer " + job.token};
  let writes = Promise.resolve();
  let sequence = 0;
  let pending = 0;
  recorder.ondataavailable = event => {
    if (!event.data.size) return;
    const part = sequence++;
    if (++pending > 6) {
      notice("Upload is too slow. Stopping the stream.", true);
      stopCapture(job);
      return;
    }
    writes = writes.then(() => api(job.path + "/" + part, {
      method: "PUT", headers, body: event.data, signal: AbortSignal.timeout(12000),
    })).then(() => pending--);
    writes.catch(error => { notice(error.message, true); stopCapture(job); });
  };
  job.finished = new Promise(resolve => {
    recorder.onstop = async () => {
      try {
        await writes;
        await api(job.path + "/finish", {method: "POST", headers});
      } catch (error) { notice(error.message, true); }
      finally { resolve(); }
    };
  });
  for (const track of job.stream.getVideoTracks()) track.onended = () => stopCapture(job);
  if (job.video) job.video.onended = () => stopCapture(job);
  recorder.start(1000);
}

async function startBroadcast(event) {
  event.preventDefault();
  const button = element("startBroadcast");
  const token = state.token;
  const source = element("broadcastSource").value;
  let job;
  button.disabled = true;
  try {
    if (source !== "external") {
      const mimeType = "video/webm;codecs=vp8,opus";
      if (!window.MediaRecorder?.isTypeSupported(mimeType)) throw new Error("Use Chrome for browser streaming.");
      job = await captureSource(source);
      job.recorder = new MediaRecorder(job.stream, {mimeType, videoBitsPerSecond: 1500000});
    }
    if (state.token !== token || element("broadcastView").hidden) throw new Error("Stream setup cancelled.");
    let channel = element("broadcastChannel").value;
    if (!channel) {
      const created = await api("/api/channels", {method: "POST", body: JSON.stringify({name: element("broadcastChannelName").value.trim()})});
      channel = created.id;
      element("broadcastChannel").prepend(new Option(created.name, created.id, true, true));
      updateBroadcastForm();
    }
    const existing = Number(element("liveCreateCard").dataset.room);
    const room = existing ? {id: existing} : await api(`/api/channels/${channel}/lives`, {
      method: "POST", body: JSON.stringify({title: element("liveTitle").value.trim(),
        audience: element("broadcastAudience").value, permanent: element("permanentRoom").checked}),
    });
    if (job) {
      if (state.token !== token || element("broadcastView").hidden) throw new Error("Stream setup cancelled.");
      const path = `/api/lives/${room.id}/browser`;
      const session = await api(path + "/start", {method: "POST"});
      job.path = path + "/" + session.session_id;
      job.room = room.id;
      job.token = token;
      broadcast = job;
      record(job);
      if (job.video) await job.video.play();
    }
    element("liveTitle").value = "";
    element("permanentRoom").checked = false;
    await openLive(room.id);
  } catch (error) {
    if (job) stopCapture(job);
    notice(error.message, true);
  } finally { button.disabled = false; }
}

function setupBroadcastUI() {
  element("broadcastChannel").addEventListener("change", updateBroadcastForm);
  element("broadcastSource").addEventListener("change", updateBroadcastForm);
  element("liveForm").addEventListener("submit", startBroadcast);
  element("endBroadcast").addEventListener("click", endBroadcast);
  element("copyLiveLink").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(location.href); notice("Live link copied"); }
    catch { notice("Copy the link from your address bar.", true); }
  });
  window.addEventListener("beforeunload", event => {
    if (broadcast) {
      event.preventDefault();
      event.returnValue = true;
    }
  });
}
