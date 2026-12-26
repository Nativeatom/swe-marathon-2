"""Verify streamed upload limits, permissions, and interrupted transfer cleanup."""
import http.client
import json
from pathlib import Path
import socket
import tempfile
import time
import verify as auth


def send(length: int | None, token: str, content_type: str = 'application/octet-stream') -> int:
    """Send only headers; rejected requests must not wait for the body."""
    conn=http.client.HTTPConnection('127.0.0.1',auth.port,timeout=5)
    conn.putrequest('POST',f'/api/channels/{cid}/upload?title=boundary')
    if length is not None:conn.putheader('Content-Length',str(length))
    conn.putheader('Content-Type',content_type)
    conn.putheader('Authorization','Bearer '+token)
    conn.endheaders()
    response=conn.getresponse();status=response.status;response.read();conn.close()
    return status


if __name__=='__main__':
    root=Path(__file__).resolve().parents[1];results=[]
    with tempfile.TemporaryDirectory() as temporary:
        auth.app=root/'solution/server.py';auth.database=Path(temporary)/'db.sqlite3'
        with socket.socket() as s:s.bind(('127.0.0.1',0));auth.port=s.getsockname()[1]
        auth.base=f'http://127.0.0.1:{auth.port}'
        with (Path(temporary)/'server.log').open('w') as auth.log:
            process=auth.start()
            try:
                tokens=[]
                for name in ('uploader','outsider'):
                    body={'username':name,'password':'boundary-password'}
                    auth.request('POST','/api/register',body)
                    tokens.append(auth.request('POST','/api/login',body)[1]['access_token'])
                cid=auth.request('POST','/api/channels',{'name':'upload'},tokens[0])[1]['id']
                for title in (' ', 'x' * 201):
                    status, _ = auth.request('POST', f'/api/channels/{cid}/videos',
                                             {'title': title, 'data_base64': 'AA=='}, tokens[0])
                    assert status == 400
                    results.append({'case': f'invalid video title length {len(title)}', 'status': 'PASS'})
                conn = http.client.HTTPConnection('127.0.0.1', auth.port, timeout=5)
                conn.putrequest('POST', f'/api/channels/{cid}/videos')
                conn.putheader('Content-Type', 'application/json')
                conn.putheader('Content-Length', str(32 * 1024**2 + 1))
                conn.putheader('Authorization', 'Bearer ' + tokens[0])
                conn.endheaders()
                assert conn.getresponse().status == 400
                conn.close()
                results.append({'case': 'JSON body over 32 MiB rejected before upload', 'status': 'PASS'})
                for name,length,token,ctype,expected in [('oversized',16*1024**3+1,tokens[0],'application/octet-stream',413),('missing length',None,tokens[0],'application/octet-stream',411),('empty',0,tokens[0],'application/octet-stream',400),('wrong content type',100,tokens[0],'text/plain',415),('anonymous',100,'','application/octet-stream',401),('wrong owner',100,tokens[1],'application/octet-stream',403)]:
                    assert send(length,token,ctype)==expected,name
                    results.append({'case':name,'status':'PASS'})
                conn=http.client.HTTPConnection('127.0.0.1',auth.port,timeout=5)
                conn.putrequest('POST',f'/api/channels/{cid}/upload?title=interrupted')
                conn.putheader('Content-Length','10000000');conn.putheader('Content-Type','application/octet-stream');conn.putheader('Authorization','Bearer '+tokens[0]);conn.endheaders();conn.send(b'partial');conn.sock.shutdown(socket.SHUT_WR)
                assert conn.getresponse().status==400;conn.close()
                time.sleep(.2)
                assert auth.request('GET',f'/api/channels/{cid}/videos')[1]['data']==[]
                assert not list(auth.database.with_suffix('.media').iterdir())
                results.append({'case':'interrupted upload leaves no record or staging file','status':'PASS'})
            finally:process.terminate();process.wait(timeout=5)
    (root/'experiment/upload-boundary-results.json').write_text(json.dumps(results,indent=2))
    print(json.dumps(results))
