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
