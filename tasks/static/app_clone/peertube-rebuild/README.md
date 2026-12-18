# PeerTube rebuild — development and verification guide

This guide records the current AWS development implementation, test coverage, and previous validation history.

## Current development state (2026-12-19)

The AWS development instance is `54.144.97.10`. The task is at `/home/ubuntu/swe-marathon-2/tasks/static/app_clone/peertube-rebuild`. The service uses the Python standard library, SQLite and the installed FFmpeg/FFprobe 8.0.1 package. The English browser UI is served by the same process. No external frontend runtime or Internet connection is needed during application execution. The implementation is a simplified, independently developed API inspired by PeerTube, without wire compatibility with the upstream OAuth or REST API.

| Checklist scope | Development status and verified behavior |
|---|---|
| 5. Authentication and authorization | Registration, login/logout, current account, owner checks, session persistence and isolation. 26 HTTP checks passed. |
| 6. Channels | Creation, owner rename, escaped public page, video/live association and privacy-filtered listing. |
| 7. Upload and media processing | JSON and binary uploads, asynchronous conversion, metadata, JPEG thumbnails, deletion and upload boundary handling. 24 channel/media and 7 upload boundary checks passed. |
| 8. VOD playback | HTML5 player, HTTP Range seeking, public/private access, title/privacy changes, and persistent ready media. 27 playback checks passed, plus real-source browser tests. |
| 9. Live resource management | Owner creation, channel association, independent ingestion keys, lifecycle, public room page and publisher-only credentials. |
| 10–11. Live ingestion/playback subset | Real-time FFmpeg publication over authenticated HTTP; fragmented MP4, rolling playback window, concurrent viewers and live-edge rejoining. RTMP/RTMPS ingestion remains pending. |
| 15. Comments and ratings | VOD comments, one-level replies, authorized comment deletion, likes/dislikes, rating changes/removal and aggregate counts. 61 API and 32 multi-user browser checks passed. The live subset supports comments and upvotes. |
| P2. Subscriptions | Follow/unfollow and individual followed-channel list, isolated and persistent. 22 checks passed. Notifications and federation remain pending. |

VOD interaction verification passed 61 API checks and 32 browser checks using the existing real Spring videos and five test accounts. Authentication (26), subscription (22) and real-source live (41) assertions were rerun successfully after the interaction change. The previous 106 checks (26 authentication, 24 channel/media, 27 VOD playback, 22 subscription and 7 upload boundaries) passed after live integration. These are development/functional checks with real-source supplementary tests. Harbor packaging, release pinning, upstream reference deployment, candidate-independent verifier integrity and a broader task evaluation remain unverified.

### Local operation on AWS

From the task root:

```sh
mkdir -p experiment
bash solution/solve.sh --port 8080 --db "$(pwd)/experiment/local-ui.sqlite3"
```

Open `http://127.0.0.1:8080/app` on the service host. A remote browser can access the loopback-bound service through SSH forwarding, for example:

```sh
ssh -i PATH_TO_AWS_KEY -N -L 127.0.0.1:8767:127.0.0.1:8080 ubuntu@54.144.97.10
```

Then open `http://127.0.0.1:8767/app`. Browser assets live in `solution/ui/{index.html,app.css,app.js,live.js}`. The account initializer is `python3 tests/setup_test_accounts.py`. It registers through the HTTP API, verifies login/current user and logs out. It can be repeated when credentials match and rejects an existing account with a different password. The fixture credentials were reconciled with the existing five accounts during VOD interaction development; all five match the persisted hashes and were used successfully for browser login. No database account passwords were changed. See `tests/TEST_ACCOUNTS.md` for the fixture workflow; use only synthetic test identities.

### Persisted test scenario

The demo database is `experiment/local-ui.sqlite3`; media files are stored beside it in `experiment/local-ui.media/`. The original movie is under `~/test-videos/spring.webm`, 81,781,205 bytes, SHA-256 `d691a199035cc7d295210b286f8f6734893c7d4358d228081af6f0da98a56343`. The source was transferred from the previously validated AWS fixture without modification. Experiment data and original/video media do not belong in Git.

| Test identity | Persisted ID | Scenario |
|---|---:|---|
| Alice | 1 | Owner of Alice Video Channel (channel 1), uploads Spring and publishes live rooms |
| bob | 2 | Follows Alice, watches public media, tests comment/upvote and denied owner actions |
| Josh | 3 | Owner of Josh Video Channel (channel 2), concurrent viewer and video uploader |
| Michael | 4 | Independent development test account |
| Diana | 5 | Independent viewer, switches between VOD and live |

Alice's VOD `Spring — Alice`, ID `e15566179b3e473999fce1f2e0d450f5`, is public/ready. Josh's independently uploaded `Spring — Josh (concurrent upload)`, ID `030548fbfb324719830cfb3a02c67161`, is public/ready, belongs to channel 2 and has the same source SHA-256. Two single-session live rooms were created: `Spring Live — Alice` (ID 1) and `Spring Live — Multi-viewer` (ID 2). Both completed after the source finished. To start another live publication, create a new room; reusable/permanent rooms are a separate milestone.

### Authentication, ownership and persistence

The API accepts JSON registration/login credentials. Usernames are case-sensitive (3–32 ASCII letters, digits or underscores); passwords are 8–128 characters. PBKDF2-SHA256 with a separate random salt for each user and 600,000 iterations protects stored passwords. Bearer session tokens are unpredictable, stored as hashes, expire after 24 hours, and can be revoked without affecting other sessions. Registration rejects unknown fields, duplicate usernames return 409 and authentication failures return 401. Server-side owner checks return 403 for cross-user writes or deletes. SQLite stores users, sessions, channels, resources and subscriptions. Reopening the database preserves valid sessions, revocations, IDs, ownership and ready media.

Relevant API endpoints: `POST /api/register`, `POST /api/login`, `GET /api/me`, `POST /api/logout`, `POST /api/channels`, `GET/PATCH /api/channels/ID`, public `GET /channels/ID`, and `GET /api/channels/ID/videos` or `/lives`. Channel ownership is derived from the authenticated token. Private video titles are filtered from both channel HTML and list responses for anonymous/non-owner viewers.

### VOD upload, processing and playback

Two upload entry points coexist:

- `POST /api/channels/ID/videos` accepts JSON `{title,data_base64}` up to a 32 MiB request. The owner-only binary endpoint `POST /api/channels/ID/upload?title=...` accepts `application/octet-stream` and a single exact `Content-Length`, up to 16 GiB. It checks authentication/ownership before reading, rejects missing length (411), oversize (413), invalid/empty data (400) and unsupported content type (415). Chunked/resumable upload is deferred. The binary adapter writes 1 MiB blocks to staging, with a 60-second read timeout; interrupted transfers leave no record or staging directory.
- Accepted uploads return 202 with one consistent video ID used by SQLite, worker, response and media directory. Jobs move `queued` → `processing` → `ready` or `failed`. FFprobe derives original duration, dimensions, video/audio codecs and audio presence. FFmpeg transcodes to H.264/yuv420p MP4 with AAC when the input has audio, produces a JPEG thumbnail and retains the complete original source. Processing uses CPU workers and a four-hour encode deadline. Interrupted jobs are marked failed at service restart; ready media persists.

`GET /api/videos/ID` returns metadata and media/thumbnail URLs once ready. `GET /api/videos/ID/media` streams the stored MP4 in bounded blocks; single byte-range requests support 206, Content-Range and Accept-Ranges. `GET /videos/ID` renders a native HTML5 player. Public media is available without login. Private watch page/metadata/thumbnail/media calls require the owner bearer token, otherwise return 404. The local UI can load private media through an authenticated whole-file blob for small VOD tests; this limitation is specific to private VOD and does not apply to the live player. `PATCH /api/videos/ID` updates the title; `PUT` atomically updates title and `public`/`private` visibility; owner-only `DELETE` removes the resource's API access. Disk garbage collection is deferred. Streamed responses handle client disconnects when seeking or leaving the player.

The independent real-video checks previously accepted the full Big Buck Bunny source on the earlier AWS instance. On the current host the complete Spring was uploaded again, the saved source hash matched, FFprobe confirmed H.264/yuv420p and AAC, 2048×858, 464.127 seconds. Actual browser playback and edits were tested as Alice and bob (see the dated log below).

### Follow/unfollow and account-specific permissions

Follow/unfollow is channel-based, consistent with PeerTube's channel subscriptions. `PUT /api/channels/ID/follow`, `DELETE /api/channels/ID/follow` and `GET /api/me/following` operate on the authenticated account's membership. SQLite's composite primary key prevents duplicate subscriptions. The list is per account, and its records contain channel ID/name, owner ID and username. The UI displays Follow/Unfollow and My following. A follower can reach a public channel and watch public resources, but cannot edit/delete another owner's resources or retrieve their private media. Unfollowing removes list membership; ordinary public access remains available. Follow is not a permission grant. Cross-instance follow, account-level subscriptions and notifications remain deferred.

### VOD comments and ratings

The ordinary-video interaction contract follows the behavior described in the local PeerTube API references `video-comments.md` and `video-rates.md`. These simplified routes use the existing bearer session and local video ID. Ready public videos expose their comments and aggregate counts to all viewers. For private videos every interaction route uses the same owner-only visibility rules as playback; unknown, removed, private-to-viewer, or unready resources respond with 404.

| Method and route | Behavior |
|---|---|
| `GET /api/videos/ID/interactions` | Returns `comments`, `upvotes`, `downvotes`, and the current account's `rating` (`like`, `dislike` or null). Each comment includes ID, author ID/name, parent ID, text, creation timestamp and the viewer-specific `can_delete` flag. |
| `POST /api/videos/ID/comments` | Authenticated viewer submits `{text}` or `{text,parent_id}`; trimmed text must contain 1–1000 characters. A parent ID must refer to a root comment on the same video. Returns 201 with the stored comment. |
| `DELETE /api/videos/ID/comments/COMMENT_ID` | Comment author or video/channel owner may delete the comment; deleting a root thread removes its replies. Returns 204; another signed-in viewer receives 403. |
| `PUT /api/videos/ID/rate` | Authenticated viewer submits `{rating:"like"}` or `{rating:"dislike"}`. One rating per user/video; replacing a rating updates both aggregate counts. Returns 204. |
| `DELETE /api/videos/ID/rate` | Removes only the current account's rating, idempotently. Returns 204. |

The database adds `video_comments` and `video_ratings` to the existing SQLite state. A composite primary key `(video_id,user_id)` guarantees one rating per account, including concurrent repeated requests. The server derives identity from the session and rejects unexpected fields or invalid input. Write transactions serialize interaction mutations with video deletion and privacy changes. Foreign keys cascade from a deleted VOD to its comments and ratings and from a deleted thread to its replies. The server stores comment text as plain text; the English watch UI renders it through text nodes, including reply indentation, sender and local timestamp. No interaction grants resource edit/delete privileges. Comment threading is one level of replies under a root thread.

In `/app`, the VOD watch panel displays independently toggleable Upvote and Downvote buttons, current aggregate counts, comments, a reply composer, and delete controls restricted by the server's permission flag. Signed-in viewers can switch or undo their rating by clicking the corresponding button. Anonymous visitors see the counts and comments with mutation controls disabled. The UI refreshes interaction state after writes and polls the visible watch panel approximately every five seconds without resetting media playback; a Refresh button also retrieves current state. Switching video or account invalidates stale interaction responses. All interaction state belongs to the video and the authenticated account.

Run `python3 tests/verify_vod_interactions.py` on AWS to repeat the API verification against a disposable SQLite snapshot containing the two persisted Spring VOD records and five test accounts. The original database and media are untouched by this test. The existing fixture passwords have been reconciled with the actual persisted accounts. This milestone adds ordinary-video interactions under checklist section 15; sections 10–11 continue to cover live ingestion and playback.

### Live resource management and publisher workflow

The implementation extends the existing channel API and is informed by PeerTube's `POST /api/v1/videos/live`, `GET /api/v1/videos/live/{id}`, live-session documentation, `video-comments.md` and `video-rates.md` in the local `PeerTube-docs-markdown` reference collection. Stream keys and publisher information are authorized separately from the public live watch route. The rebuild uses a local HTTP fMP4 ingest contract rather than upstream RTMP/OAuth on this milestone.

| Route | Function and authorization |
|---|---|
| `POST /api/channels/ID/lives` | Channel owner creates `{title}`; 201, offline resource. |
| `GET /api/channels/ID/lives`, `GET /api/lives/ID`, `GET /live/ID` | Public list, metadata and watch UI; no ingestion secrets. |
| `GET /api/lives/ID/credentials` | Owner receives independent cryptographically random stream key and start URL. |
| `POST /api/lives/ID/ingest/start` | Valid stream key reserves an exclusive session; 201, starting. Duplicate/terminal start returns 409. |
| `PUT /api/lives/ID/ingest/SESSION/init.mp4` or `/seg-N.m4s` | Stream key and session authorize bounded initialization/media fragments; Content-Length ≤16 MiB, strictly increasing sequence and packet timestamps. |
| `POST /api/lives/ID/ingest/SESSION/finish` | Valid session and `{success: bool}`; completed after active successful publication, otherwise failed. |
| `GET /api/lives/ID/manifest`, `GET /api/lives/ID/media/SESSION/NAME` | Public rolling playback list and published media fragment. Available only while active. |
| `GET /api/lives/ID/interactions`, `POST /api/lives/ID/comments` | Public interaction data and signed-in comment creation (`{text}`, 1–1000 characters) during active live. |
| `PUT/DELETE /api/lives/ID/upvote` | Per-account upvote set/remove, idempotent aggregate count. |

The lifecycle is `offline → starting → active → completed` or `failed`. Creation and publisher reservation alone do not imply media availability. `active` requires a playable fragment verified by FFprobe. A publisher without media progress for 20 seconds is marked failed on the next live API check; interrupted starting/active sessions are marked failed upon service restart. Terminal sessions do not expose stale playable media and cannot be restarted. Comments and voting are associated with live ID and authenticated user. The server records comment timestamps against the current published live edge and a unique user/live vote pair prevents duplicate counting. Interactions persist across logout/restart.

An owner creates a room in **Live resources**, opens the public live watch page and reads the masked stream key in the publisher section. On AWS, set the `PEERTUBE_STREAM_KEY` environment variable to that key and run:

```sh
python3 solution/publish_live.py --live-id ID --input ~/test-videos/spring.webm
```

The helper uses FFmpeg `-re` to pace the input at real-time speed. It encodes H.264/AAC fMP4 with 24 fps and a two-second GOP (`-g 48`) and writes two-second HLS-style fragments into a temporary publisher directory. It sends `init.mp4` and each completed fragment separately as authenticated HTTP requests, then removes the local sent fragment. `--seconds 20` can bound a verification run. The source movie is a test publisher input; no complete source file is uploaded to the live service before playback. The server receives only fragments already encoded and published in real time. `solution/live.py` verifies video packets in each fragment, derives start/duration from packet PTS and rejects invalid or non-monotonic media.

### Rolling live window and common media timeline

The server maintains a rolling manifest of the latest six **completed** media fragments (`WINDOW=6`); each fragment is about two seconds, so the published window normally spans approximately 12 seconds. For example, when the live edge reaches 20 seconds, the manifest includes segments covering about 8–20 seconds. The segment for 20–22 seconds cannot be fetched before the publisher creates and submits it. When that segment arrives, the oldest listed segment is dropped. To prevent in-flight downloads from failing at each rotation, the server retains an additional short grace window (current sequence plus up to 12 earlier sequence numbers, 13 complete fragments at most) and removes older fragments from disk and SQLite. Thus six is the advertised manifest window, not the exact physical retention count; an old fragment is rejected after it expires from the retention window.

The `GET /api/lives/ID/manifest` response has `status`, `segments`, `live_edge`, `codec`, and `init_url`. Each segment has an absolute sequence, media start time, its own duration and URL. `live_edge` is the end timestamp of the latest completed fragment. Active resource metadata has `ended_at=null`; neither that response nor the manifest contains a total source duration, planned end time or whole-source media URL. Requests for unpublished future segments, expired segments, or an entire live video return 404. This is the essential live-versus-VOD contract.

The browser `solution/ui/live.js` uses MediaSource with `source.duration=Infinity`. On joining, it downloads the codec initialization segment and the latest complete media fragment, sets `currentTime` to that fragment's first buffered timestamp plus 0.05 seconds, then plays. It polls the manifest approximately every 900 ms and downloads only newer sequential fragments. If the viewer falls over eight seconds behind or misses the advertised window, it constructs a fresh MediaSource at the newest complete fragment. The seeking range is restricted to recent buffered media and older buffered data is trimmed. The player displays **Playing** and **Live edge**, without a predicted total duration. An inactive room displays its actual offline/starting/completed/failed state.

All viewers use the publisher's absolute fragment timestamps, not per-user offsets or a saved position. The app's live room route `/live/ID` can be opened directly. Logout/login while watching resets the media source and rejoins the latest published fragment; leaving the room cancels polling and the live MediaSource. Returning from VOD/upload also starts from the latest fragment. A **Go to live** button explicitly rejoins if needed. Leaving a VOD watch view pauses the VOD player to prevent hidden audio playing underneath the live stream. Different clients may have small network, polling, decoding and buffering offsets; the design shares the stream timeline rather than guaranteeing frame-locked playback.

### Verification entry points and current boundaries

```sh
bash tests/test.sh
python3 tests/verify_upload_boundaries.py
python3 tests/verify_live.py --source ~/test-videos/spring.webm
python3 tests/verify_vod_interactions.py
```

The first two commands use isolated databases and generated fixtures for focused API regression, while `verify_live.py` uses the actual source for a 20-second real-time publication. The VOD interaction verifier uses a disposable database snapshot of the actual Spring scenario and existing accounts. The browser scenarios use the full original Spring source. See `tests/LIVE_VERIFICATION.md` for live endpoint details and results. Evidence from the current host is below `experiment/`; the earlier AWS Big Buck Bunny results and local Mac browser tests are historical evidence from different environments. The separate historical `~/verification-guide.html` describes the earlier VOD and permission checks.

Unimplemented or partial items include upstream RTMP/RTMPS and general-purpose publisher compatibility, replay recordings, permanent/reusable live rooms, live DVR, adaptive bitrate, formal high-load and audiovisual synchronization tests, stream viewer statistics, live replies/moderation/downvotes, VOD favorites, notifications, federation, and final Harbor packaging. The live tests verify actual current-fragment playback and timing across sample viewers; they do not establish arbitrary workload or browser coverage.

## Traceability

| Checklist behavior | Evidence in tests/verify.py |
|---|---|
| Register and duplicate handling | register, duplicate, concurrent duplicate |
| Login and independent accounts | bad credentials, current user, second account |
| Logout and token authentication | logout, revoked session, forged token, expired token |
| Ownership enforcement | owner write, cross-user write, owner spoof |
| Persistence | persistent account/resource/session/revocation |
| Secure password storage | salt uniqueness, password not plaintext plus source audit of PBKDF2-SHA256 (600,000 iterations) |

Tests launch isolated processes and temporary databases. Storage audit and expiry injection are oracle-specific and must be separated before a candidate-independent verifier release. Machine-readable results are printed as JSON; assertion failures exit nonzero. No Harbor grading claim is made.

## Initial design assessment (historical)

Novelty: authentication alone is routine; full media/live semantics are future scope. Closest inspected task is ../backoffice-server-rebuild, which also rebuilds an application. External benchmark comparison remains unverified.
Verifiability: HTTP behavior and real process restarts provide direct evidence; storage checks currently depend on the oracle schema.
Realism: persistent authentication and ownership are prerequisites for a multi-user video service.
Difficulty: this milestone alone does not meet the repository's five-day task target. The full streaming checklist remains the intended task.
Initial feasibility: SQLite and standard-library HTTP support offline execution; container isolation, full task packaging, Harbor review, and pilot runs remain unassessed.

## Development log

### 2026-12-12
Implemented a standalone authentication service and owner-protected channel metadata, with salted password hashes and hashed expiring/revocable tokens. Added positive, negative, concurrency and restart tests. Phase 1 reference deployment and release pinning remain NOT_STARTED. Full task.toml/environment packaging is deferred until the complete task contract is established; this directory is a development milestone. Validation results are recorded after execution under experiment/.

Validation executed on AWS: bash tests/test.sh passed all 26 assertions, including concurrent registration and real process restart. Evidence: experiment/auth-results.json. Section 5 behaviors pass within the documented simplified API scope. Harbor/container/offline-network isolation validation remains unverified.

### 2026-12-12 — Channel and media milestone
Implemented sections 6–7: public escaped channel pages, scoped video/live resource listings, owner-controlled uploads, asynchronous FFprobe/FFmpeg processing, metadata updates, thumbnails and deletion. Actual AWS test.sh execution passed 26 authentication assertions and 24 channel/media assertions. Evidence: experiment/full-results.log and experiment/media-results.json. Human-readable case explanations: verification-guide.html. Tests independently decode outputs and inspect pixel/audio content. Channel metadata currently means name; live resources do not implement ingestion. Deletion removes API access but defers disk garbage collection. This supersedes the earlier media-not-implemented note. Harbor packaging and real browser playback remain unverified.

### 2026-12-12 — Playback GET and upload identity fix

Reproduced verify_playback.py failing at public after restart: the test had made the video private and then requested it anonymously. Corrected the restart checks to require 404 for anonymous/non-owner requests and 200 with preserved private metadata and media for the owner. Public access is checked after an explicit privacy update.

Fixed binary uploads omitting videos.id from INSERT: the persisted ID now matches the response, worker and media directory. Added HTTP regression checks for immediate lookup, processing, playback and persistence across restart. Also fixed the existing live listing regression, which queried videos instead of lives. Added playback checks to tests/test.sh.

AWS validation passed: bash tests/test.sh (authentication, channel/media, playback) and python3 tests/verify_upload_boundaries.py. Evidence: experiment/playback-fix-regression.log and experiment/playback-results.json. Tests use isolated temporary databases and generated clips; no existing media database was changed. Browser interaction and full-length movie retranscoding were not tested in this fix.

### 2026-12-12 — Real-video verification paused

Uploaded the complete 2.96 GB Big Buck Bunny source, verified its stored hash and metadata GET identity, completed transcoding and downloaded the output. Paused at the user's request during the first full FFmpeg decode; restart playback checks remain pending. Processes were stopped and artifacts retained. See REAL_VIDEO_VERIFICATION.md for evidence and resume commands; scripts/verify_real_video.sh defaults to one complete video. Confirmed experiment/ is Git-ignored and contains no tracked files. No complete real-video PASS is claimed.

### 2026-12-12 — Complete real-video restart verification

Resumed the paused acceptance run and retested one complete original file, big_buck_bunny.webm (2,964,839,055 bytes), from upload through transcoding, two complete HTTP media downloads, independent FFmpeg full decodes, and process restart. The wrapper exited 0 after 640.86 seconds. All A1–A12 checks in REAL_VIDEO_VERIFICATION.md passed for this video; experiment/large-upload-results.json contains exactly one PASS. The video kept the 4000×2250 dimensions and 634.553-second source duration within 0.014 seconds. The restart preserved metadata and media bytes; watch HTML, JPEG thumbnail, and middle-of-file Range response passed. Evidence: experiment/real-video-restart-20261212T112426Z.log, experiment/full-videos/server.log, and experiment/large-upload-results.json. No test service, verification process, or FFmpeg process remained. experiment/ is ignored and has no tracked files; the index is empty. Browser interaction, pause, and audiovisual sync remain unverified. No product code was changed in this run.

### 2026-12-18 — English browser UI and local channel subscriptions

Integrated the local development UI and channel subscription work into the AWS project. Run `mkdir -p experiment` and `bash solution/solve.sh --port 8080 --db "$(pwd)/experiment/local-ui.sqlite3"`, then open `http://127.0.0.1:8080/app` on the machine hosting the service. For a remote workstation, forward the loopback port over SSH. The English interface provides registration, login/logout, channel creation and renaming, video browsing, binary upload with progress, asynchronous status, native HTML5 playback, title/privacy editing and deletion, and live metadata records. It uses the existing API and requires no additional frontend packages or Internet access.

Fixed video updates to persist both title and privacy, public channel pages to hide private video titles from other viewers, and streaming responses to handle client disconnects during browser seeking. The existing binary upload ID and live listing repairs are retained.

Subscription endpoints are `PUT /api/channels/ID/follow` (200, channel_id and following=true), `DELETE /api/channels/ID/follow` (204), and `GET /api/me/following` (200, data lists subscribed channels with ID, name, owner ID and username). They require authentication. The follower is derived from the token; duplicate follow/unfollow operations are idempotent. Unknown channels return 404 and following one's own channel returns 400. Membership is stored in SQLite and does not confer ownership or access to private resources. The UI offers a Follow/Unfollow button and a personal My following page. Notifications and federation remain deferred. These are development features and checks; the candidate brief is unchanged.

Historical local browser evidence from the development workstation: bob followed Alice's channel, opened and played her complete original Spring video (81,781,205 bytes), and saw no edit/delete controls. Unfollow removed the channel and refollow restored it. The real media/API acceptance had 13 passing checks, including bob's 403 edit/delete responses and 404 private media, Alice's edit permission, and restored public visibility. The local subscription test passed 22 cases. The previous Big Buck Bunny full-video acceptance belongs to the earlier AWS instance. The historical guide is restored as verification-guide.html; instance-specific experiment logs, media, database, and credentials were not transferred. New-host verification is recorded separately below.

New AWS instance verification (2026-12-18): the host initially lacked FFmpeg/FFprobe. Installed the Ubuntu ffmpeg package (8.0.1-3ubuntu2). Ran the full development regression and upload boundaries on Python 3.14.4. Results: 26 authentication, 24 channel/media, 27 playback, 22 subscription and 7 upload boundary assertions passed (106 total). The temporary English UI service returned HTTP 200 for /, /app, /app/app.css and /app/app.js with the expected MIME types and English labels. Local JavaScript syntax validation passed before transfer. Evidence: experiment/aws-integration-regression.log, experiment/aws-integration-upload-boundaries.log, experiment/following-results.json and experiment/aws-integration-ui-assets.json. Actual browser playback and the Alice/bob real-video scenario were previously tested locally; the new AWS machine has no original movie fixtures, so those runs were not repeated here. No data, credentials or large media assets were transferred. The experiment directory is Git-ignored and has no tracked files. No changes were staged.

### 2026-12-12 to 2026-12-18 — Browser development and Alice/bob permission scenario (historical local workstation)

The first local browser test used the complete AWS Spring original (81,781,205 bytes), copied to the workstation and checked against SHA-256 `d691a199035cc7d295210b286f8f6734893c7d4358d228081af6f0da98a56343`. A test account registered, created a channel/live metadata record and uploaded the full file. The browser played, sought to approximately 312 seconds, then paused. The same video remained readable after a real service restart. The `PUT` title/privacy bug was discovered and corrected; title persistence was added to the playback regression. A subsequent Alice/bob scenario created independent accounts; Alice uploaded the same original and bob could play public media while PATCH/PUT/DELETE returned 403. The privacy retest found and corrected the public channel HTML title leak, and 22 real-video permission checks passed. The subscription scenario then followed/unfollowed Alice, opened the video through My following, confirmed no owner controls for bob, and verified private media rejection and persistent membership. The local subscription regression passed 22 assertions, and 13 additional real-video permission checks passed. These workstation results preceded the English UI and source-code transfer to the current AWS host.

### 2026-12-19 — Current AWS test identities and original Spring VOD

Uploaded all five synthetic account fixtures and the HTTP-based setup command under the AWS task's `tests/` directory; account setup succeeded twice with stable IDs 1–5, no duplicate users and no remaining setup sessions. `experiment/test-account-setup-results.json` records the second run. Subsequently preserved the remote version of the credentials file after detecting its mismatch with the already-created database; verified the original Alice/bob passwords by login. User passwords and publisher keys are not included in this development log.

Copied the full Spring original to `/home/ubuntu/test-videos/spring.webm` and verified its SHA-256. Started the persistent demo service on loopback port 8080. Alice created channel 1 and uploaded the source using the binary API (202; immediate GET 200 and same ID); bob followed that channel. AWS FFprobe verified the output dimensions 2048×858, H.264/yuv420p, AAC and duration 464.127 seconds. In the actual AWS-hosted English UI accessed via SSH forwarding, bob opened the channel via My following, played the video (current time advanced from 1.454 to 2.457 seconds) and could not see edit controls. Alice signed in and saved a changed title and private state in the UI; bob received 404 for private metadata/media/watch/thumbnail and 403 for PATCH/PUT/DELETE. Alice restored the original title/public state via UI. All ten permission checks passed, and the final DB showed the correct title, ready/public status and bob's persistent follow relation. Evidence: `experiment/aws-alice-spring-setup.json`, `experiment/aws-alice-spring-permissions.json`, `experiment/aws-alice-spring-ui-results.json`.

### 2026-12-19 — Live resource management, real-time playback and interaction

Implemented `solution/live.py`, the authenticated real-time FFmpeg publisher (`solution/publish_live.py`), English live browser UI (`solution/ui/live.js`), the live watch route and a real-source verifier (`tests/verify_live.py`). Used local PeerTube live, comment and rating API references to derive behavior. Migrated the existing SQLite demo database in place, preserving its VOD users/channels/videos/subscriptions. Added secure owner-only publisher key retrieval, exclusive session reservation, offline/starting/active/completed/failed lifecycle, bounded media fragments and rolling live playback. Added attributed comments and idempotent upvotes during active streams. The full set of previously implemented API checks (106) still passed after this integration. The first real-source live verifier passed 35 checks covering credentials, lifecycle transitions, media availability, isolation, interaction and persistence.

In a browser on the actual AWS service, Alice created `Spring Live — Alice` (room 1) and watched its offline state before starting the real-time Spring publisher. bob logged in and viewed actual video frames, posted `Great live stream, Alice!` and upvoted. He left at media time 24.804064 seconds, signed out, then returned after re-login at 53.970137 seconds, with the then displayed live edge of 54 seconds. His comment and upvote remained on the page and SQLite contained both. The live owner credential panel was hidden from bob. Evidence: `experiment/aws-live-ui-results.json`, `experiment/aws-live-verification.log`, `experiment/aws-live-regression.log`, and `tests/LIVE_VERIFICATION.md`.

### 2026-12-19 — Multi-user live synchronization and streaming constraints

Created `Spring Live — Multi-viewer` (room 2) using the full original Spring as the real-time publisher input. Three independent browser tabs logged in as bob, Diana and Josh. Initial media times were 1.97, 1.89 and 2.29 seconds. Bob stayed in the room; Diana left to play Alice's VOD; Josh left to stream-upload the complete original 81.8 MB file to his own channel through the UI. Bob's live clock advanced during these actions. On the first simultaneous return, sampled media times were 100.36, 101.03 and 103.84 seconds, and the publisher remained active. Josh returned while the upload was processing, and the output subsequently reached ready. Ownership was channel 2/user 3 and the full saved file hash matched the source. Found that the hidden VOD player could continue in the background and fixed `showView` to pause it when leaving the watch page. Repeated Diana's VOD-to-live switch and verified paused=true for the previous VOD. Final simultaneous sampling recorded 152.845208, 153.160580 and 153.303431 seconds, all three playing with readyState=4. The maximum spread was about 0.46 seconds in that sample. Viewer playback uses a common media timeline with normal buffering differences.

Verified that active metadata had no known end time or total duration. The public manifest listed only six already-published fragments, and direct future, expired and whole-file live media requests all returned 404. In an active browser sample, Diana was playing at 253.847759 seconds with `duration=Infinity`, a MediaSource blob and only 252–254 seconds in the media buffer. An individual requested published fragment was 398,944 bytes. The publisher and viewer process media incrementally rather than preloading the whole original. Six stream-only regression assertions were added; the real-source suite on AWS passed all 41 checks. Evidence: `experiment/aws-multi-viewer-live-results.json`, `experiment/aws-live-stream-only-verification.log`, `experiment/live-results.json` and `tests/LIVE_VERIFICATION.md`. No frame-level synchronization or network load guarantee is implied by this observed sample.

### 2026-12-19 — Ordinary video comments and ratings

Added persistent VOD comment/reply and rating routes, server-side visibility and comment deletion permissions, unique account/video ratings, vote switching/removal, transaction-safe aggregates and cascading cleanup. Added the corresponding English watch-page controls and five-second refresh, preserving existing VOD playback and owner management. The actual checklist labels sections 10–11 as live media ingestion/playback; the ordinary-video interaction requirements are in section 15. The local PeerTube comment and rating API references guided the simplified endpoints.

On AWS, corrected `tests/test_accounts.json` using the previously created local fixture: all five actual account password hashes matched and the account IDs, passwords, channels, videos, and subscriptions in SQLite were preserved. Restarted the demo service on port 8080 to migrate the existing database. The disposable snapshot-based interaction verifier passed 61 assertions, including concurrent idempotency, aggregate counts, thread and video isolation, author/owner permission boundaries, private visibility, restart persistence and deletion cleanup. Authentication, subscriptions and the real Spring live regression passed 26, 22 and 41 assertions respectively. No generated videos were used for this milestone.

In independent browser sessions connected to the live AWS service through SSH forwarding, Alice, bob, Josh, Michael and Diana signed in and opened the existing `Spring — Alice` VOD. An anonymous session also read the video and interactions. Bob's video playback advanced from 0.945443 to 1.946777 seconds at readyState=4 and 2048-pixel video width. Bob posted a comment, changed and removed his rating, signed out and returned with the correct state; Diana posted a reply and voted; Josh voted and commented on his own independent VOD; Michael downvoted and deleted his comment; Alice voted and moderated Diana's reply. Viewers could interact without video edit/delete privileges. The browser passed 32 checks and Alice's VOD finished with three upvotes and one downvote; Josh's VOD had one upvote. A direct database foreign-key check returned no violations. Evidence: `experiment/vod-interactions-results.json`, `experiment/aws-vod-ui-results.json`, `experiment/alice-vod-interactions.png`, `experiment/bob-vod-interactions.png` and `experiment/diana-vod-interactions.png`.

After the moderation checks, Diana and Michael posted new demonstration comments; Alice’s VOD now retains Bob’s root comment, Diana’s reply, and Michael’s independent root comment. Both Alice and Bob played and sought the real video to approximately 60.46 seconds; screenshots confirm the rendered Spring frame and that only Alice has the video management panel. Final visual evidence: `experiment/aws-vod-ui-final-snapshots.json`, `experiment/alice-vod-interactions-final.png` and `experiment/bob-vod-interactions-final.png`. The AWS demo retains its original two videos, five accounts, follow relation and two completed live rooms.
