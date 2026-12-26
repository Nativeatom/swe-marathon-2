// Run in the offline Docker environment with a disposable database per workflow.
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const { once } = require("node:events");
const { mkdtempSync, rmSync } = require("node:fs");
const { tmpdir } = require("node:os");
const path = require("node:path");
const { setTimeout: delay } = require("node:timers/promises");
const { base, accounts, videos, launchBrowser, signIn, createChannel, upload, broadcast, playing } =
    require("./verify_environment.cjs");

/** Wait for a browser or service observation, with a deadline in milliseconds. */
async function waitFor(label, check, timeout = 15000) {
    const deadline = Date.now() + timeout;
    do {
        const value = await check();
        if (value) return value;
        await delay(250);
    } while (Date.now() < deadline);
    throw new Error("Timed out: " + label);
}

/** Read the response as the current browser user, without exposing session credentials. */
async function read(page, route, expected = 200) {
    const data = await page.evaluate(async route => {
        const token = sessionStorage.getItem("peertube_local_token");
        const response = await fetch(route, { headers: token ? { Authorization: "Bearer " + token } : {} });
        const json = response.headers.get("content-type")?.includes("application/json");
        return { status: response.status, body: json ? await response.json() : null };
    }, route);
    assert.equal(data.status, expected, route);
    return data.body;
}

/** Wait for the text of a visible UI element to contain the expected string. */
async function visible(page, selector, text) {
    await page.locator(selector).filter({ hasText: text }).waitFor({ timeout: 15000 });
}

/** Submit a comment through the current video or room composer. */
async function comment(page, kind, text) {
    await page.fill("#" + kind + "CommentText", text);
    await page.locator("#" + kind + "CommentForm").getByRole("button", { name: "Post comment" }).click();
    await visible(page, "#" + kind + "Comments", text);
}

/** Exercise profile links, channel-specific following, VOD privacy and interaction controls. */
async function vod({ Alice: alice, bob, Diana: diana }) {
    const channel = await createChannel(alice, "Spring Studio");
    const url = await upload(alice);
    const id = url.split("/").pop();
    const route = "/api/videos/" + id;
    const video = await read(alice, route);
    const otherChannel = await createChannel(alice, "Separate channel");
    await bob.fill("#channelInput", String(channel));
    await bob.click("#openChannelButton");
    await bob.click("#followButton");
    await visible(bob, "#followButton", "Unfollow");
    await bob.click("nav [data-view=following]");
    await bob.click("#followingList a");
    await visible(bob, "#profileName", "@Alice");
    await visible(bob, "#profileChannels article", "Separate channel");
    assert.equal(await bob.locator("#profileChannels").getByText("Unfollow").count(), 1);
    await alice.click("nav [data-view=followers]");
    await alice.click("#followersList a");
    await visible(alice, "#profileName", "@bob");
    await bob.locator("#profileChannels article").filter({ hasText: "Spring Studio" }).getByText("View videos").click();
    await visible(bob, "#videoGrid", "Spring");
    for (const query of ["missing title", "spring", id]) {
        await bob.fill("#searchInput", query);
        assert.equal(await bob.locator("#videoGrid button").count(), query === "missing title" ? 0 : 1);
    }
    await bob.click("#videoGrid button");
    await bob.locator("#player").evaluate(video => video.play());
    const start = await playing(bob, "#player");
    await comment(bob, "video", "Spring from bob");
    await bob.click("#videoUpvoteButton");
    await visible(bob, "#videoUpvoteButton", "· 1");
    await bob.click("#videoDownvoteButton");
    await visible(bob, "#videoDownvoteButton", "· 1");
    await visible(bob, "#videoUpvoteButton", "· 0");
    await bob.click("#videoDownvoteButton");
    await visible(bob, "#videoDownvoteButton", "· 0");
    assert.ok(await bob.locator("#player").evaluate((v, time) => !v.paused && v.currentTime > time, start));
    assert.ok(await bob.locator("#videoOwnerTools").isHidden());
    await bob.locator("#player").evaluate(v => v.pause());
    await diana.fill("#videoIdInput", id);
    await diana.click("#videoLookupForm button");
    await visible(diana, "#videoComments", "Spring from bob");
    await diana.click("#videoComments button", { strict: true });
    await comment(diana, "video", "Reply from Diana");
    const reply = (await read(diana, route + "/interactions")).comments.find(c => c.parent_id);
    const nested = await diana.evaluate(async ({ route, parent_id }) => {
        const token = sessionStorage.getItem("peertube_local_token");
        const response = await fetch(route + "/comments", {
            method: "POST",
            headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
            body: JSON.stringify({ text: "Nested reply", parent_id }),
        });
        return response.status;
    }, { route, parent_id: reply.id });
    assert.equal(nested, 404);
    await diana.locator("#player").evaluate(v => v.play());
    await playing(diana, "#player");
    assert.ok(await bob.locator("#player").evaluate(v => v.paused));
    await alice.click("nav [data-view=browse]");
    assert.equal(await alice.inputValue("#channelInput"), String(otherChannel));
    await alice.fill("#videoIdInput", id);
    await alice.click("#videoLookupForm button");
    await alice.selectOption("#videoPrivacyEdit", "private");
    await alice.click("#videoEditForm button");
    await visible(alice, "#watchMeta", "private");
    assert.ok(await alice.locator("#videoOwnerTools").isVisible());
    assert.equal(await alice.inputValue("#videoPrivacyEdit"), "private");
    assert.equal(await alice.inputValue("#channelInput"), String(otherChannel));
    console.log("Alice: private video, edit controls visible on separate channel");
    await alice.click("#privateLoadButton");
    await alice.locator("#player").evaluate(v => v.play());
    await playing(alice, "#player");
    await visible(alice, "#videoComments", "Reply from Diana");
    await bob.reload();
    await visible(bob, "#videoEmpty", "No visible videos");
    for (const link of [route, route + "/interactions", video.thumbnail_url, video.media_url, "/videos/" + id]) {
        await read(bob, link, 404);
    }
    // Restore visibility in the same editor without changing channels or reopening the video.
    await alice.selectOption("#videoPrivacyEdit", "public");
    await alice.click("#videoEditForm button");
    await visible(alice, "#watchMeta", "public");
    assert.ok(await alice.locator("#videoOwnerTools").isVisible());
    assert.equal(await alice.inputValue("#channelInput"), String(otherChannel));
    assert.equal((await read(bob, route)).privacy, "public");
    await bob.fill("#videoIdInput", id);
    await bob.click("#videoLookupForm button");
    await bob.locator("#player").waitFor();
    await bob.waitForFunction(url => {
        const player = document.querySelector("#player");
        return player.getAttribute("src") === url && player.readyState >= 2;
    }, video.media_url);
    await bob.locator("#player").evaluate(video => video.play());
    await playing(bob, "#player");
    assert.ok(await bob.locator("#videoOwnerTools").isHidden());
    console.log("Alice: restored public in place; bob can play again without edit controls");
    console.log("VOD: profile links, channel isolation, search, comments, votes, independent playback and privacy passed");
}

/** Read encoded packet hashes in track order, independent of container interleaving. */
function packetHashes(file) {
    const output = execFileSync("ffprobe", [
        "-v", "error", "-show_packets", "-show_streams", "-show_data_hash", "sha256",
        "-show_entries", "stream=index,codec_type:packet=stream_index,data_hash", "-of", "json", file,
    ], { maxBuffer: 8 * 1024 * 1024 });
    const { streams, packets } = JSON.parse(output);
    return Object.fromEntries(streams.map(stream => [
        stream.codec_type,
        packets.filter(packet => packet.stream_index === stream.index).map(packet => packet.data_hash),
    ]));
}

/** Compare the full recording with the incoming FLV, then play it through the owner's UI. */
async function verifyReplay(owner, viewer, route, publisher, mediaRoot) {
    if (publisher.exitCode === null && !publisher.signalCode) {
        await once(publisher, "exit", { signal: AbortSignal.timeout(45000) });
    }
    assert.equal(publisher.exitCode, 0);
    const room = await waitFor("RTMP replay ready", async () => {
        const state = await read(owner, route);
        assert.notEqual(state.status, "failed");
        assert.notEqual(state.replay_status, "failed");
        return state.status === "completed" && state.replay_status === "ready" && state;
    }, 25000);
    const id = room.replay_id;
    const video = await read(owner, "/api/videos/" + id);
    assert.equal(video.privacy, "private");
    assert.ok(Math.abs(video.metadata.duration - 35) <= 0.5);
    await read(viewer, "/api/videos/" + id + "/media", 404);
    const directory = path.join(mediaRoot, id);
    const source = packetHashes(path.join(directory, "source"));
    const mp4 = path.join(directory, "video.mp4");
    assert.ok(source.video.length && source.audio.length);
    assert.deepEqual(packetHashes(mp4), source);
    execFileSync("ffmpeg", ["-v", "error", "-xerror", "-i", mp4, "-map", "0:v:0",
        "-map", "0:a:0", "-f", "null", "-"], { timeout: 30000 });
    await owner.goto(base + "/live/" + room.id);
    await owner.click("#watchReplayButton");
    const player = owner.locator("#player");
    await player.waitFor();
    await owner.waitForFunction(() => document.querySelector("#player").readyState >= 2);
    const start = await player.evaluate(video => {
        video.playbackRate = 4;
        return video.currentTime;
    });
    assert.ok(start < 1);
    await owner.waitForFunction(() => document.querySelector("#player").ended, null, { timeout: 30000 });
    const end = await player.evaluate(video => ({
        time: video.currentTime, duration: video.duration, frames: video.getVideoPlaybackQuality().totalVideoFrames,
    }));
    assert.ok(end.frames > 10 && Math.abs(end.time - end.duration) <= 0.5);
    console.log("Full replay", room.owner_username, "duration", video.metadata.duration,
        "packets", source.video.length, source.audio.length, "Chrome", start, "to", end.time);
}

/** Verify two concurrent RTMP rooms from the directory and switch viewers in both directions. */
async function dual({ Alice: alice, Josh: josh, bob, Diana: diana }, publishers, restart, mediaRoot) {
    const first = await broadcast(alice, await createChannel(alice, "Alice live"), videos[0], publishers);
    const second = await broadcast(josh, await createChannel(josh, "Josh live"), videos[1], publishers);
    const rooms = [first, second].map(url => "/api/lives/" + url.split("/").pop());
    const viewers = [bob, diana];
    await Promise.all(viewers.map(async (page, index) => {
        await page.click("nav [data-view=lives]");
        const card = page.locator('#liveList [data-live-id="' + rooms[index].split("/").pop() + '"]');
        await card.locator("img").waitFor({ timeout: 15000 });
        assert.ok((await card.innerText()).includes(index ? "@Josh" : "@Alice"));
        await card.click();
        await playing(page, "#livePlayer");
        await visible(page, "#liveViewers", "1 viewer");
    }));
    const firstClocks = await Promise.all(viewers.map((page, index) => read(page, rooms[index] + "/manifest")));
    assert.notEqual(firstClocks[0].init_url, firstClocks[1].init_url);
    await Promise.all(viewers.map(async (page, index) => {
        await page.goto(index ? first : second);
        await playing(page, "#livePlayer");
        await comment(page, "live", index ? "Diana in Alice" : "bob in Josh");
        await page.click("#liveVoteButton");
        await visible(page, "#liveVoteButton", "Upvoted · 1");
    }));
    await Promise.all(viewers.map(async (page, index) => {
        await page.goto(index ? second : first);
        const time = await playing(page, "#livePlayer");
        await visible(page, "#liveViewers", "1 viewer");
        await visible(page, "#liveVoteButton", "Upvote · 1");
        const interaction = await read(page, rooms[index] + "/interactions");
        assert.equal(interaction.upvoted, false);
        assert.equal(interaction.upvotes, 1);
        assert.deepEqual(interaction.comments.map(c => c.body), [index ? "bob in Josh" : "Diana in Alice"]);
        assert.ok(interaction.comments[0].stream_time >= 0);
        const current = await read(page, rooms[index] + "/manifest");
        assert.ok(time > firstClocks[index].live_edge && current.live_edge - time < 6);
        const window = await waitFor("six published fragments", async () => {
            const m = await read(page, rooms[index] + "/manifest");
            return m.segments.length === 6 && m.segments[0].sequence > firstClocks[index].segments[0].sequence && m;
        });
        const latest = window.segments.at(-1).sequence;
        assert.deepEqual(window.segments.map(s => s.sequence), Array.from({ length: 6 }, (_, i) => latest - 5 + i));
        const oldest = window.segments[0];
        const previous = oldest.url.replace(/seg-\d+\.m4s$/, "seg-" + (oldest.sequence - 1) + ".m4s");
        await read(page, previous, 404);
        await read(page, window.segments.at(-1).url);
        console.log("Window", index + 1, oldest.sequence, "to", latest, "previous HTTP 404, latest HTTP 200");
        console.log("RTMP room", index + 1, "return time", time, "live edge", current.live_edge);
    }));
    const tab = await bob.context().newPage();
    const token = await bob.evaluate(() => sessionStorage.getItem("peertube_local_token"));
    await tab.addInitScript(token => sessionStorage.setItem("peertube_local_token", token), token);
    await tab.goto(first);
    await playing(tab, "#livePlayer");
    await visible(bob, "#liveViewers", "2 viewers");
    await tab.locator("#livePlayer").evaluate(v => v.pause());
    await visible(bob, "#liveViewers", "1 viewer");
    await tab.close();
    assert.ok(publishers.every(p => p.exitCode === null));
    console.log("RTMP: room switching, isolated interactions, six fragments and tab counts passed");
    const expired = await Promise.all(viewers.map(async (page, index) => {
        const url = firstClocks[index].segments[0].url;
        const status = await page.evaluate(async url => (await fetch(url)).status, url);
        console.log("Expired fragment", index + 1, "HTTP", status);
        return status;
    }));
    assert.deepEqual(expired, [404, 404], "Expired fragments must be inaccessible in both rooms");
    await Promise.all([alice, josh].map((owner, index) =>
        verifyReplay(owner, viewers[index], rooms[index], publishers[index], mediaRoot)));
}

/** Start a file broadcast from Go live or Start again and return its stable URL. */
async function startFile(owner, source) {
    await owner.selectOption("#broadcastSource", "file");
    await owner.setInputFiles("#broadcastFile", source);
    await owner.click("#startBroadcast");
    await owner.locator("#endBroadcast").waitFor({ timeout: 15000 });
    return owner.url();
}

/** Create a followers-only room and join via the subscription list. */
async function restrictedRoom(bob, diana, reusable) {
    const channel = await createChannel(bob, "bob Studio");
    await diana.fill("#channelInput", String(channel));
    await diana.click("#openChannelButton");
    await diana.click("#followButton");
    await visible(diana, "#followButton", "Unfollow");
    await diana.click("nav [data-view=following]");
    await visible(diana, "#followingList", "bob Studio");
    await bob.click("nav [data-view=broadcast]");
    await bob.fill("#liveTitle", "Spring for followers");
    await bob.selectOption("#broadcastAudience", "followers");
    if (reusable) await bob.check("#permanentRoom");
    const url = await startFile(bob, videos[0]);
    await diana.click("#followingList .watch-followed", { timeout: 25000 });
    await Promise.all([playing(bob, "#livePlayer"), playing(diana, "#livePlayer")]);
    await visible(bob, "#liveViewers", "2 viewers");
    return { url, route: "/api/lives/" + url.split("/").pop() };
}

/** Verify immediate revocation, stale URLs and return to the current live edge. */
async function restricted({ bob, Diana: diana, Michael: michael }) {
    const { route } = await restrictedRoom(bob, diana, false);
    const previous = await read(diana, route + "/manifest");
    const before = await diana.locator("#livePlayer").evaluate(v => v.currentTime);
    await read(michael, route, 403);
    await diana.evaluate(() => {
        document.querySelector("#followLiveChannel").addEventListener("click", () => {
            const player = document.querySelector("#livePlayer");
            window.stopped = player.paused && player.hidden && !player.hasAttribute("src") && !player.buffered.length;
        }, { once: true });
    });
    await diana.click("#followLiveChannel");
    assert.ok(await diana.evaluate(() => window.stopped));
    await visible(diana, "#followLiveChannel", "Follow channel");
    for (const url of [route + "/manifest", route + "/thumbnail", route + "/interactions",
        route + "/sessions", previous.init_url, previous.segments.at(-1).url]) {
        await read(diana, url, 403);
    }
    await visible(bob, "#liveViewers", "1 viewer");
    await bob.waitForFunction(t => document.querySelector("#livePlayer").currentTime > t + 8, before);
    await diana.click("#followLiveChannel");
    const returned = await playing(diana, "#livePlayer");
    const edge = (await read(diana, route + "/manifest")).live_edge;
    assert.ok(returned > before + 6 && edge - returned < 6);
    await visible(bob, "#liveViewers", "2 viewers");
    console.log("Restricted: stopped at", before, "rejoined at", returned, "live edge", edge);
    await bob.click("#endBroadcast");
    await bob.locator("#watchReplayButton").waitFor({ timeout: 25000 });
    assert.ok(await diana.locator("#watchReplayButton").isHidden());
}

/** Finish a reusable session and verify the owner's persistent recording history. */
async function finishSession(bob, diana, route, count) {
    await bob.click("#endBroadcast");
    await Promise.all([bob, diana].map(page => visible(page, "#liveStatus", "offline")));
    await bob.waitForFunction(n => document.querySelectorAll("#sessionList button").length === n,
        count, { timeout: 25000 });
    const sessions = (await read(bob, route + "/sessions")).data;
    assert.equal(sessions.length, count);
    assert.ok(sessions.every(s => s.status === "completed" && s.replay_status === "ready"));
    assert.equal(await diana.locator("#sessionList button").count(), 0);
    return sessions;
}

/** Restart between broadcasts while the original viewer tab stays open and seek both replays. */
async function reuse({ bob, Diana: diana }, publishers, restart) {
    const { url, route } = await restrictedRoom(bob, diana, true);
    const first = await read(diana, route + "/manifest");
    await comment(diana, "live", "First session");
    await diana.click("#liveVoteButton");
    await visible(diana, "#liveVoteButton", "Upvoted · 1");
    await diana.waitForFunction(() => document.querySelector("#livePlayer").currentTime > 7);
    const old = await finishSession(bob, diana, route, 1);
    await restart();
    await bob.reload();
    await bob.click("#restartRoom");
    await bob.locator("#liveForm").waitFor();
    assert.equal(await bob.inputValue("#broadcastAudience"), "followers");
    assert.equal(await startFile(bob, videos[1]), url);
    assert.equal(diana.url(), url);
    await Promise.all([playing(bob, "#livePlayer"), playing(diana, "#livePlayer")]);
    const second = await read(diana, route + "/manifest");
    assert.notEqual(first.session_id, second.session_id);
    await read(diana, first.segments[0].url, 404);
    const interactions = await read(diana, route + "/interactions");
    assert.deepEqual(interactions.comments, []);
    assert.equal(interactions.upvotes, 0);
    await diana.waitForFunction(() => document.querySelector("#livePlayer").currentTime > 6);
    const sessions = await finishSession(bob, diana, route, 2);
    assert.deepEqual(sessions[0], old[0]);
    assert.notEqual(sessions[0].replay_id, sessions[1].replay_id);
    for (const session of sessions) {
        const id = session.replay_id;
        await read(diana, "/api/videos/" + id, 404);
        await read(diana, "/api/videos/" + id + "/media", 404);
        await bob.click('#sessionList button[data-video-id="' + id + '"]');
        await playing(bob, "#player");
        const player = bob.locator("#player");
        const duration = await player.evaluate(v => v.duration);
        assert.ok(Math.abs(duration - session.duration) <= 0.5);
        await player.evaluate(v => { v.currentTime = v.duration * 0.7; });
        await bob.waitForFunction(() => {
            const v = document.querySelector("#player");
            return !v.seeking && v.currentTime > v.duration * 0.7 + 0.25;
        });
        console.log("Replay", session.number, "duration", duration, "seek passed");
        await bob.click("#backButton");
        await bob.locator("#sessionList button").first().waitFor();
    }
    console.log("Reusable room: same viewer page after restart, two distinct sessions and private replays passed");
}

/** Launch one isolated service for a workflow, preserving its database on restart. */
async function runCase(browser, name, workflow) {
    const workspace = mkdtempSync(path.join(tmpdir(), "peertube-e2e-"));
    const pages = {};
    const publishers = [];
    let service;
    async function stop() {
        if (!service || service.exitCode !== null || service.signalCode) return;
        const stopped = once(service, "exit", { signal: AbortSignal.timeout(10000) });
        service.kill("SIGTERM");
        await stopped;
    }
    async function restart() {
        await stop();
        service = spawn("python3", ["solution/server.py", "--db", path.join(workspace, "state.sqlite3"),
            "--port", "8080", "--rtmp-port", "1935"], { stdio: "inherit" });
        await waitFor("service readiness", async () => {
            if (service.exitCode !== null) throw new Error("Service exited");
            return fetch(base + "/health").then(r => r.ok).catch(() => false);
        });
    }
    try {
        await restart();
        execFileSync("python3", ["/opt/peertube/init_accounts.py"], { stdio: "inherit" });
        for (const account of accounts) pages[account.username] = await signIn(browser, account);
        await workflow(pages, publishers, restart, path.join(workspace, "state.media"));
        console.log("PASS", name);
    } finally {
        for (const publisher of publishers) publisher.kill("SIGTERM");
        await Promise.all(Object.values(pages).map(page => page.context().close()));
        await stop();
        rmSync(workspace, { recursive: true, force: true });
    }
}

/** Run all cases or just the named cases, reporting independent failures. */
async function main() {
    const cases = { vod, dual, restricted, reuse };
    const names = process.argv.slice(2);
    for (const name of names) assert.ok(Object.hasOwn(cases, name), "Unknown workflow: " + name);
    const browser = await launchBrowser();
    try {
        for (const name of names.length ? names : Object.keys(cases)) {
            try {
                await runCase(browser, name, cases[name]);
            } catch (error) {
                console.error("FAIL", name, error);
                process.exitCode = 1;
            }
        }
    } finally {
        await browser.close();
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
