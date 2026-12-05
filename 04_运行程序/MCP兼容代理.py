import http.server
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).with_name('代理依赖')))
import urllib3

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / '02_配置文件/本机配置.json').read_text(encoding='utf-8-sig'))
UPSTREAM = urllib3.HTTPConnectionPool(
    '127.0.0.1', port=CONFIG['bridge_port'], maxsize=16, retries=False,
    timeout=urllib3.Timeout(connect=5, read=330),
)
(ROOT / '运行日志').mkdir(exist_ok=True)
LOG = str(ROOT / '运行日志' / 'proxy.log')
HOP_HEADERS = {'host', 'connection', 'transfer-encoding', 'content-length'}


def log(msg):
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(f'[{time.strftime("%H:%M:%S")}] {msg}\n')


class Proxy(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def _write_chunk(self, data):
        self.wfile.write(f'{len(data):x}\r\n'.encode() + data + b'\r\n')
        self.wfile.flush()

    def _relay(self):
        length = int(self.headers.get('Content-Length', 0) or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
        rpc = json.loads(body) if self.command == 'POST' and body else None
        method = rpc.get('method') if isinstance(rpc, dict) else None
        log(f'{self.command} [path omitted] rpc={method}')
        response = None
        headers_sent = False
        drained = False
        try:
            response = UPSTREAM.urlopen(
                self.command, self.path, body=body, headers=headers,
                preload_content=False, decode_content=False, redirect=False,
            )
            content_type = response.headers.get('Content-Type', '')
            is_sse = content_type.startswith('text/event-stream')
            initialize_json = method in ('initialize', 'tools/list') and is_sse
            stream = is_sse and not initialize_json and self.command != 'HEAD'
            if not stream:
                data = response.read()
                drained = True
                if initialize_json:
                    messages = []
                    for event in data.decode('utf-8').replace('\r\n', '\n').split('\n\n'):
                        payload = '\n'.join(line[5:].lstrip(' ') for line in event.splitlines()
                                            if line.startswith('data:'))
                        if payload.strip():
                            messages.append(json.loads(payload))
                    replies = [message for message in messages if message.get('id') == rpc.get('id')]
                    if len(replies) != 1:
                        raise ValueError('Expected exactly one discovery response')
                    data = json.dumps(replies[0], ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                    content_type = 'application/json'
            self.send_response(response.status)
            for key, value in response.headers.items():
                if key.lower() not in HOP_HEADERS | {'content-type', 'server', 'date'}:
                    self.send_header(key, value)
            if content_type:
                self.send_header('Content-Type', content_type)
            if stream:
                self.send_header('Transfer-Encoding', 'chunked')
            else:
                self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            headers_sent = True
            log(f'  -> {response.status} ct={content_type} streaming={stream}')
            if stream:
                pending = b''
                emitted = 0
                for chunk in response.stream(amt=65536, decode_content=False):
                    pending = (pending + chunk).replace(b'\r\n', b'\n')
                    while b'\n\n' in pending:
                        event, pending = pending.split(b'\n\n', 1)
                        # Gemini's SSE parser rejects the optional retry field.
                        lines = [line for line in event.split(b'\n') if not line.startswith(b'retry:')]
                        event = b'\n'.join(lines)
                        data_lines = [line[5:].lstrip(b' ') for line in lines if line.startswith(b'data:')]
                        # Keep event IDs without dispatching an empty JSON message.
                        if data_lines and not b'\n'.join(data_lines):
                            event = b'\n'.join(line for line in lines if not line.startswith(b'data:'))
                        framed = event + b'\n\n'
                        self._write_chunk(framed)
                        emitted += len(framed)
                drained = True
                if pending:
                    self._write_chunk(pending)
                    emitted += len(pending)
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
                log(f'  stream complete rpc={method} bytes={emitted}')
            elif self.command != 'HEAD':
                self.wfile.write(data)
                if response.status >= 400:
                    log(f'  upstream error status={response.status}')
        except (urllib3.exceptions.HTTPError, OSError, ValueError) as error:
            log(f'  -> ERR rpc={method} {type(error).__name__} (details omitted to avoid logging endpoint credentials)')
            self.close_connection = True
            if not headers_sent:
                self.send_error(502, 'Upstream relay failed')
        finally:
            if response is not None:
                if not drained:
                    response.close()
                response.release_conn()

    do_GET = do_POST = do_DELETE = do_PUT = do_OPTIONS = do_HEAD = _relay

    def log_message(self, *args):
        pass


if __name__ == '__main__':
    server = http.server.ThreadingHTTPServer(('127.0.0.1', CONFIG['proxy_port']), Proxy)
    log(f"=== proxy port={CONFIG['proxy_port']}; bridge={CONFIG['bridge_port']}; urllib3={urllib3.__version__} ===")
    server.serve_forever()
