"""Standard RTMP ingress through nginx-rtmp and bounded FFmpeg fragments."""
from dataclasses import dataclass, field
import hmac
import json
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qs

import live
import replay


@dataclass
class Publisher:
    live_id: int
    key: str
    session: str
    disconnected: threading.Event = field(default_factory=threading.Event)
    stopped: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None


class Gateway:
    """Own one loopback RTMP listener and an independent worker per publisher."""

    def __init__(self, server, port: int, nginx: str, module: Path, max_width: int = 1280, video_kbps: int = 900):
        self.server = server
        self.port = port
        self.max_width = max_width
        self.video_kbps = video_kbps
        self.secret = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.publishers = {}
        self.closing = False
        self.temporary = tempfile.TemporaryDirectory(prefix='peertube-rtmp-')
        self.process = None
        root = Path(self.temporary.name)
        self.recordings = root / 'recordings'
        self.recordings.mkdir(mode=0o700)
        callback = f'http://127.0.0.1:{server.server_address[1]}/internal/rtmp/{self.secret}'
        config = root / 'nginx.conf'
        config.write_text(f"""
load_module {json.dumps(str(module.resolve()))};
daemon off;
master_process off;
worker_processes 1;
pid {root}/nginx.pid;
lock_file {root}/nginx.lock;
error_log {root}/nginx.log warn;
events {{ worker_connections 256; }}
http {{
    access_log off;
    client_body_temp_path {root}/client-body;
    proxy_temp_path {root}/proxy;
    fastcgi_temp_path {root}/fastcgi;
    uwsgi_temp_path {root}/uwsgi;
    scgi_temp_path {root}/scgi;
}}
rtmp {{
    access_log off;
    server {{
        listen 127.0.0.1:{port};
        chunk_size 4096;
        application live {{
            live on;
            record all;
            record_path {self.recordings};
            record_suffix .flv;
            idle_streams off;
            wait_key on;
            drop_idle_publisher 20s;
            allow publish 127.0.0.1;
            deny publish all;
            allow play 127.0.0.1;
            deny play all;
            on_publish {callback}/publish;
            on_publish_done {callback}/done;
            notify_method post;
        }}
    }}
}}
""")
        try:
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(('127.0.0.1', port))
            with (root / 'startup.log').open('wb') as log:
                self.process = subprocess.Popen([nginx, '-p', str(root), '-c', str(config)],
                                                stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            for _ in range(50):
                if self.process.poll() is not None:
                    detail = '\n'.join(path.read_text(errors='replace') for path in
                                       (root / 'startup.log', root / 'nginx.log') if path.exists())
                    raise RuntimeError(f"RTMP gateway failed to start: {detail.replace(self.secret, '[private]').strip()}")
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=.1):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('RTMP listener did not become ready')
        except Exception:
            self.close()
            raise

    def callback(self, path: str, body: bytes) -> tuple[int, dict]:
        """Authenticate nginx notifications by a process-private callback secret."""
        match = re.fullmatch(r'/internal/rtmp/([A-Za-z0-9_-]+)/(publish|done)', path)
        if not match or not hmac.compare_digest(match[1], self.secret):
            raise live.LiveError(404, 'Not found')
        form = parse_qs(body.decode('utf-8'), max_num_fields=32)
        client = form.get('clientid', [])
        if len(client) != 1 or not re.fullmatch(r'[0-9]{1,20}', client[0]):
            raise live.LiveError(400, 'Invalid RTMP notification')
        client_id = client[0]
        if match[2] == 'done':
            with self.lock:
                job = self.publishers.get(client_id)
                if job:
                    job.disconnected.set()
            return 200, {}
        name = form.get('name', [])
        stream = re.fullmatch(r'([1-9][0-9]{0,17})-([A-Za-z0-9_-]{43})', name[0]) if len(name) == 1 else None
        if form.get('app') != ['live'] or not stream:
            raise live.LiveError(403, 'Invalid stream name or key')
        live_id, key = int(stream[1]), stream[2]
        with self.lock:
            if self.closing or len(self.publishers) >= 4:
                raise live.LiveError(503, 'RTMP publisher capacity reached')
            if client_id in self.publishers:
                raise live.LiveError(409, 'Publisher already reserved')
            with sqlite3.connect(self.server.db_path, timeout=20) as db:
                db.row_factory = sqlite3.Row
                row = live.resource(db, live_id)
                _, reservation = live.start(db, row, key, 'rtmp')
            job = Publisher(live_id, key, reservation['session_id'])
            job.thread = threading.Thread(target=self.bridge, args=(client_id, job), daemon=True)
            self.publishers[client_id] = job
            job.thread.start()
        print(f'RTMP room {live_id}: publisher accepted', flush=True)
        return 200, {}

    def bridge(self, client_id: str, job: Publisher) -> None:
        """Transcode an authenticated live input; release only complete fragments."""
        process = None
        sequence = 0
        successful = False
        reason = 'RTMP publisher disconnected before playable media'
        temporary = tempfile.TemporaryDirectory(prefix='rtmp-publisher-')
        try:
            directory = Path(temporary.name)
            url = f'rtmp://127.0.0.1:{self.port}/live/{job.live_id}-{job.key}'
            command = [
                'ffmpeg', '-nostdin', '-v', 'warning',
                # FFmpeg 6.1 can probe an empty stream before nginx forwards
                # the first video packet. RTMP publishes FLV, so specify it.
                '-rtmp_live', 'live', '-rtmp_buffer', '1000',
                '-analyzeduration', '4000000', '-probesize', '4000000', '-f', 'flv',
                '-i', url, '-map', '0:v:0', '-map', '0:a:0?',
                '-vf', f'scale=trunc(min({self.max_width}\\,iw)/2)*2:-2', '-r', '24',
                '-c:v', 'libx264', '-threads', '2', '-preset', 'veryfast',
                '-tune', 'zerolatency', '-pix_fmt', 'yuv420p', '-profile:v', 'main',
                '-g', '48', '-keyint_min', '48', '-sc_threshold', '0',
                '-b:v', f'{self.video_kbps}k', '-maxrate', f'{self.video_kbps*5//4}k',
                '-bufsize', f'{self.video_kbps*2}k',
                '-c:a', 'aac', '-b:a', '64k' if self.video_kbps < 700 else '96k',
                '-f', 'hls', '-hls_time', '2', '-hls_list_size', '6',
                '-hls_segment_type', 'fmp4', '-hls_flags', 'independent_segments+temp_file',
                '-hls_fmp4_init_filename', 'init.mp4',
                '-hls_segment_filename', str(directory / 'seg-%d.m4s'),
                str(directory / 'playlist.m3u8'),
            ]
            with (directory / 'ffmpeg.log').open('wb') as log:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            last_progress = time.monotonic()
            disconnect_deadline = None
            stop_sent = False
            while not job.stopped.is_set():
                fragment = directory / f'seg-{sequence}.m4s'
                if fragment.is_file():
                    # Limit the staging queue even if a publisher sends ahead of real time.
                    if len(list(directory.glob('seg-*.m4s'))) > 8:
                        raise RuntimeError('RTMP input exceeded fragment processing capacity')
                    with sqlite3.connect(self.server.db_path, timeout=20) as db:
                        db.row_factory = sqlite3.Row
                        if sequence == 0:
                            init = directory / 'init.mp4'
                            if init.stat().st_size > live.MAX_SEGMENT:
                                raise RuntimeError('Oversized initialization segment')
                            live.ingest(db, self.server.media_root / 'live', job.live_id,
                                        job.session, 'init.mp4', job.key, init.read_bytes(), 'rtmp')
                        if fragment.stat().st_size > live.MAX_SEGMENT:
                            raise RuntimeError('Oversized RTMP fragment')
                        try:
                            live.ingest(db, self.server.media_root / 'live', job.live_id,
                                        job.session, fragment.name, job.key, fragment.read_bytes(), 'rtmp')
                        except live.NoVideoSegment:
                            # FFmpeg may flush an audio-only tail on disconnect. It
                            # belongs in the original FLV, never in the video window.
                            if not sequence or not job.disconnected.wait(.5) or (directory / f'seg-{sequence+1}.m4s').exists():
                                raise
                            fragment.unlink()
                            successful = True
                            break
                    fragment.unlink()
                    sequence += 1
                    last_progress = time.monotonic()
                    continue
                if process.poll() is not None:
                    successful = sequence > 0 and (job.disconnected.wait(.5) or process.returncode == 0)
                    if not successful:
                        reason = 'RTMP decoder stopped before successful publication'
                    break
                now = time.monotonic()
                if job.disconnected.is_set():
                    if disconnect_deadline is None:
                        disconnect_deadline = now + 2
                    elif now >= disconnect_deadline and not stop_sent:
                        process.send_signal(signal.SIGINT)
                        stop_sent = True
                        disconnect_deadline = now + 4
                    elif now >= disconnect_deadline and stop_sent:
                        # nginx has confirmed the publisher is gone. A loopback
                        # RTMP reader can still be waiting for another packet.
                        # Keep the published fragments and drop any partial tail.
                        successful = sequence > 0
                        break
                if now - last_progress >= live.TIMEOUT:
                    reason = 'RTMP publisher stopped sending playable media'
                    break
                time.sleep(.10)
            if job.stopped.is_set():
                successful = False
                reason = 'RTMP service stopped'
        except live.LiveError as exc:
            reason = exc.message
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            # Never log the RTMP URL or publisher key.
            reason = str(exc) if isinstance(exc, RuntimeError) else 'RTMP processing failed'
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            temporary.cleanup()
            # nginx records the incoming packets even before FFmpeg joins the live
            # stream. Keep the closed file under the opaque session ID for restart.
            incoming = self.recordings / f'{job.live_id}-{job.key}.flv'
            if successful:
                archive = self.server.media_root / 'live' / str(job.live_id) / job.session / 'recording'
                try:
                    archive.mkdir(exist_ok=True)
                    shutil.move(incoming, archive / 'source.flv')
                except OSError:
                    successful = False
                    reason = 'RTMP recording unavailable'
            else:
                incoming.unlink(missing_ok=True)
            try:
                with sqlite3.connect(self.server.db_path, timeout=20) as db:
                    db.row_factory = sqlite3.Row
                    row = live.resource(db, job.live_id)
                    if row['session_id'] == job.session and row['status'] in ('starting', 'active'):
                        status = live.finish_session(db, row, job.key, job.session, successful,
                                                     'rtmp', reason)
                    else:
                        status = row['status']
                if status == 'completed':
                    replay.schedule(self.server, job.session)
                print(f'RTMP room {job.live_id}: {status}; {sequence} fragments'
                      + (f'; {reason}' if status == 'failed' else ''), flush=True)
            finally:
                with self.lock:
                    self.publishers.pop(client_id, None)

    def close(self) -> None:
        """Stop gateway and workers without leaving a publisher or listener behind."""
        with self.lock:
            self.closing = True
            jobs = list(self.publishers.values())
            for job in jobs:
                job.stopped.set()
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        for job in jobs:
            if job.thread:
                job.thread.join(timeout=8)
        self.temporary.cleanup()
