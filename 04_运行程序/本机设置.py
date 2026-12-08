"""Read local configuration at the file boundary; never print credentials."""
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent


def load_config():
    config = json.loads((ROOT / '02_配置文件/本机配置.json').read_text(encoding='utf-8-sig'))
    if not isinstance(config, dict):
        raise ValueError('Local configuration must be a JSON object.')
    for key in ('bridge_port', 'proxy_port'):
        if type(config.get(key)) is not int or not 1 <= config[key] <= 65535:
            raise ValueError(f'{key} must be an integer between 1 and 65535.')
    if config['bridge_port'] == config['proxy_port']:
        raise ValueError('Bridge and proxy must use different ports.')
    if config.get('tunnel_mode', 'cloudflare') not in ('cloudflare', 'external'):
        raise ValueError('tunnel_mode must be cloudflare or external.')
    for key in ('python_exe', 'bridge_exe', 'cloudflared_exe'):
        if key in config and not isinstance(config[key], str):
            raise ValueError(f'{key} must be a string.')
    return config


def load_endpoint():
    endpoint = (ROOT / '02_配置文件/Gemini连接地址.txt').read_text(encoding='utf-8-sig').strip()
    parsed = urlsplit(endpoint)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment
            or re.search(r'[\s\x00-\x1f\x7f\\]', endpoint)
            or not re.fullmatch(r'/gemini-mcp/[^/%]+', parsed.path)):
        raise ValueError('Save the complete HTTPS Gemini-specific URL copied from Bridge in 02_配置文件/Gemini连接地址.txt.')
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError('The HTTPS URL port is invalid.')
    return endpoint, parsed


def load_settings():
    config = load_config()
    endpoint, parsed = load_endpoint()
    return config, endpoint, parsed


def inspect_status():
    """Report safe states, never values, using the same startup validators."""
    result = {}
    for label, filename, loader in (
        ('config', '本机配置.json', load_config),
        ('url', 'Gemini连接地址.txt', load_endpoint),
        ('token', '隧道密钥.txt', None),
    ):
        try:
            text = (ROOT / '02_配置文件' / filename).read_text(encoding='utf-8-sig').strip()
            if not text:
                result[label] = 'empty'
            elif loader:
                value = loader()
                result[label] = 'valid'
                if label == 'config':
                    result.update(bridge_port=value['bridge_port'], proxy_port=value['proxy_port'],
                                  tunnel_mode=value.get('tunnel_mode', 'cloudflare'))
            else:
                # Nonempty is not proof of issuer validity or authentication.
                result[label] = 'invalid' if any(char.isspace() for char in text) else 'present'
        except FileNotFoundError:
            result[label] = 'missing'
        except (ValueError, UnicodeError):
            result[label] = 'invalid'
        except OSError:
            result[label] = 'unreadable'
    if result.get('tunnel_mode') == 'external':
        result['token'] = 'not_needed'
    return result


if __name__ == '__main__':
    if sys.argv[1:] == ['--status']:
        print(json.dumps(inspect_status()))
        raise SystemExit(0)
    try:
        load_settings()
    except (OSError, ValueError):
        raise SystemExit('Invalid or missing local configuration / Gemini URL. See 02_配置文件/配置填写说明.md; credential values are omitted.')
    print('Configuration and Gemini URL format: OK (credentials omitted).')
