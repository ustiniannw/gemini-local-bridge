"""Real loopback failure scenarios for staged diagnostics; no live credentials."""
import contextlib
import importlib.util
import io
import json
import logging
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parent.parent
import 协议回归测试 as fixture
sys.path.insert(0,str(ROOT/'04_运行程序'))
from MCP兼容代理 import Proxy
from 连接验证 import main
import 本机设置 as settings

SECRET='fake-diagnostic-secret-not-to-be-printed'


class Bridge(fixture.FakeBridge):
    def do_GET(self):
        if self.server.failure=='idle':
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Transfer-Encoding','chunked');self.end_headers()
            time.sleep(.4)
        else: super().do_GET()

    def do_POST(self):
        if self.server.failure=='html':
            self.rfile.read(int(self.headers['Content-Length']))
            data=SECRET.encode()
            self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        elif self.server.failure in ('403','503'):
            self.rfile.read(int(self.headers['Content-Length']))
            self.send_response(int(self.server.failure));self.send_header('Content-Length','0');self.end_headers()
        elif self.server.failure=='timeout':
            self.rfile.read(int(self.headers['Content-Length']))
            time.sleep(.5)
        else: super().do_POST()


class DiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bridge=fixture.http.server.ThreadingHTTPServer(('127.0.0.1',0),Bridge)
        cls.bridge.failure=None;cls.bridge.calls=[];cls.bridge.identity=False;cls.bridge.no_get=True
        cls.bridge.release=threading.Event();cls.bridge.release.set()
        cls.proxy=fixture.http.server.ThreadingHTTPServer(('127.0.0.1',0),Proxy)
        cls.proxy.endpoint_path='/gemini-mcp/'+SECRET
        cls.proxy.public_origin='https://mcp.example.test'
        cls.proxy.upstream=fixture.urllib3.HTTPConnectionPool('127.0.0.1',port=cls.bridge.server_port,retries=False)
        for server in (cls.bridge,cls.proxy):threading.Thread(target=server.serve_forever,daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for server in (cls.proxy,cls.bridge):server.shutdown();server.server_close()
        cls.proxy.upstream.close()

    def invoke(self,config,malformed=False):
        with tempfile.TemporaryDirectory(prefix='diagnostics fixture ') as directory:
            root=Path(directory);(root/'02_配置文件').mkdir()
            (root/'02_配置文件/本机配置.json').write_text('{'+SECRET if malformed else json.dumps(config),encoding='utf-8')
            (root/'02_配置文件/Gemini连接地址.txt').write_text('https://mcp.example.test/gemini-mcp/'+SECRET,encoding='utf-8')
            original=settings.ROOT;settings.ROOT=root
            argv=sys.argv;sys.argv=['check','--json','--timeout','.2']
            output=io.StringIO()
            try:
                with contextlib.redirect_stdout(output): code=main()
            finally:settings.ROOT=original;sys.argv=argv
        self.assertNotIn(SECRET,output.getvalue())
        result=json.loads(output.getvalue())
        self.assertGreaterEqual(result['seconds'],0)
        self.assertTrue(all(step['seconds']>=0 for step in result['steps']))
        return code,result

    def test_stages_and_failures(self):
        config={'bridge_port':self.bridge.server_port,'proxy_port':self.proxy.server_port}
        code,result=self.invoke(config)
        self.assertEqual(code,0);self.assertTrue(result['ok'])
        self.assertEqual(len(result['steps']),9)
        code,result=self.invoke(config,True)
        self.assertEqual(code,1);self.assertEqual(result['steps'][-1]['stage'],'configuration')
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));unused=sock.getsockname()[1]
        for key,stage in [('bridge_port','bridge'),('proxy_port','proxy')]:
            code,result=self.invoke(dict(config,**{key:unused}))
            self.assertEqual(code,1);self.assertEqual(result['steps'][-1]['stage'],stage)
            # Windows may silently drop a refused loopback SYN under local
            # filtering, so report the actual timeout/refusal without guessing.
            self.assertIn(result['steps'][-1]['reason'],('connection_refused','timeout'))
        for failure,reason in [('403','http_403'),('503','http_503'),('html','invalid_response'),('timeout','timeout')]:
            with self.subTest(failure=failure):
                self.bridge.failure=failure
                code,result=self.invoke(config)
                self.assertEqual(code,1);self.assertEqual(result['steps'][-1]['stage'],'local_initialize')
                self.assertEqual(result['steps'][-1]['reason'],reason)
                self.assertTrue(result['steps'][-1]['advice'])
        self.bridge.failure=None

    def test_disconnect_log_does_not_log_payload(self):
        output=io.StringIO();handler=logging.StreamHandler(output)
        logger=logging.getLogger('mcp-proxy');old_level=logger.level
        logger.setLevel(logging.INFO);logger.addHandler(handler)
        try:
            with socket.create_connection(('127.0.0.1',self.proxy.server_port)):pass
            code,result=self.invoke({'bridge_port':self.bridge.server_port,'proxy_port':self.proxy.server_port})
            self.assertEqual(code,0)
        finally:logger.removeHandler(handler);logger.setLevel(old_level)
        self.assertNotIn(SECRET,output.getvalue())
        self.assertIn('rpc_kind=initialize',output.getvalue())
        self.assertIn('seconds=',output.getvalue())

    def test_idle_get_stream_has_separate_log_category(self):
        output=io.StringIO();handler=logging.StreamHandler(output)
        logger=logging.getLogger('mcp-proxy');old_level=logger.level
        logger.setLevel(logging.INFO);logger.addHandler(handler)
        original=self.proxy.upstream.timeout
        self.proxy.upstream.timeout=fixture.urllib3.Timeout(connect=.1,read=.1)
        self.bridge.failure='idle'
        connection=fixture.http.client.HTTPConnection('127.0.0.1',self.proxy.server_port,timeout=1)
        try:
            connection.request('GET',self.proxy.endpoint_path)
            response=connection.getresponse()
            self.assertEqual(response.status,200)
            with self.assertRaises(fixture.http.client.IncompleteRead):response.read()
        finally:
            connection.close();self.proxy.upstream.timeout=original;self.bridge.failure=None
            logger.removeHandler(handler);logger.setLevel(old_level)
        self.assertIn('idle_event_stream_closed',output.getvalue())
        self.assertNotIn('relay_failed=',output.getvalue())
        self.assertNotIn(SECRET,output.getvalue())


if __name__=='__main__':unittest.main(verbosity=2)
