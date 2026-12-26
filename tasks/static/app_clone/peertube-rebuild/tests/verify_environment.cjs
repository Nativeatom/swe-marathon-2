// Run against a fresh, initialized loopback service with RTMP enabled.
const { chromium } = require("playwright");
const { spawn } = require("node:child_process");
const assert = require("node:assert/strict");
const path = require("node:path");
const { existsSync } = require("node:fs");
const { once } = require("node:events");
const { setTimeout: delay } = require("node:timers/promises");

const base = "http://127.0.0.1:" + (process.env.HTTP_PORT || "8080");
const resources = process.env.PEERTUBE_RESOURCES || path.resolve(__dirname, "../environment/resources");
const { accounts } = require(path.join(resources, "test_accounts.json"));
const videos = require(path.join(resources, "videos/manifest.json"))
    .map(item => path.join(resources, "videos", item.file));

/** Sign in through the UI in an isolated context and return the verified page.
 * @param {import("playwright").Browser} browser
 * @param {{username:string,password:string}} account
 * @returns {Promise<import("playwright").Page>}
 */
async function signIn(browser, account) {
    const page = await (await browser.newContext()).newPage();
    await page.goto(base + "/app");
    await page.click("#authButton");
    await page.fill("#username", account.username);
    await page.fill("#password", account.password);
    await page.click("#authSubmit");
    await page.waitForFunction(name => document.querySelector("#authButton").textContent === name + " · Sign out",
        account.username);
    console.log("UI login:", account.username);
    return page;
}

/** Use the signed-in owner's session to create a room and start a 35-second RTMP feed.
 * @param {import("playwright").Page} owner
 * @param {number} channel
 * @param {string} source Local video with sound.
 * @param {import("node:child_process").ChildProcess[]} publishers Processes owned by the caller.
 * @returns {Promise<string>} Public room URL, without the publishing key.
 */
async function broadcast(owner, channel, source, publishers) {
    const token = await owner.evaluate(() => sessionStorage.getItem("peertube_local_token"));
    const headers = { Authorization: "Bearer " + token };
    const room = await owner.request.post(base + "/api/channels/" + channel + "/lives",
        { headers, data: { title: path.basename(source) } });
    assert.ok(room.ok());
    const { id } = await room.json();
    const result = await owner.request.get(base + "/api/lives/" + id + "/credentials", { headers });
    assert.ok(result.ok());
    const credentials = await result.json();
    const publisher = spawn("ffmpeg", [
        "-nostdin", "-loglevel", "error", "-re", "-i", source, "-t", "35",
        "-vf", "scale=960:-2", "-r", "24", "-c:v", "libx264", "-threads", "2",
        "-preset", "veryfast", "-tune", "zerolatency", "-g", "48", "-sc_threshold", "0",
        "-pix_fmt", "yuv420p", "-b:v", "1000k", "-c:a", "aac", "-b:a", "96k",
        "-f", "flv", credentials.rtmp_url + "/" + credentials.rtmp_stream_key,
    ], { stdio: "ignore" });
    publishers.push(publisher);
    return base + "/live/" + id;
}

/** Wait for decoded video frames and an advancing playback clock in a visible player.
 * @param {import("playwright").Page} page
 * @param {string} selector
 * @returns {Promise<number>} Observed playback time in seconds.
 */
async function playing(page, selector) {
    const player = page.locator(selector);
    await player.waitFor();
    const start = await player.evaluate(video => video.currentTime);
    await page.waitForFunction(({ selector, start }) => {
        const video = document.querySelector(selector);
        return !video.paused && video.currentTime > start + 2 && video.getVideoPlaybackQuality().totalVideoFrames > 10;
    }, { selector, start }, { timeout: 25000 });
    return player.evaluate(video => video.currentTime);
}

/** Launch the browser installed in the test environment.
 * @returns {Promise<import("playwright").Browser>} Browser owned by the caller.
 */
async function launchBrowser() {
    return chromium.launch({
        // The Docker image installs full Chromium with --no-shell.
        channel: process.env.CHROME_PATH ? undefined :
            existsSync("/opt/google/chrome/chrome") ? "chrome" : "chromium",
        executablePath: process.env.CHROME_PATH,
        args: ["--autoplay-policy=no-user-gesture-required"],
    });
}

/** Create a channel through the owner's browser and wait until it is selected.
 * @param {import("playwright").Page} owner Signed-in creator.
 * @param {string} name Channel name.
 * @returns {Promise<number>} New channel ID.
 */
async function createChannel(owner, name) {
    await owner.click("nav [data-view=channel]");
    await owner.fill("#createChannelName", name);
    const response = owner.waitForResponse(r => r.url() === base + "/api/channels" && r.status() === 201);
    await owner.click("#createChannelForm button");
    const created = await response;
    const { id } = await created.json();
    await owner.locator("#channelSummary").filter({ hasText: name }).waitFor();
    return id;
}

/** Upload the first real sample to the selected channel and wait for processing.
 * @param {import("playwright").Page} owner Signed-in creator with a selected channel.
 * @returns {Promise<string>} Public watch URL.
 */
async function upload(owner) {
    await owner.click("nav [data-view=upload]");
    await owner.fill("#uploadTitle", "Spring");
    await owner.setInputFiles("#uploadFile", videos[0]);
    await owner.click("#uploadButton");
    await owner.locator("#player").waitFor({ timeout: 180000 });
    return owner.locator("#nativeWatchLink").evaluate(link => link.href);
}

/** Exercise the five accounts, a real upload, seeking and simultaneous RTMP playback.
 * @returns {Promise<void>} Rejects on any failed check and closes owned resources.
 */
async function run() {
    const browser = await launchBrowser();
    const publishers = [];
    try {
        assert.equal(accounts.length, 5);
        const pages = await Promise.all(accounts.map(account => signIn(browser, account)));
        const byName = Object.fromEntries(accounts.map((account, index) => [account.username, pages[index]]));
        const { Alice: alice, bob, Josh: josh, Michael: michael, Diana: diana } = byName;
        const channels = [];
        for (const owner of [alice, josh]) {
            channels.push(await createChannel(owner, "Demo " + channels.length));
        }
        const url = await upload(alice);
        await michael.goto(url);
        await michael.locator("#player").evaluate(video => video.play());
        const time = await playing(michael, "#player");
        await michael.locator("#player").evaluate(video => { video.currentTime = 60; });
        await michael.waitForFunction(() => document.querySelector("#player").currentTime > 61);
        console.log("VOD playback and seek:", time, "s to 61 s");
        await michael.locator("#player").evaluate(video => video.pause());

        const first = await broadcast(alice, channels[0], videos[0], publishers);
        const second = await broadcast(josh, channels[1], videos[1], publishers);
        assert.notEqual(first, second);
        await Promise.all([bob.goto(first), diana.goto(second)]);
        const clocks = await Promise.all([playing(bob, "#livePlayer"), playing(diana, "#livePlayer")]);
        assert.ok(publishers.every(publisher => publisher.exitCode === null));
        console.log("Concurrent RTMP playback:", first, clocks[0], second, clocks[1]);
        // Keep the gateway alive until both publishers finish and their recordings are ready.
        await Promise.all([alice, josh].map(async (owner, index) => {
            const room = [first, second][index];
            const id = room.split("/").pop();
            const publisher = publishers[index];
            if (publisher.exitCode === null && !publisher.signalCode) {
                await once(publisher, "exit", { signal: AbortSignal.timeout(45000) });
            }
            assert.equal(publisher.exitCode, 0);
            const token = await owner.evaluate(() => sessionStorage.getItem("peertube_local_token"));
            const headers = { Authorization: "Bearer " + token };
            const deadline = Date.now() + 20000;
            let state;
            do {
                const response = await owner.request.get(base + "/api/lives/" + id, { headers });
                assert.ok(response.ok());
                state = await response.json();
                if (state.replay_status === "ready" || state.status === "failed" || state.replay_status === "failed") break;
                await delay(500);
            } while (Date.now() < deadline);
            assert.equal(state.status, "completed");
            assert.equal(state.replay_status, "ready");
            console.log("RTMP completed and replay ready:", room);
        }));
    } finally {
        for (const publisher of publishers) publisher.kill("SIGTERM");
        await browser.close();
    }
}

module.exports = { base, accounts, videos, launchBrowser, signIn, createChannel, upload, broadcast, playing };
if (require.main === module) {
    run().catch(error => { console.error(error); process.exitCode = 1; });
}
