"""Loopback MCP compatibility relay. Only the configured credential URL is routed."""
import http.server
import json
import logging
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

DEPENDENCIES = Path(__file__).with_name('代理依赖')
if not (DEPENDENCIES / 'urllib3/__init__.py').is_file():
    raise SystemExit('缺少私有 urllib3。请选管理菜单 6，或完整解压匹配的运行包。')
sys.path.insert(0, str(DEPENDENCIES))
import urllib3

from 本机设置 import ROOT, load_settings
from 事件流 import compatible_event, data_value, events

HOP_HEADERS = {'host', 'connection', 'keep-alive', 'proxy-authenticate',
               'proxy-authorization', 'te', 'trailer', 'transfer-encoding', 'upgrade',
               'content-length'}
MAX_REQUEST_BYTES = 16 * 1024 * 1024
LOGGER = logging.getLogger('mcp-proxy')


class Proxy(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'MCP-Compatibility'
    sys_version = ''
    timeout = 30

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            # TCP health probes and clients closing a keep-alive socket are
            # expected; no traceback with request/connection details is needed.
            LOGGER.info('client_connection_closed')

    def _reject(self, status, message):
        self.close_connection = True
        self.send_error(status, message)

    def _allowed(self):
        if self.path != self.server.endpoint_path:
            self._reject(404, 'Not found')
            return False
        if self.headers.get('Origin') not in (None, self.server.public_origin, 'https://gemini.google.com'):
            self._reject(403, 'Origin not allowed')
            return False
        if self.headers.get('Transfer-Encoding'):
            self._reject(501, 'Use Content-Length instead of Transfer-Encoding')
            return False
        lengths = self.headers.get_all('Content-Length', [])
        if len(lengths) > 1 or (lengths and (not lengths[0].isascii() or not lengths[0].isdecimal())):
            self._reject(400, 'Invalid Content-Length')
            return False
        if lengths and len(lengths[0]) > 9:
            self._reject(413, 'JSON request exceeds 16 MiB')
            return False
        self.body_length = int(lengths[0]) if lengths else 0
        if self.body_length > MAX_REQUEST_BYTES:
            self._reject(413, 'JSON request exceeds 16 MiB')
            return False
        if self.command == 'POST' and not lengths:
            self._reject(411, 'Content-Length required')
            return False
        return True

    def handle_expect_100(self):
        if not self._allowed():
            return False
        return super().handle_expect_100()

    def _write_chunk(self, data):
        self.wfile.write(f'{len(data):x}\r\n'.encode() + data + b'\r\n')
        self.wfile.flush()

    def _relay(self):
        if not self._allowed():
            return
        if self.command not in ('GET', 'POST', 'DELETE', 'OPTIONS', 'HEAD'):
            self._reject(405, 'Method not allowed')
            return
        response = None
        headers_sent = False
        drained = False
        began = time.monotonic()
        rpc_kind = 'none'
        event_count = 0
        try:
            body = self.rfile.read(self.body_length) if self.body_length else None
            if body is not None and len(body) != self.body_length:
                self._reject(400, 'Incomplete request body')
                return
            rpc = None
            if self.command == 'POST':
                try:
                    rpc = json.loads(body or b'')
                except (ValueError, UnicodeError):
                    self._reject(400, 'Invalid JSON')
                    return
                if not isinstance(rpc, dict) or rpc.get('jsonrpc') != '2.0' or not isinstance(rpc.get('method'), str):
                    self._reject(400, 'Expected a JSON-RPC 2.0 request object')
                    return
            method = rpc['method'] if rpc else None
            rpc_kind = method if method in ('initialize', 'tools/list', 'tools/call') else 'other'
            # Never log client-provided method strings, URLs, headers or payloads.
            LOGGER.info('request=%s rpc_kind=%s', self.command, rpc_kind)
            excluded = HOP_HEADERS | {value.strip().lower() for value in self.headers.get('Connection', '').split(',')}
            headers = {key: value for key, value in self.headers.items() if key.lower() not in excluded}
            headers['Accept-Encoding'] = 'identity'
            response = self.server.upstream.urlopen(
                self.command, self.path, body=body, headers=headers,
                preload_content=False, decode_content=True, redirect=False,
            )
            content_type = response.headers.get('Content-Type', '')
            is_sse = content_type.split(';')[0].strip().lower() == 'text/event-stream'
            discovery = method in ('initialize', 'tools/list') and 'id' in rpc and is_sse and response.status == 200
            stream = is_sse and not discovery and self.command != 'HEAD'
            if discovery:
                for lines in events(response):
                    payload = data_value(lines)
                    if not payload:
                        continue
                    message = json.loads(payload)
                    if isinstance(message, dict) and message.get('id') == rpc['id']:
                        data = json.dumps(message, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                        break
                else:
                    raise ValueError('Discovery reply missing')
                drained = response.isclosed()
                content_type = 'application/json'
            elif not stream:
                data = response.read()
                drained = True
            self.send_response(response.status)
            excluded = HOP_HEADERS | {'content-type', 'content-encoding', 'server', 'date'}
            excluded |= {value.strip().lower() for value in response.headers.get('Connection', '').split(',')}
            if discovery or stream:
                excluded |= {'etag', 'content-md5'}
            for key, value in response.headers.items():
                if key.lower() not in excluded:
                    self.send_header(key, value)
            if content_type:
                self.send_header('Content-Type', content_type)
            if stream:
                self.send_header('Transfer-Encoding', 'chunked')
                self.send_header('Cache-Control', 'no-cache, no-transform')
                self.send_header('X-Accel-Buffering', 'no')
            elif self.command == 'HEAD':
                if response.headers.get('Content-Length'):
                    self.send_header('Content-Length', response.headers['Content-Length'])
            else:
                self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            headers_sent = True
            LOGGER.info('status=%s streaming=%s header_seconds=%.3f', response.status, stream, time.monotonic()-began)
            if stream:
                for lines in events(response):
                    self._write_chunk(compatible_event(lines))
                    event_count += 1
                drained = True
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            elif self.command != 'HEAD':
                self.wfile.write(data)
            LOGGER.info('request_complete rpc_kind=%s seconds=%.3f events=%s', rpc_kind, time.monotonic()-began, event_count)
        except (urllib3.exceptions.HTTPError, OSError, ValueError) as error:
            if isinstance(error,ConnectionError):
                LOGGER.info('client_disconnected rpc_kind=%s seconds=%.3f', rpc_kind, time.monotonic()-began)
            elif isinstance(error,urllib3.exceptions.ReadTimeoutError) and self.command=='GET' and headers_sent:
                LOGGER.info('idle_event_stream_closed seconds=%.3f',time.monotonic()-began)
            else:
                LOGGER.warning('relay_failed=%s rpc_kind=%s headers_sent=%s events=%s seconds=%.3f (details omitted)',
                               type(error).__name__,rpc_kind,headers_sent,event_count,time.monotonic()-began)
            self.close_connection = True
            if not headers_sent:
                self.send_error(502, 'Upstream relay failed')
        finally:
            if response is not None:
                if not drained:
                    response.close()
                response.release_conn()

    do_GET = do_POST = do_DELETE = do_OPTIONS = do_HEAD = do_PUT = do_PATCH = _relay

    def log_message(self, *args):
        pass


def main():
    try:
        config, _, parsed = load_settings()
    except (OSError, ValueError):
        raise SystemExit('Invalid configuration / Gemini URL. See 02_配置文件/配置填写说明.md; credentials omitted.')
    (ROOT / '运行日志').mkdir(exist_ok=True)
    handler = RotatingFileHandler(ROOT / '运行日志/proxy.log', maxBytes=1024 * 1024, backupCount=2, encoding='utf-8')
    handler.setFormatter(logging.Formatter('[%(asctime)s] %(message)s'))
    LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.INFO)
    upstream = urllib3.HTTPConnectionPool(
        '127.0.0.1', port=config['bridge_port'], maxsize=16, retries=False,
        timeout=urllib3.Timeout(connect=5, read=330),
    )
    with http.server.ThreadingHTTPServer(('127.0.0.1', config['proxy_port']), Proxy) as server:
        server.endpoint_path = parsed.path
        server.public_origin = f'{parsed.scheme}://{parsed.netloc}'
        server.upstream = upstream
        LOGGER.info('proxy_started urllib3=%s', urllib3.__version__)
        try:
            server.serve_forever()
        finally:
            upstream.close()


if __name__ == '__main__':
    main()
