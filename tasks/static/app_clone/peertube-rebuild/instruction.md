# PeerTube rebuild: authentication milestone
Build an independent, modular CPU-only offline HTTP service. This first milestone covers checklist section 5; media features are future work. This is a simplified API contract inspired by PeerTube, not wire-compatible PeerTube.

Start with `python3 solution/server.py --port PORT --db PATH`. Bind to loopback. Persist users, sessions and channel ownership in PATH across restarts. Use salted adaptive password hashes and unpredictable expiring bearer tokens; never return password hashes. Registration must not grant administrative privileges.

All request bodies are JSON objects. Errors return JSON with an `error` string. Return 400 for malformed input, 401 for missing/invalid/expired authentication, 403 for another user's resource, 404 for unknown routes/resources, and 409 for duplicate usernames. Usernames are case-sensitive ASCII letters, digits or underscores, 3–32 characters; passwords are 8–128 characters. Tokens expire after 24 hours.

| Method/path | Body and behavior |
|---|---|
| GET /health | 200 readiness |
| POST /api/register | username,password; 201 with id,username; duplicate 409 |
| POST /api/login | username,password; 200 access_token,token_type=Bearer,expires_in=86400; bad credentials 401 |
| GET /api/me | Bearer required; 200 id,username |
| POST /api/logout | Bearer required; revoke only the presented token; 204 |
| POST /api/channels | Bearer required; name (1–100 nonblank characters); 201 id,name,owner_id; derive owner from token |
| GET /api/channels/ID | Public; 200 id,name,owner_id |
| PATCH /api/channels/ID | Bearer owner required; name; 200 updated channel; ownership cannot change |

Reject unknown fields (including role and owner_id) with 400. Concurrent duplicate registration must create only one account. Independent accounts and sessions must remain isolated. Include automated tests and startup instructions. Use channels here only to demonstrate resource ownership.

## Channels and uploads (checklist sections 6–7)
Previous authentication rules still apply. GET /channels/ID provides a public HTML channel page with escaped names and video titles. Channel names are mutable metadata. GET /api/channels/ID/videos and /lives return {data:[...]} scoped to that channel. POST /api/channels/ID/lives takes {title} and creates an owner-controlled live resource (201); ingestion and stream lifecycle belong to later milestones.

POST /api/channels/ID/videos accepts owner-authenticated JSON {title,data_base64}. Title is 1–200 nonblank characters. Base64 contains the original uploaded file; the JSON request is limited to 32 MiB. Empty/invalid base64 returns 400. Return 202 with id,channel_id,title,status=queued. Process asynchronously through queued → processing → ready or failed. GET /api/videos/ID returns id,channel_id,title,status,metadata,error,media_url,thumbnail_url. Metadata includes duration (seconds), width,height,video_codec,audio_codec,has_audio. URLs are null unless ready. Invalid media must fail without becoming playable.

Retain original bytes, generate an H.264/yuv420p MP4 with AAC when input has audio, and a JPEG thumbnail. GET /api/videos/ID/media and /thumbnail serve actual bytes only for ready resources. Preserve content and audio across processing and keep concurrent uploads isolated. PATCH /api/videos/ID with {title} and DELETE /api/videos/ID require the channel owner. Delete returns 204; all application URLs for the resource then return 404. Files may remain on disk for deferred cleanup. Unknown resources return 404. Persist channels, videos and processed files across restart; interrupted processing becomes failed. Store media beside DB in DB-basename.media/. CPU FFmpeg/FFprobe must be preinstalled; processing itself needs no Internet.

## Large binary uploads
POST /api/channels/ID/upload?title=URL_ENCODED_TITLE accepts application/octet-stream with a single Content-Length and bearer authentication. Stream complete original files up to 16 GiB to disk; reject larger bodies with 413, absent length with 411, unsupported content type with 415, invalid/empty bodies with 400. Ownership checks occur before reading the body. Chunked transfer encoding is not supported. Return 202 with the same job fields as JSON upload after the complete file is stored. Interrupted uploads leave no registered video or staging data. Read inactivity timeout is 60 seconds. Processing timeout is four hours per video. Output media downloads also stream from disk. Existing 32 MiB JSON upload remains available.

## VOD playback (checklist section 8)
GET /videos/ID returns a browser HTML5 watch page with native play/pause controls, a seekable player, title, duration and dimensions. Videos default to public. PUT /api/videos/ID with {title,privacy} changes metadata and privacy; privacy is public or private and only the channel owner may change it. Public watch pages, metadata, thumbnails and media are available anonymously. Private resources return 404 to anonymous and non-owner users across every page/API/media URL; the channel owner may use a bearer token. The player uses byte-range requests for seeking; media responses support a single `Range: bytes=start-end` request with 206, Content-Range and Accept-Ranges. Public playback is independent of authentication. Persist processed files and metadata across restart. Multiple viewers read the same immutable file concurrently.
