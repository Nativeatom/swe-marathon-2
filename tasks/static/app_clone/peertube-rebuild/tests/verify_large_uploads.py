"""Full original movie upload/transcode verification; no clipping or resizing."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.parse
import urllib.request
import verify as auth
from verify_real_videos import probe


def digest(path: Path) -> str:
    """Hash a file with bounded memory for upload integrity evidence."""
    value=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''): value.update(block)
    return value.hexdigest()


def run(limit: int | None = None) -> None:
    """Upload every real WebM fixture and verify playback across process restarts.

    Uses /home/ubuntu/test-videos and an isolated persistent database under
    experiment/full-videos. Checks HTTP identity, media integrity, byte ranges,
    codec metadata and full FFmpeg decoding before and after each restart.

    Args:
        limit: Positive maximum number of complete videos; None tests all.

    Returns:
        None. Writes per-video evidence to experiment/large-upload-results.json.

    Raises:
        AssertionError: An upload, GET, playback or persistence check fails.
        SubprocessError: Independent media probing or decoding fails.
    """
    root=Path(__file__).resolve().parents[1]
    work=root/'experiment/full-videos'
    work.mkdir(parents=True,exist_ok=True)
    auth.app=root/'solution/server.py'
    auth.database=work/('state-'+str(int(time.time()))+'.sqlite3')
    with auth.socket.socket() as sock:
        sock.bind(('127.0.0.1',0));auth.port=sock.getsockname()[1]
    auth.base=f'http://127.0.0.1:{auth.port}'
    sources=sorted(Path('/home/ubuntu/test-videos').glob('*.webm'))
    assert sources, 'No real video fixtures found'
    if limit is not None:
        if limit < 1: raise ValueError('Video limit must be positive')
        sources=sources[:limit]
    results=[]
    (root/'experiment/large-upload-results.json').write_text('[]')
    with (work/'server.log').open('w') as auth.log:
        process=auth.start()
        try:
            creds={'username':'fullmovie','password':'full-movie-password'}
            assert auth.request('POST','/api/register',creds)[0]==201
            token=auth.request('POST','/api/login',creds)[1]['access_token']
            cid=auth.request('POST','/api/channels',{'name':'Full movies'},token)[1]['id']
            # Declared oversized upload must be rejected before any body is sent.
            conn=http.client.HTTPConnection('127.0.0.1',auth.port,timeout=10)
            conn.request('POST',f'/api/channels/{cid}/upload?title=oversized',headers={'Content-Length':str(16*1024**3+1),'Content-Type':'application/octet-stream','Authorization':'Bearer '+token})
            assert conn.getresponse().status==413;conn.close()
            for source in sources:
                begin=time.monotonic()
                source_hash=digest(source); original=probe(source)
                conn=http.client.HTTPConnection('127.0.0.1',auth.port,timeout=120)
                with source.open('rb') as stream:
                    conn.request('POST',f'/api/channels/{cid}/upload?title='+urllib.parse.quote(source.stem),body=stream,headers={'Content-Length':str(source.stat().st_size),'Content-Type':'application/octet-stream','Authorization':'Bearer '+token})
                    response=conn.getresponse(); accepted=json.loads(response.read());assert response.status==202,accepted
                conn.close()
                upload_seconds=time.monotonic()-begin
                print(source.name,'uploaded',source.stat().st_size,'bytes',flush=True)
                directory=auth.database.with_suffix('.media')/accepted['id']
                assert digest(directory/'source')==source_hash
                initial_status,initial_row=auth.request('GET','/api/videos/'+accepted['id'])
                assert initial_status==200 and initial_row['id']==accepted['id'], (initial_status,initial_row)
                deadline=time.monotonic()+14460
                while time.monotonic()<deadline:
                    get_status,row=auth.request('GET','/api/videos/'+accepted['id'])
                    assert get_status==200, (get_status,row)
                    if row['status'] in ('ready','failed'): break
                    time.sleep(5)
                assert row['status']=='ready',row
                target=work/'download.mp4'
                with urllib.request.urlopen(auth.base+row['media_url'],timeout=120) as response, target.open('wb') as out:
                    while block:=response.read(1024*1024): out.write(block)
                info=probe(target)
                iv=next(s for s in original['streams'] if s['codec_type']=='video')
                ov=next(s for s in info['streams'] if s['codec_type']=='video')
                oa=next(s for s in info['streams'] if s['codec_type']=='audio')
                assert ov['codec_name']=='h264' and ov['pix_fmt']=='yuv420p' and oa['codec_name']=='aac'
                assert (iv['width'],iv['height'])==(ov['width'],ov['height'])
                assert abs(float(original['format']['duration'])-float(info['format']['duration']))<1
                subprocess.run(['ffmpeg','-v','error','-xerror','-threads','4','-i',str(target),'-f','null','-'],check=True,timeout=14400)
                before_hash=digest(target)
                with urllib.request.urlopen(auth.base+'/videos/'+accepted['id'],timeout=10) as response:
                    assert response.status==200 and b'<video' in response.read()
                process.terminate();process.wait(timeout=10)
                process=auth.start()
                restarted_status,restarted=auth.request('GET','/api/videos/'+accepted['id'])
                assert restarted_status==200 and restarted==row, (restarted_status,restarted)
                with urllib.request.urlopen(auth.base+'/videos/'+accepted['id'],timeout=10) as response:
                    assert response.status==200 and b'<video' in response.read()
                with urllib.request.urlopen(auth.base+restarted['thumbnail_url'],timeout=10) as response:
                    assert response.status==200 and response.read().startswith(b'\xff\xd8')
                size=target.stat().st_size
                offset=size//2
                request=urllib.request.Request(auth.base+restarted['media_url'],headers={'Range':f'bytes={offset}-{offset+1023}'})
                with target.open('rb') as expected:
                    expected.seek(offset)
                    expected_range=expected.read(1024)
                with urllib.request.urlopen(request,timeout=30) as response:
                    assert response.status==206
                    assert response.headers['Content-Range']==f'bytes {offset}-{offset+1023}/{size}'
                    assert response.read()==expected_range
                with urllib.request.urlopen(auth.base+restarted['media_url'],timeout=120) as response, target.open('wb') as out:
                    assert response.status==200
                    while block:=response.read(1024*1024):out.write(block)
                assert digest(target)==before_hash
                subprocess.run(['ffmpeg','-v','error','-xerror','-threads','4','-i',str(target),'-f','null','-'],check=True,timeout=14400)
                result={'file':source.name,'video_id':accepted['id'],'initial_get':initial_status,'restart_get':restarted_status,'restart_metadata_unchanged':True,'restart_media_sha256_matches':True,'restart_full_decode':'PASS','restart_range':'PASS','restart_watch_page':'PASS','restart_thumbnail':'PASS','source_bytes':source.stat().st_size,'source_sha256':source_hash,'uploaded_sha256_matches':True,'upload_seconds':round(upload_seconds,2),'source_duration':float(original['format']['duration']),'output_duration':float(info['format']['duration']),'output_bytes':target.stat().st_size,'width':ov['width'],'height':ov['height'],'output_codecs':['h264','aac'],'full_decode':'PASS','total_seconds':round(time.monotonic()-begin,2),'status':'PASS'}
                results.append(result)
                (root/'experiment/large-upload-results.json').write_text(json.dumps(results,indent=2))
                print(source.name,'PASS',result['total_seconds'],'seconds',flush=True)
                target.unlink()
        finally:
            process.terminate();process.wait(timeout=10)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit',type=int,help='Maximum number of complete videos to verify')
    run(parser.parse_args().limit)
