# Live stream development milestone

Checklist section 9 is implemented in the local rebuild. The real-time playback and social interaction subset requested for sections 10, 11 and 15 is included. The service uses an authenticated HTTP publication protocol with two-second fragmented MP4 segments produced by FFmpeg in real time. An external publisher can send standard H.264/AAC fMP4 media with the supplied helper. RTMP ingest, replay recording, permanent rooms, dislike/reply/moderation, notifications and viewer statistics are separate milestones.

## PeerTube reference

The local documentation in `PeerTube-docs-markdown/api/api/video.md` describes creating a live (`POST /api/v1/videos/live`) with a `channelId`, and getting live information (`GET /api/v1/videos/live/{id}`) where `rtmpUrl` and `streamKey` are only exposed with appropriate authorization. `live-videos.md` describes live sessions and their start/end information. `video-comments.md` describes authenticated comment creation and public listing, and `video-rates.md` describes authenticated, per-user rating updates. The rebuild preserves the relevant behavior using its existing simplified resource URLs, local bearer tokens, and HTTP instead of RTMP.

## Contract

- `POST /api/channels/ID/lives` accepts `{title}` from the channel owner and returns 201 with public metadata. Initial status is `offline`; spontaneous playback is impossible. List resources at `GET /api/channels/ID/lives`.
- `GET /api/lives/ID` returns public metadata and `/live/ID` is the public browser watch route. Credentials are exclusively returned by `GET /api/lives/ID/credentials` to the owner. Each room has a random independent key. Missing or foreign account access is rejected.
- `POST /api/lives/ID/ingest/start` uses the stream key as bearer credential and returns an exclusive session ID. Status becomes `starting`; duplicate publishers and terminal-room restarts return 409. Publish `init.mp4` and successive `seg-N.m4s` using authenticated PUT to `/api/lives/ID/ingest/SESSION/NAME`, with a Content-Length of at most 16 MiB. FFprobe checks real video packets and monotonically increasing fragment timestamps; `active` begins only after a valid fragment is available. Finalization via `POST .../finish` with `{success: true}` changes active to completed. A failed or silent publisher becomes failed. Application restart marks interrupted sessions failed. Media is served only during active playback.
- `GET /api/lives/ID/manifest` reports the latest six complete fragments and current media timestamp. A viewer joins the newest complete fragment, normally within one to two segment durations of the publisher. Login, logout or rejoining creates a new MediaSource and seeks to the current live window. The player does not retain a past viewing time. A stalled publisher is detected after 20 seconds of inactivity when a live API is read.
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

The six additional stream-only assertions were executed on AWS on 2026-12-19. All 41 live assertions passed. Evidence: experiment/aws-live-stream-only-verification.log.
