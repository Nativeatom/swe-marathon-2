# PeerTube rebuild — authentication development milestone

Run: `bash solution/solve.sh --port 8080 --db /tmp/peertube.sqlite3`
Verify: `bash tests/test.sh`
Python 3.10+ standard library only; no network dependencies. Server binds loopback.

This is the checklist section 5 foundation, not a complete platform or a release-ready Harbor bundle. `instruction.md` specifies the simplified JSON API; PeerTube OAuth compatibility, browser login UI, administrator roles, full channel lifecycle, and media functionality remain future work. Authorization here is authenticated-user and owner access, as required by section 5. The behavior draws on the downloaded `api/api/register.md`, `api/api/session.md`, `api/api/my-user.md`, and user setup guide; no stable PeerTube release has yet been pinned or deployed for comparison.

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

## Design status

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
