"""Read-only MCP checks. Read the new computer's Gemini URL from 02_配置文件/Gemini连接地址.txt."""
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

root = Path(__file__).resolve().parent.parent
config = json.loads((root / '02_配置文件/本机配置.json').read_text(encoding='utf-8-sig'))
endpoint = (root / '02_配置文件/Gemini连接地址.txt').read_text(encoding='utf-8-sig').strip()
parsed = urllib.parse.urlsplit(endpoint)
if parsed.scheme != 'https' or not parsed.netloc or not parsed.path.startswith('/gemini-mcp/') or parsed.query or parsed.fragment:
    raise ValueError('02_配置文件/Gemini连接地址.txt must contain your complete HTTPS Gemini URL copied from Bridge.')
public = '--public' in sys.argv
url = endpoint if public else f"http://127.0.0.1:{config['proxy_port']}{parsed.path}"
opener = urllib.request.build_opener() if public else urllib.request.build_opener(urllib.request.ProxyHandler({}))
headers = {
    'User-Agent': 'Mozilla/5.0 (Gemini-Bridge-Migration-Check)',
    'Accept': 'application/json, text/event-stream',
    'Content-Type': 'application/json',
    'Mcp-Protocol-Version': '2025-11-25',
}


def call(method, params=None, request_id=None):
    payload = {'jsonrpc': '2.0', 'method': method}
    if request_id is not None:
        payload['id'] = request_id
    if params is not None:
        payload['params'] = params
    with opener.open(urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers), timeout=40) as response:
        raw = response.read().decode('utf-8')
        if response.headers.get('Mcp-Session-Id'):
            headers['Mcp-Session-Id'] = response.headers['Mcp-Session-Id']
        if request_id is None:
            if response.status != 202:
                raise ValueError(f'Notification returned {response.status}, expected 202')
            return None
        if any(line.startswith('retry:') for line in raw.splitlines()):
            raise ValueError('Unsupported retry field remains in SSE')
        if response.headers.get('Content-Type', '').startswith('application/json'):
            messages = [json.loads(raw)]
        else:
            messages = []
            for event in raw.replace('\r\n', '\n').split('\n\n'):
                values = [line[5:].lstrip(' ') for line in event.splitlines() if line.startswith('data:')]
                if values:
                    data = '\n'.join(values)
                    if not data:
                        raise ValueError('Empty SSE data message remains')
                    messages.append(json.loads(data))
        replies = [message for message in messages if message.get('id') == request_id]
        if len(replies) != 1 or 'error' in replies[0]:
            raise ValueError(f'Invalid JSON-RPC reply for {method}')
        result = replies[0]['result']
        if result.get('isError'):
            raise ValueError(f'Bridge tool failed for {params.get("name")}')
        return result


failed = False
event_stream = None
try:
    print('Checking public endpoint...' if public else 'Checking local compatibility proxy...')
    call('initialize', {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'migration-check', 'version': '1'}}, 'init')
    call('notifications/initialized')
    event_stream = opener.open(urllib.request.Request(url, headers=dict(headers, Accept='text/event-stream')), timeout=40)
    if event_stream.status != 200 or not event_stream.headers.get('Content-Type', '').startswith('text/event-stream'):
        raise ValueError('GET event stream failed')
    for line in event_stream:
        if line.startswith(b'retry:'):
            raise ValueError('GET event stream contains unsupported retry field')
        if line in (b'\n', b'\r\n'):
            break
    print('GET event stream: OK; keeping open during tool calls')
    tools = call('tools/list', {}, 'tools')['tools']
    names = {tool['name'] for tool in tools}
    if not {'bridge_status', 'list_projects'} <= names:
        raise ValueError('Required read-only tools missing')
    print(f'tools/list: OK ({len(tools)} tools)')
    status = call('tools/call', {'name': 'bridge_status', 'arguments': {}}, 'status')
    projects = call('tools/call', {'name': 'list_projects', 'arguments': {}}, 'projects')
    print('bridge_status: OK; MCP=' + str(status.get('structuredContent', {}).get('mcp_state', 'see Gemini for details')))
    print('list_projects: OK; projects=' + str(len(projects.get('structuredContent', {}).get('projects', []))))
    print('PASS: read-only checks. Now verify the same calls in Gemini itself.')
except (urllib.error.URLError, OSError, ValueError, KeyError) as error:
    failed = True
    print('FAIL: ' + str(error).replace(endpoint, '[endpoint omitted]').replace(parsed.path, '[path omitted]'))
finally:
    if headers.get('Mcp-Session-Id'):
        try:
            with opener.open(urllib.request.Request(url, headers=headers, method='DELETE'), timeout=15) as response:
                response.read()
        except (urllib.error.URLError, OSError) as error:
            print('Session cleanup failed: ' + type(error).__name__)
    if event_stream:
        event_stream.close()
sys.exit(1 if failed else 0)
