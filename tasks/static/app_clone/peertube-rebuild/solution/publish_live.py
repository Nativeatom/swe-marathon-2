"""Publish a real-time FFmpeg source into a local live room over authenticated HTTP."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request


def request(base: str, path: str, key: str, method: str, body: bytes, content_type: str) -> dict:
    """Send an authenticated publisher request, returning the JSON result."""
    req=urllib.request.Request(base+path,method=method,data=body,headers={'Authorization':'Bearer '+key,'Content-Type':content_type})
    with urllib.request.urlopen(req,timeout=30) as response:
        return json.load(response)


def publish(base: str, live_id: int, key: str, source: Path, seconds: float | None) -> None:
    """Encode source at its original tempo and upload each complete two-second fragment.

    The file may be a real movie. FFmpeg runs in real time, so viewers can join
    before the input finishes. Finish the reserved session on EOF or failure.
    """
    if not source.is_file(): raise FileNotFoundError(source)
    prefix=f'/api/lives/{live_id}/ingest'
    session=request(base,prefix+'/start',key,'POST',b'{}','application/json')['session_id']
    prefix += '/'+session
    success=False
    process=None
    try:
        with tempfile.TemporaryDirectory(prefix='live-publisher-') as temp:
            directory=Path(temp)
            command=['ffmpeg','-nostdin','-v','warning','-re','-i',str(source),'-map','0:v:0','-map','0:a:0?','-vf','scale=min(1280\\,iw):-2','-r','24','-c:v','libx264','-threads','4','-preset','veryfast','-tune','zerolatency','-pix_fmt','yuv420p','-profile:v','main','-g','48','-keyint_min','48','-sc_threshold','0','-b:v','1200k','-maxrate','1500k','-bufsize','2400k','-c:a','aac','-b:a','96k']
            if seconds is not None: command.extend(['-t',str(seconds)])
            command.extend(['-f','hls','-hls_time','2','-hls_list_size','0','-hls_segment_type','fmp4','-hls_flags','independent_segments+temp_file','-hls_fmp4_init_filename','init.mp4','-hls_segment_filename',str(directory/'seg-%d.m4s'),str(directory/'playlist.m3u8')])
            process=subprocess.Popen(command)
            next_sequence=0
            initialized=False
            while True:
                fragment=directory/f'seg-{next_sequence}.m4s'
                if fragment.is_file():
                    if not initialized:
                        request(base,prefix+'/init.mp4',key,'PUT',(directory/'init.mp4').read_bytes(),'video/mp4')
                        initialized=True
                    result=request(base,prefix+'/'+fragment.name,key,'PUT',fragment.read_bytes(),'video/mp4')
                    print('Published',result['sequence'],flush=True)
                    fragment.unlink()
                    next_sequence+=1
                    continue
                if process.poll() is not None:
                    # FFmpeg has exited and no next complete fragment will appear.
                    if process.returncode!=0: raise RuntimeError(f'FFmpeg exit code {process.returncode}')
                    success=next_sequence>0
                    break
                time.sleep(0.10)
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired: process.kill(); process.wait()
        try:
            result=request(base,prefix+'/finish',key,'POST',json.dumps({'success':success}).encode(),'application/json')
            print('Live stream',result['status'],flush=True)
        except Exception as exc:
            print('Unable to finalize publisher:',exc,flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url',default='http://127.0.0.1:8080')
    parser.add_argument('--live-id',type=int,required=True)
    parser.add_argument('--input',type=Path,required=True)
    parser.add_argument('--seconds',type=float,help='Optional finite live test duration')
    args=parser.parse_args()
    key=os.environ.get('PEERTUBE_STREAM_KEY')
    if not key: parser.error('Set PEERTUBE_STREAM_KEY to the owner stream key')
    publish(args.url.rstrip('/'),args.live_id,key,args.input,args.seconds)
