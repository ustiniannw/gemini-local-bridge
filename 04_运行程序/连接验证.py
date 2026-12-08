"""Read-only staged MCP diagnostics. Never prints URLs, credentials or tool data."""
import argparse
import http.client
import json
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request

from 本机设置 import load_settings
from 事件流 import data_value, events

LABELS = {
    'configuration': '本机配置与专用链接格式',
    'bridge': '本机 Bridge 端口',
    'proxy': '本机兼容代理端口',
    'initialize': '公网 HTTPS MCP 初始化',
    'local_initialize': '本机 MCP 初始化',
    'notification': 'MCP 初始化通知',
    'stream': '可选 GET 事件流',
    'tools': '工具发现',
    'status': 'bridge_status 只读调用',
    'projects': 'list_projects 只读调用',
}
ADVICE = {
    'configuration': '打开状态页，在本地修复提示的配置或凭据文件后重查；停止入口仍可使用。',
    'bridge': '启动完整 Bridge，确认其 MCP 端口与本机配置一致。',
    'proxy': '使用本目录管理菜单启动；若端口占用，先确认所属进程再处理。',
    'public': '若本机检查通过，请检查隧道/公网路由、连接器日志和 HTTP 代理设置，可对比公网直连检查；不要盲改系统网络。',
    'local': '查看本目录代理日志与 Bridge 状态，核对完整专用链接；更改链接路径或端口后重启代理。',
    'auth': '核对保存的 Gemini 专用链接与 Bridge 授权；公网请求还需检查服务商访问规则，单凭 HTTP 401/403 不能确定拒绝来源。',
    'gateway': '检查连接器是否注册成功、公网入口是否指向代理端口；网关错误本身不能证明具体哪个组件失败。',
    'tls': '检查证书信任、系统时间与 HTTP 代理路径，保留 TLS 证书验证。',
    'protocol': '检查入口是否插入登录/确认页或缓存 SSE，核对 Bridge/代理版本；不要公开响应正文和凭据链接。',
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public', action='store_true', help='Check saved public HTTPS endpoint')
    parser.add_argument('--direct', action='store_true', help='Bypass system HTTP proxies for this check only')
    parser.add_argument('--timeout', type=float, default=40, help='Per-network-operation timeout in seconds (default 40)')
    parser.add_argument('--json', action='store_true', help='Print safe structured timing/status results only')
    args = parser.parse_args()
    if not 0 < args.timeout <= 330:
        parser.error('timeout must be greater than zero and at most 330 seconds')
    headers = {'User-Agent': 'Gemini-Local-Bridge-Check', 'Accept': 'application/json, text/event-stream',
               'Content-Type': 'application/json', 'Mcp-Protocol-Version': '2025-11-25'}
    stream = None
    opener = None
    url = None
    started = time.monotonic()
    stage_started = started
    stage = 'configuration'
    report = {'route': 'public' if args.public else 'local', 'steps': [], 'ok': False}

    def begin(name):
        nonlocal stage, stage_started
        stage, stage_started = name, time.monotonic()
        if not args.json:
            print(f'[{len(report["steps"])+1}] {LABELS[name]} ...', flush=True)

    def done(note=None):
        elapsed = round(time.monotonic()-stage_started, 3)
        report['steps'].append({'stage':stage, 'ok':True, 'seconds':elapsed, 'note':note})
        if not args.json:
            print(f'  OK ({elapsed:.3f}s)' + (f' [{note}]' if note else ''), flush=True)

    def call(method, params=None, request_id=None):
        payload = {'jsonrpc':'2.0', 'method':method}
        if request_id is not None: payload['id'] = request_id
        if params is not None: payload['params'] = params
        with opener.open(urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers), timeout=args.timeout) as response:
            if response.headers.get('Mcp-Session-Id'):
                headers['Mcp-Session-Id'] = response.headers['Mcp-Session-Id']
            if request_id is None:
                if response.status != 202: raise ValueError('Notification rejected')
                return None
            content_type = response.headers.get_content_type()
            if content_type == 'application/json':
                message = json.load(response)
            elif content_type == 'text/event-stream':
                for lines in events(response):
                    if any(line.partition(b':')[0] == b'retry' for line in lines):
                        raise ValueError('Unsupported SSE retry')
                    data = data_value(lines)
                    if not data: continue
                    message = json.loads(data)
                    if isinstance(message, dict) and message.get('id') == request_id: break
                else: raise ValueError('Matching reply missing')
            else: raise ValueError('Expected JSON or SSE')
            if not isinstance(message, dict) or message.get('id') != request_id or 'error' in message:
                raise ValueError('Invalid reply or RPC error')
            result = message.get('result')
            if not isinstance(result, dict) or result.get('isError'):
                raise ValueError('Invalid result or tool error')
            return result

    try:
        begin('configuration')
        config, endpoint, parsed = load_settings()
        done()
        for name, port in [('bridge',config['bridge_port']), ('proxy',config['proxy_port'])]:
            begin(name)
            with socket.create_connection(('127.0.0.1',port), timeout=min(args.timeout,5)): pass
            done()
        url = endpoint if args.public else f"http://127.0.0.1:{config['proxy_port']}{parsed.path}"
        proxy = urllib.request.ProxyHandler({}) if args.direct or not args.public else urllib.request.ProxyHandler()
        opener = urllib.request.build_opener(proxy, NoRedirect())
        begin('initialize' if args.public else 'local_initialize')
        result = call('initialize', {'protocolVersion': headers['Mcp-Protocol-Version'], 'capabilities': {},
                      'clientInfo': {'name':'gemini-local-bridge-check','version':'0.2.4'}}, 'init')
        protocol = result.get('protocolVersion')
        if not isinstance(protocol,str) or not protocol or '\r' in protocol or '\n' in protocol:
            raise ValueError('Invalid negotiated protocol version')
        headers['Mcp-Protocol-Version'] = protocol
        done()
        begin('notification')
        call('notifications/initialized')
        done()
        begin('stream')
        try:
            stream = opener.open(urllib.request.Request(url,headers=dict(headers,Accept='text/event-stream')), timeout=args.timeout)
        except urllib.error.HTTPError as error:
            if error.code != 405: raise
            error.close()
            done('HTTP 405：服务端可不提供独立事件流')
        else:
            if stream.status != 200 or stream.headers.get_content_type() != 'text/event-stream':
                raise ValueError('Unexpected GET stream response')
            done('已打开，不等待空闲事件')
        begin('tools')
        tools = call('tools/list',{},'tools').get('tools')
        if not isinstance(tools,list) or not {'bridge_status','list_projects'} <= {tool.get('name') for tool in tools if isinstance(tool,dict)}:
            raise ValueError('Required Bridge tools missing')
        report['tool_count'] = len(tools)
        done()
        for name, tool in [('status','bridge_status'), ('projects','list_projects')]:
            begin(name)
            call('tools/call',{'name':tool,'arguments':{}},name)
            done()
        report['ok'] = True
    except (OSError,ValueError,KeyError,TypeError,http.client.HTTPException) as error:
        elapsed = round(time.monotonic()-stage_started,3)
        advice = ADVICE.get(stage,ADVICE['public' if args.public else 'local'])
        reason = 'invalid_configuration' if stage=='configuration' else 'invalid_response'
        if stage not in ('configuration','bridge','proxy') and isinstance(error,(ValueError,KeyError,TypeError,http.client.HTTPException)):
            advice = ADVICE['protocol']
        if isinstance(error,urllib.error.HTTPError):
            reason = f'http_{error.code}'
            if error.code in (401,403): advice=ADVICE['auth']
            elif error.code in (502,503,504,530): advice=ADVICE['gateway']
            elif 300 <= error.code < 400: advice=ADVICE['protocol']
            error.close()
        elif isinstance(error,(TimeoutError,socket.timeout)) or isinstance(getattr(error,'reason',None),TimeoutError):
            reason = 'timeout'
        elif isinstance(error,ssl.SSLError) or isinstance(getattr(error,'reason',None),ssl.SSLError):
            reason,advice = 'tls_error',ADVICE['tls']
        elif isinstance(error,ConnectionRefusedError) or isinstance(getattr(error,'reason',None),ConnectionRefusedError):
            reason = 'connection_refused'
        elif isinstance(error,socket.gaierror) or isinstance(getattr(error,'reason',None),socket.gaierror):
            reason = 'dns_error'
        elif isinstance(error,OSError) and stage!='configuration':
            reason = 'network_error'
        report['steps'].append({'stage':stage,'ok':False,'seconds':elapsed,'reason':reason,'advice':advice})
        if not args.json:
            print(f'  FAIL ({elapsed:.3f}s): {reason}\n  {advice}',flush=True)
    finally:
        if stream: stream.close()
        if opener and headers.get('Mcp-Session-Id'):
            try:
                with opener.open(urllib.request.Request(url,headers=headers,method='DELETE'),timeout=min(args.timeout,15)): pass
            except (OSError,http.client.HTTPException):
                report['cleanup'] = 'not_confirmed'
                if not args.json: print('未确认诊断会话已清理；不输出凭据详情。',flush=True)
    report['seconds'] = round(time.monotonic()-started,3)
    if args.json:
        print(json.dumps(report,ensure_ascii=True),flush=True)
    else:
        print(('PASS' if report['ok'] else 'FAIL')+f': {report["seconds"]:.3f}s 总耗时。 '+
              '仅完成诊断客户端的只读检查；Gemini 授权、写入和整机重启恢复需分别验收。',flush=True)
    return 0 if report['ok'] else 1


if __name__=='__main__': sys.exit(main())
