"""Offline HTTP regression checks; fake endpoint and fake Bridge, no user data."""
import gzip
import http.client
import http.server
import json
import socket
import sys
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / '04_运行程序'), str(ROOT / '04_运行程序/代理依赖')]
from MCP兼容代理 import Proxy
from 事件流 import compatible_event, data_value, events
import urllib3

PATH = '/gemini-mcp/offline-test-credential'


class FakeBridge(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            pass  # The checker deliberately closes completed, open-ended streams.

    def log_message(self, *args):
        pass

    def do_POST(self):
        rpc = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.calls.append((self.path, self.headers, rpc))
        if 'id' not in rpc:
            self.send_response(202)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        method = rpc['method']
        if method == 'initialize':
            result = {'protocolVersion': '2025-03-26', 'capabilities': {}, 'serverInfo': {'name': 'fake', 'version': 'test'}}
        elif method == 'tools/list':
            result = {'tools': [{'name': 'bridge_status'}, {'name': 'list_projects'}]}
        else:
            result = {'content': [{'type': 'text', 'text': 'offline fixture'}]}
        data = json.dumps({'jsonrpc': '2.0', 'id': rpc['id'], 'result': result}).encode()
        if method == 'test/json':
            data = gzip.compress(data)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Encoding', 'gzip')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Connection', 'x-internal')
            self.send_header('X-Internal', 'must-not-forward')
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Mcp-Session-Id', 'fake-session')
        if not self.server.identity:
            self.send_header('Transfer-Encoding', 'chunked')
        else:
            self.send_header('Connection', 'close')
        self.end_headers()
        pieces = [b'retry: 1000\r', b'\nid: fixture\r\ndata:\r\n\r', b'\ndata: ' + data + b'\r\n\r', b'\n']
        try:
            for piece in pieces:
                if self.server.identity:
                    self.wfile.write(piece)
                else:
                    self.wfile.write(f'{len(piece):x}\r\n'.encode() + piece + b'\r\n')
                self.wfile.flush()
            # Keep the upstream open: the reply must arrive before this release.
            self.server.release.wait(2)
            if not self.server.identity:
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = self.server.identity

    def do_GET(self):
        self.send_response(405 if self.server.no_get else 200)
        if self.server.no_get:
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Transfer-Encoding', 'chunked')
        self.end_headers()
        self.server.release.wait(2)
        try:
            self.wfile.write(b'0\r\n\r\n')
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_DELETE(self):
        self.send_response(204)
        self.send_header('Content-Length', '0')
        self.end_headers()


class TransportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bridge = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeBridge)
        cls.bridge.calls = []
        cls.bridge.no_get = False
        cls.bridge.identity = False
        cls.bridge.release = threading.Event()
        cls.proxy = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Proxy)
        cls.proxy.endpoint_path = PATH
        cls.proxy.public_origin = 'https://mcp.example.test'
        cls.proxy.upstream = urllib3.HTTPConnectionPool('127.0.0.1', port=cls.bridge.server_port, retries=False)
        for server in (cls.bridge, cls.proxy):
            threading.Thread(target=server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.bridge.release.set()
        cls.proxy.shutdown()
        cls.bridge.shutdown()
        cls.proxy.server_close()
        cls.bridge.server_close()
        cls.proxy.upstream.close()

    def request(self, method='POST', path=PATH, body=None, headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.proxy.server_port, timeout=1)
        connection.request(method, path, body=body, headers=dict({'Connection':'close'}, **(headers or {})))
        response = connection.getresponse()
        return connection, response

    def rpc(self, method='initialize'):
        return json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method})

    def test_01_no_arbitrary_routes(self):
        before = len(self.bridge.calls)
        for path in ('/', '/api/status', PATH+'?x=1', PATH+'/', '/gemini-mcp/wrong', '/gemini-mcp/%6fffline-test-credential'):
            with self.subTest(path=path):
                try:
                    connection, response = self.request(path=path, body=self.rpc())
                except (ConnectionResetError, ConnectionAbortedError, http.client.RemoteDisconnected):
                    # Reject before reading an unauthenticated body: on Windows
                    # a close with unread bytes can surface as TCP reset.
                    continue
                self.assertEqual(response.status, 404)
                self.assertNotIn(PATH, response.read().decode())
                connection.close()
        self.assertEqual(before, len(self.bridge.calls))

    def test_02_origin_and_json(self):
        for body, headers, status in [(self.rpc(), {'Origin':'https://evil.example'},403), ('{',{},400), ('[]',{},400), ('null',{},400)]:
            try:
                connection, response = self.request(body=body, headers=headers)
            except (ConnectionResetError, ConnectionAbortedError, http.client.RemoteDisconnected):
                if status==403:
                    continue
                raise
            self.assertEqual(response.status,status)
            response.read()
            connection.close()

    def test_03_framing_errors(self):
        for fields, status in [('Content-Length: -1\r\n',400), ('Content-Length: 20000000\r\n',413),
                               ('Content-Length: 1\r\nContent-Length: 1\r\n',400),
                               ('Transfer-Encoding: chunked\r\n',501), ('',411)]:
            with socket.create_connection(('127.0.0.1',self.proxy.server_port),timeout=1) as sock:
                sock.sendall(f'POST {PATH} HTTP/1.1\r\nHost: localhost\r\n{fields}\r\n'.encode())
                self.assertIn(f' {status} '.encode(),sock.recv(4096))

    def test_04_discovery_does_not_wait_for_eof(self):
        self.bridge.release.clear()
        for identity in (False,True):
            self.bridge.identity = identity
            connection, response = self.request(body=self.rpc())
            self.assertEqual(response.headers.get_content_type(),'application/json')
            self.assertEqual(json.loads(response.read())['id'],1)
            self.assertEqual(response.getheader('Mcp-Session-Id'),'fake-session')
            connection.close()
        self.bridge.identity = False

    def test_05_stream_first_event_and_filtering(self):
        self.bridge.release.clear()
        connection, response = self.request(body=self.rpc('tools/call'))
        iterator = events(response)
        first = next(iterator)
        self.assertEqual(first,[b'id: fixture'])
        second = next(iterator)
        self.assertEqual(json.loads(data_value(second))['id'],1)
        self.assertNotIn(b'retry',b'\n'.join(first+second))
        connection.close()
        response.close()

    def test_06_compression_and_hop_headers(self):
        connection,response=self.request(body=self.rpc('test/json'),headers={'Connection':'x-client','X-Client':'private'})
        self.assertEqual(json.loads(response.read())['id'],1)
        self.assertIsNone(response.getheader('Content-Encoding'))
        self.assertIsNone(response.getheader('X-Internal'))
        self.assertIsNone(self.bridge.calls[-1][1].get('X-Client'))
        connection.close()

    def test_07_sse_framing_byte_boundaries(self):
        class Chunks:
            def __init__(self,data): self.data=iter([bytes([n]) for n in data])
            def read1(self,_): return next(self.data,b'')
        for ending in (b'\n',b'\r\n',b'\r'):
            raw=ending.join([b'retry: 1000',b'id: 3',b'data: '+json.dumps({'text':'中文'}).encode(),b'',b''])
            found=list(events(Chunks(raw)))
            self.assertEqual(len(found),1)
            self.assertEqual(json.loads(data_value(found[0]))['text'],'中文')
            self.assertNotIn(b'retry',compatible_event(found[0]))
        self.assertEqual(list(events(Chunks(b'data: unfinished'))),[])



if __name__ == '__main__':
    unittest.main(verbosity=2)
