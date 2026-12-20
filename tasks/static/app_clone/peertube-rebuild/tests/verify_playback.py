"""Small synthetic media checks for browser playback, seeking, privacy, and restart."""
import base64
import json
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request
import urllib.error
import verify as auth
from verify_media import fixture,upload,wait_video


def req(url: str, token: str='') -> tuple[int,bytes,dict]:
    """Fetch a playback resource and capture status, body, and response headers."""
    request=urllib.request.Request(auth.base+url,headers={'Authorization':'Bearer '+token} if token else {})
    try:response=urllib.request.urlopen(request,timeout=10)
    except urllib.error.HTTPError as exc:response=exc
    with response:return response.status,response.read(),dict(response.headers)


def run() -> list[dict]:
    """Run isolated HTTP playback checks with generated media and real restarts.

    Returns:
        Case dictionaries containing names and PASS/FAIL status.

    Raises:
        AssertionError: A response violates playback or persistence requirements.

    Temporary databases and server processes are cleaned up on exit.
    """
    root=Path(__file__).resolve().parents[1];cases=[]
    def check(name: str,ok: bool) -> None:
        cases.append({'case':name,'status':'PASS' if ok else 'FAIL'})
        assert ok,name
    with tempfile.TemporaryDirectory() as temporary:
        tmp=Path(temporary);auth.app=root/'solution/server.py';auth.database=tmp/'state.sqlite3'
        with auth.socket.socket() as sock:sock.bind(('127.0.0.1',0));auth.port=sock.getsockname()[1]
        auth.base=f'http://127.0.0.1:{auth.port}'
        with (tmp/'server.log').open('w') as auth.log:
            process=auth.start()
            try:
                tokens=[]
                for user in ('alice','bob'):
                    credentials={'username':user,'password':'playback-password'};auth.request('POST','/api/register',credentials);tokens.append(auth.request('POST','/api/login',credentials)[1]['access_token'])
                cid=auth.request('POST','/api/channels',{'name':'Watch'},tokens[0])[1]['id']
                src=tmp/'timed.mp4';fixture(src,'red',True)
                st,accepted=upload(cid,src.read_bytes(),'Timed frames',tokens[0]);check('authenticated upload',st==202)
                video=wait_video(accepted['id']);vid=video['id'];check('processed ready',video['status']=='ready')
                status,page,_=req('/videos/'+vid);check('watch page',status==200 and b'<video' in page and b'controls' in page and b'Duration:' in page)
                check('anonymous public metadata',req('/api/videos/'+vid)[0]==200)
                status,media,headers=req('/api/videos/'+vid+'/media');check('public playback bytes',status==200 and headers.get('Content-Type','').startswith('video/mp4') and len(media)>10000)
                offset=max(1,len(media)//2);request=urllib.request.Request(auth.base+'/api/videos/'+vid+'/media',headers={'Range':f'bytes={offset}-{offset+1023}'})
                try:r=urllib.request.urlopen(request)
                except urllib.error.HTTPError as e:r=e
                check('range seeking',r.status==206 and len(r.read())==1024)
                cursor=tmp/'seek.mp4';cursor.write_bytes(media)
                frame=subprocess.check_output(['ffmpeg','-v','error','-ss','1.0','-i',str(cursor),'-frames:v','1','-vf','scale=1:1','-f','rawvideo','-pix_fmt','rgb24','pipe:1'])
                check('temporal frame decoding',len(frame)==3 and frame[0]>180 and frame[2]<60)
                private=auth.request('PUT','/api/videos/'+vid,{'title':'Renamed timed frames','privacy':'private'},tokens[0]);check('owner privacy update',private[0]==200 and private[1]['privacy']=='private' and private[1]['title']=='Renamed timed frames')
                check('anonymous private page hidden',req('/videos/'+vid)[0]==404)
                check('other user private media hidden',req('/api/videos/'+vid+'/media',tokens[1])[0]==404)
                check('anonymous private metadata hidden',req('/api/videos/'+vid)[0]==404)
                check('anonymous channel page hides private title',b'Renamed timed frames' not in req('/channels/'+str(cid))[1])
                check('other user channel page hides private title',b'Renamed timed frames' not in req('/channels/'+str(cid),tokens[1])[1])
                check('owner channel page includes private title',b'Renamed timed frames' in req('/channels/'+str(cid),tokens[0])[1])
                check('owner private playback',req('/videos/'+vid,tokens[0])[0]==200 and req('/api/videos/'+vid+'/media',tokens[0])[0]==200)
                process.terminate();process.wait(timeout=5)
                process=auth.start()
                check('anonymous private metadata hidden after restart',req('/api/videos/'+vid)[0]==404)
                check('other user private metadata hidden after restart',req('/api/videos/'+vid,tokens[1])[0]==404)
                restart_status,restart_body=auth.request('GET','/api/videos/'+vid,token=tokens[0])
                check('owner private metadata after restart',restart_status==200 and restart_body['id']==vid and restart_body['privacy']=='private' and restart_body['title']=='Renamed timed frames')
                check('owner private media after restart',req('/api/videos/'+vid+'/media',tokens[0])[0]==200)
                auth.request('PUT','/api/videos/'+vid,{'title':'Timed frames','privacy':'public'},tokens[0])
                check('media after restart',req('/api/videos/'+vid+'/media')[0]==200)
                check('public metadata after privacy update',req('/api/videos/'+vid)[0]==200)
                request=urllib.request.Request(auth.base+f'/api/channels/{cid}/upload?title=Streamed',data=src.read_bytes(),headers={'Content-Type':'application/octet-stream','Authorization':'Bearer '+tokens[0]},method='POST')
                with urllib.request.urlopen(request,timeout=10) as response:
                    streamed=json.loads(response.read())
                    check('binary upload accepted',response.status==202)
                stream_id=streamed['id']
                stream_status,stream_body=auth.request('GET','/api/videos/'+stream_id)
                check('binary upload ID immediately readable',stream_status==200 and stream_body['id']==stream_id)
                check('binary upload reaches ready',wait_video(stream_id)['status']=='ready')
                check('binary upload playable',req('/api/videos/'+stream_id+'/media')[0]==200)
                process.terminate();process.wait(timeout=5)
                process=auth.start()
                check('binary upload persists after restart',req('/api/videos/'+stream_id)[0]==200 and req('/api/videos/'+stream_id+'/media')[0]==200)
                audio=tmp/'audio.raw';subprocess.run(['ffmpeg','-v','error','-i',str(cursor),'-vn','-f','s16le',str(audio)],check=True)
                check('audio decoded',audio.stat().st_size>10000)
            finally:process.terminate();process.wait(timeout=5)
    return cases


if __name__=='__main__':
    result=run(); print(json.dumps(result,indent=2))
    (Path(__file__).resolve().parents[1]/'experiment/playback-results.json').write_text(json.dumps(result,indent=2))
