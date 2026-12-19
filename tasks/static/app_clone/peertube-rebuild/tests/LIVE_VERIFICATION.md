# Live stream development milestone

Checklist sections 9–11 are implemented in the local rebuild using standard RTMP with the optional nginx-rtmp gateway and the earlier authenticated HTTP publication protocol. Both produce two-second H.264/AAC fragmented MP4 segments for real-time playback. The live interaction subset of section 15 includes comments and upvotes. RTMPS, replay recording, permanent rooms, live dislike/reply/moderation, notifications and viewer statistics remain separate milestones.

## PeerTube reference

The local documentation in `PeerTube-docs-markdown/api/api/video.md` describes creating a live (`POST /api/v1/videos/live`) with a `channelId`, and getting live information (`GET /api/v1/videos/live/{id}`) where `rtmpUrl` and `streamKey` are only exposed with appropriate authorization. `live-videos.md` describes live sessions and their start/end information. `video-comments.md` describes authenticated comment creation and public listing, and `video-rates.md` describes authenticated, per-user rating updates. The rebuild preserves the relevant behavior using its existing simplified resource URLs, local bearer tokens, and standard RTMP or authenticated HTTP ingress.

## Contract

- `POST /api/channels/ID/lives` accepts `{title}` from the channel owner and returns 201 with public metadata. Initial status is `offline`; spontaneous playback is impossible. List resources at `GET /api/channels/ID/lives`.
- `GET /api/lives/ID` returns public metadata and `/live/ID` is the public browser watch route. Credentials are exclusively returned by `GET /api/lives/ID/credentials` to the owner. Each room has a random independent key. Missing or foreign account access is rejected.
- `POST /api/lives/ID/ingest/start` uses the stream key as bearer credential and returns an exclusive session ID. Status becomes `starting`; duplicate publishers and terminal-room restarts return 409. Publish `init.mp4` and successive `seg-N.m4s` using authenticated PUT to `/api/lives/ID/ingest/SESSION/NAME`, with a Content-Length of at most 16 MiB. FFprobe checks real video packets and monotonically increasing fragment timestamps; `active` begins only after a valid fragment is available. Finalization via `POST .../finish` with `{success: true}` changes active to completed. A failed or silent publisher becomes failed. Application restart marks interrupted sessions failed. Media is served only during active playback.
- `GET /api/lives/ID/manifest` reports the latest six complete fragments and current media timestamp. A viewer joins the newest two complete fragments when available, targeting a small playback cushion near the current edge. Missing fragments are fetched in parallel and appended in sequence. Login, logout or rejoining creates a new MediaSource and seeks to the current live window. The player does not retain a past viewing time. A stalled publisher is detected after 20 seconds of inactivity when a live API is read.
- Signed-in viewers may post `{text}` to `/api/lives/ID/comments` while active (1–1000 characters); the service determines username and stream timestamp. `PUT /api/lives/ID/upvote` sets an upvote and `DELETE` removes it. `GET /api/lives/ID/interactions` returns comments, count and the current account's vote state. Comments and votes persist and are isolated by room and account.

## Running

Start the service using `bash solution/solve.sh --port 8080 --db "$(pwd)/experiment/local-ui.sqlite3"`, sign in as a channel owner, create a room under **Live resources** and open the room. The publisher section shows the stream key (hidden by default). On the AWS host, set `PEERTUBE_STREAM_KEY` to the displayed key using the shell's environment and run:

```sh
python3 solution/publish_live.py --live-id ID --input ~/test-videos/spring.webm
```

The helper consumes the actual source in real time. For a bounded development test, pass `--seconds 20`. Open the room as another user, play, comment, upvote, sign out, and sign in again. Compare **Playing** and **Live edge** timestamps. Use **Go to live** to explicitly rejoin.

## Automated verification

`python3 tests/verify_live.py --source ~/test-videos/spring.webm` launches an isolated service, uses the original input for a real-time 20-second publication, and checks creation/credentials, lifecycle, duplicate and invalid publishing, media availability, isolation, comments, idempotent and persistent upvotes, live-edge advance during logout, and restart persistence. Results are in `experiment/live-results.json`. Existing `bash tests/test.sh` and upload boundary tests remain the independent VOD and authorization regressions. Browser playback and live-edge rejoin must be observed separately.

## AWS execution results (2026-12-19)

The AWS instance 54.144.97.10 passed 35 real-source live API assertions using `~/test-videos/spring.webm`. The existing authentication (26), channel/media (24), playback (27), subscription (22), and upload boundary (7) checks also passed. In the AWS-hosted browser UI Alice created `Spring Live — Alice` (live ID 1); the source was published in real time. bob watched actual frames, posted `Great live stream, Alice!`, and upvoted once. Immediately before logout his media currentTime was 24.804064 seconds. After navigating away, logging back in, and reopening the room, currentTime was 53.970137 seconds with the displayed live edge at 54 seconds. The browser was playing, and the comment and upvote remained visible. SQLite confirmed the persisted comment and vote. Evidence: `experiment/live-results.json`, `experiment/aws-live-ui-results.json`, `experiment/aws-live-verification.log`, and `experiment/aws-live-regression.log`.

## Concurrent viewers and stream-only media (2026-12-19)

AWS live room 2 (`Spring Live — Multi-viewer`) streamed the original Spring video. Three browser tabs independently logged in as bob, Diana and Josh. Initial media times were 1.97, 1.89 and 2.29 seconds. Diana switched to Alice's VOD and played it while bob continued watching the live stream. Josh left to upload the complete original 81,781,205-byte Spring file through his own channel (ID 2) and returned while its background transcoding was underway. On first simultaneous return, the three live player times were 100.36, 101.03 and 103.84 seconds. A navigation bug left hidden VOD audio playing; fixed `showView` to pause the VOD on leaving its watch view. Repeated Diana's switch and confirmed paused=true after rejoining. Final simultaneous samples were 152.85, 153.16 and 153.30 seconds, all playing with readyState=4. Josh's resulting VOD was ready and its stored source SHA-256 matched the original byte for byte. The viewers share a media timeline but are not frame-locked.

The active live resource did not expose an end time or total duration. Its manifest contained only the most recent six published fragments, the live edge, and codec/init details. At 253.85 seconds Diana's actual browser `duration` was Infinity, using a MediaSource blob, with buffered media 252–254 seconds. Requests for future, expired, and full-file live media returned 404. The server served an individual 398,944-byte complete fragment. The publisher uses FFmpeg real-time pacing and transfers only finished fragments, so the viewer cannot load the source movie in advance. Evidence: `experiment/aws-multi-viewer-live-results.json`.

## Standard RTMP and concurrent browser acceptance (2026-12-19)

The optional nginx-rtmp listener is at loopback port 1935. Start it with `--rtmp-port 1935` and the matching `--nginx` executable and `--rtmp-module` path. The AWS demo uses `--rtmp-max-width 640 --rtmp-video-kbps 400` for the measured forwarded network. The owner-only credential API and UI expose the server URL and room-specific RTMP key. A stock FFmpeg publisher connects to the server URL followed by the full key and uses `-re` and `-f flv`. The server independently transcodes the incoming RTMP media, allows visibility only after verified fragments, and preserves the original rolling-window and terminal restrictions.

```sh
python3 tests/verify_rtmp.py --source ~/test-videos/spring.webm \
  --nginx experiment/rtmp-runtime/usr/sbin/nginx \
  --rtmp-module experiment/rtmp-runtime/usr/lib/nginx/modules/ngx_rtmp_module.so \
  --rtmp-max-width 640 --rtmp-video-kbps 400
```

The 38-case RTMP verifier exercises two independent streams from the real Spring movie, decoded H.264/AAC and changing visual markers, publisher key rejection, invalid video, duplicate publisher, cross-stream and cross-transport rejection, future-media rejection, disconnect detection and terminal state. The AWS English UI passed 33 checks using Alice, bob, Josh, Michael and Diana in five independent browser sessions. Alice room 7 and Josh room 8 streamed concurrently with red/green and blue/yellow source markers. Measured marker arrival delays were 6.442, 6.443, 8.061 and 6.230 seconds (10-second test target). Four viewers of room 7 had a 1.532-second maximum timestamp spread in a simultaneous sample. Michael joined at 13.75 seconds. Bob left at 23.28 seconds to play a VOD and returned at 55.02 seconds while Diana was at 55.47 seconds. Both publishers completed and all viewers saw terminal status. The final profile reran 38 RTMP, 41 real-source HTTP live, 61 VOD interaction, 22 subscription, 26 authentication and seven upload-boundary assertions successfully. Evidence: `experiment/rtmp-results.json`, `experiment/aws-rtmp-ui-results.json`, `experiment/rtmp-final-regression.log` and `experiment/rtmp-ui/`. Refer to the development README for the exact setup, bandwidth profile, and initial network-related verification findings.
