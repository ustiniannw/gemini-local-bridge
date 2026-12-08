"""Incremental SSE framing shared by the proxy and read-only checker."""
import re


def events(response):
    pending = b''
    lines = []
    while chunk := response.read1(65536):
        pending += chunk
        start = 0
        for match in re.finditer(rb'\r\n|\r|\n', pending):
            # A CR at the read boundary may be followed by LF in the next read.
            if match.group() == b'\r' and match.end() == len(pending):
                break
            line = pending[start:match.start()]
            start = match.end()
            if line:
                lines.append(line)
            else:
                yield lines
                lines = []
        pending = pending[start:]
    if pending == b'\r' and lines:
        yield lines
    # SSE does not dispatch an unfinished event at EOF.


def data_value(lines):
    values = []
    for line in lines:
        field, _, value = line.partition(b':')
        if field == b'data':
            values.append(value[1:] if value.startswith(b' ') else value)
    return b'\n'.join(values)


def compatible_event(lines):
    lines = [line for line in lines if line.partition(b':')[0] != b'retry']
    if not data_value(lines):
        lines = [line for line in lines if line.partition(b':')[0] != b'data']
    return b'\n'.join(lines) + b'\n\n'
