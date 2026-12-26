# LiveStream Video Platform Rebuild

Build an independent video platform for a local community. Creators can publish videos and broadcast live. Viewers can follow a creator’s channel, find their videos and join their broadcasts. A creator can reuse a live room and watch each recording privately.

## What to deliver

Put the application in `solution/`. Keep the code modular so that account permissions, media processing, live playback and recording can be maintained independently. Provide an English browser interface at `/app`, startup instructions and automated tests. The platform must work offline on a CPU. Keep HTTP and RTMP on loopback.

Start the service with `python3 solution/server.py --port PORT --db PATH`. Support `--rtmp-port PORT` for RTMP and custom nginx and RTMP module paths. Include a readiness check. Keep the database at the chosen path and media alongside it. Restarting with the same database must preserve accounts, permissions, subscriptions, videos, interactions, room settings, session history and recordings.

## Accounts and channels

Let people register, sign in, see which account they are using and sign out. Usernames are unique and case-sensitive. Accept 3–32 ASCII letters, digits or underscores and passwords of 8–128 characters. Keep simultaneous sign-ins independent. Signing out ends only that session.

Protect passwords with individually salted adaptive hashes and keep session credentials secret. Check permissions on the server, including when a user opens a direct link. Reject invalid input, duplicate registrations and attempts to act as another user. Explain failures in the interface.

A signed-in user can create and rename their own channels. Channel names contain 1–100 nonblank characters. Each channel has a public page showing its name and the videos visible to the visitor. Only the owner can publish to it or manage its content.

## Follow channels or find the content

Following applies to a specific channel. If a creator has several channels, viewers can choose which ones to follow. Let signed-in viewers follow or unfollow from a channel, the creator’s profile or a live room. Reject self-following and count repeated follows only once.

- **Following** lists the viewer’s subscriptions. Show the channel name and creator’s username. Let the viewer browse videos, join an eligible live broadcast or unfollow. Update the list as broadcasts start and end.
- **Followers** shows each of the creator’s channels, its follower count and the usernames of its followers. Only the channel owner can see that list.
- Clicking a username in either list opens that person’s public profile. Show their username and channels, with a stable link to their profile. From each channel, let visitors browse its videos and join any live stream they have permission to watch.

## Upload and watch videos

In **Publish**, the owner chooses a channel, enters a title and selects a file. Video and live titles contain 1–200 nonblank characters. Show upload progress, background processing and the final result. Support streamed uploads up to 16 GiB and small uploads in requests up to 32 MiB. Keep concurrent uploads separate. Preserve the original file and give the video a stable ID.

Produce a browser-playable MP4 with H.264 video, AAC audio when present and a JPEG thumbnail. Preserve the source picture and sound. Reject incomplete uploads without leaving partial records. Report invalid media or interrupted processing as failed and keep it unplayable.

In **Browse**, let viewers open a channel by ID and filter its videos by title or video ID. They can also choose **View videos** on a profile or in **Following**, enter a video ID directly or open a shared watch link. Show the video’s title, duration and dimensions. Let multiple viewers play, pause and drag the progress bar independently. Support byte-range playback.

Uploads are public by default and guests can watch them. The owner can rename a video, make it private, restore public access or delete it. If the owner opens a video by ID while another channel is selected, keep the editing controls available after saving. The owner can switch from public to private and back on the same page without refreshing or changing channels.

Only the owner can find and play a private video, see its title and thumbnail or read its discussion. Hide it from other viewers’ lists and deny access through shared links. Followers cannot edit or delete the video. Deletion removes access to the video and its interactions.

Anyone who can watch a video can read its comments and ratings. Signed-in viewers can comment, reply to a top-level comment, and like or dislike the video. Allow one level of replies. Viewers can change or remove their rating. Count one rating per viewer. Let authors delete their own comments and channel owners moderate comments on their videos. Deleting a top-level comment removes its replies. Update the discussion and totals while playback continues.

## Livestream

In **Go live**, let a creator select or create a channel, enter a title and choose **Everyone** or **Followers only**. Default to **Everyone**. Offer **Reuse this room for future streams**.

Let creators choose **Local video** or **Camera and microphone**, grant device access when needed, and use **Start live stream** and **End stream** in the browser. Let them choose **External publisher** to stream over RTMP from OBS or FFmpeg. Also support authenticated HTTP publishing of media fragments. Give the creator a shareable watch link and private publishing credentials. Allow simultaneous broadcasts in different rooms and only one publisher per room.

Show when a room is offline, starting, live, completed or failed. A room goes live only when playable video arrives. Stop live playback when the publisher disconnects. Mark invalid broadcasts, sessions interrupted by restart and publishers stalled for 20 seconds as failed.

## Watch and interact live

Show eligible rooms in **Live resources**, with active rooms first. Include the title, channel, broadcaster, status and a preview from the broadcast when available. Viewers can choose **Watch live** in the creator’s profile or **Following**, select a room in the directory or open its original link.

Guests can watch public streams. Only the broadcaster and current channel followers can access a followers-only room, including its media, previews, interactions and history. If someone unfollows during a restricted broadcast, stop their player immediately and clear its buffer. Keep **Follow channel** available so they can rejoin without disturbing the broadcaster.

Play incoming video and audio as they arrive. Show the playback position and the latest available live time without predicting when the stream will end. Limit live playback to the latest six complete fragments of the current broadcast, about 12 seconds with two-second fragments. Once a fragment leaves the window, deny new requests for it even through a saved link. Keep future fragments and media from earlier sessions inaccessible.

Viewers who join late or return after signing out, watching another video or uploading a file should join near the current live edge. For two concurrent 24 fps streams with two-second fragments and sufficient bandwidth, target a delay of at most 10 seconds from a change in the source to its appearance in the browser.

Show the number of playing tabs in each room, including guests and broadcasters watching their own streams. Count each tab once, even when one account has several tabs open. Stop counting tabs when viewers pause or leave. Expire inactive viewers after 12 seconds. Viewers for offline videos are 0.

Signed-in viewers can post comments and add or remove an upvote while live. Show the author and stream time for each comment. Keep comments and votes separate for each broadcast. Use 1–1000 characters after trimming for both live and video comments.

## Recordings and reusable rooms

Automatically save one seekable recording per successful broadcast. Preserve the full session, including picture and sound from before the current live window. Match the transmitted duration within 0.5 seconds. Repeated completion requests must leave a single recording. Keep incomplete or failed recordings unplayable.

Only the broadcaster can see and use **Watch replay**, even after a public broadcast. A follower or guest with a copied link must still be denied access.

Rooms are single-use by default. A reusable room returns to offline with no current media. The owner can choose **Start again** with the same title, channel, audience, credentials and URL. Each broadcast has a separate identity, timeline and recording. Viewers who keep the original page open can watch the next session there.

Show authorized viewers the dates and status of each session in **Session history**. Give the owner a separate playback control for each available recording. Earlier recordings remain available after later sessions and restarts.

## End-to-end checks

Use real footage with audio and independent browser sessions for the creators and viewers.

1. **Upload, follow and change visibility.** Create two channels and upload a video to the first. Have a viewer follow only that channel, open the creator’s profile from **Following**, play the video, comment and vote. Have the creator open the viewer’s profile from **My followers**. With the second channel selected, open the original video by ID and make it private. Check that the creator can still play it and that the viewer loses access to the listing, watch link, media, thumbnail and discussion. Restore public access in the same editor. Verify that the viewer can play the video again and cannot edit or delete it.
2. **Watch two RTMP broadcasts.** Have two creators stream concurrently. Check the room titles, broadcasters and previews in **Live resources**. Have two viewers exchange rooms, comment and upvote, then return to their original rooms. Check that both resume near the live edge and that footage, comments, votes and viewer counts stay separate. Open a second tab for one viewer and pause it to check the count. In both rooms, verify that the latest six fragments are available and that a saved link to a fragment just outside the window fails. End both streams and have each creator play the full recording through to the end.
3. **Revoke and restore live access.** Start a **Followers only** stream from a local file in the browser. Have a follower join from **Following** and unfollow during playback. Check that playback stops immediately, the buffer clears and saved media links stop working while the broadcaster keeps watching. Follow again and verify that the viewer rejoins near the current live edge.
4. **Reuse a room after restart.** End the first broadcast in a reusable room and restart the service with the same database. Keep the viewer’s original page open. Have the creator choose **Start again** with different footage. Check that the viewer sees the new broadcast at the same URL, old media links fail and the new session starts with its own timeline, comments and votes. End the second broadcast. Have the creator open and seek through each recording from **Session history**. Verify that followers and guests cannot play either recording, even with a copied link.