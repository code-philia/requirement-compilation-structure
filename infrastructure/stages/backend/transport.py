"""Project one API definition into identical executable transport modules."""

import json
import re

from infrastructure.utils.files import save_text


SERVER = 'backend/src/api/transport.generated.ts'
CLIENT = 'frontend/src/api/transport.generated.ts'


def literal(value):
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'))


def ts_type(schema):
    if not isinstance(schema, dict):
        return 'unknown'
    for key in ('oneOf', 'anyOf'):
        variants = schema.get(key)
        if isinstance(variants, list) and variants:
            return '(' + ' | '.join(map(ts_type, variants)) + ')'
    if 'const' in schema and not isinstance(schema['const'], (list, dict)):
        return literal(schema['const'])
    values = schema.get('enum')
    if isinstance(values, list) and values and all(not isinstance(value, (list, dict)) for value in values):
        return '(' + ' | '.join(map(literal, values)) + ')'
    kind = schema.get('type')
    if isinstance(kind, list) and kind:
        return '(' + ' | '.join(ts_type({**schema, 'type': option}) for option in kind) + ')'
    if kind == 'object' or 'properties' in schema:
        properties = schema.get('properties', {})
        if not isinstance(properties, dict):
            return 'Record<string, unknown>'
        required = schema.get('required', [])
        required = required if isinstance(required, list) else []
        fields = [literal(name) + ('' if name in required else '?') + ': ' + ts_type(field)
            for name, field in properties.items()]
        if not fields:
            extra = schema.get('additionalProperties', True)
            return 'Record<string, ' + ('never' if extra is False else ts_type(extra)) + '>'
        if schema.get('additionalProperties') is True:
            fields.append('[key: string]: unknown')
        return '{ ' + '; '.join(fields) + ' }'
    if kind == 'array':
        return 'Array<' + ts_type(schema.get('items')) + '>'
    return {'integer':'number','number':'number','string':'string','boolean':'boolean','null':'null'}.get(kind, 'unknown') if isinstance(kind, str) else 'unknown'


def request_type(schema, path, method):
    fields = schema.get('properties', schema)
    if not isinstance(fields, dict):
        fields = {}
    fields = dict(fields)
    placeholders = re.findall(r':([A-Za-z_][A-Za-z_0-9]*)', path)
    if placeholders:
        params = fields.get('params', {})
        properties = params.get('properties', {}) if isinstance(params, dict) else {}
        properties = properties if isinstance(properties, dict) else {}
        fields['params'] = {'type': 'object',
            'properties': {name: properties.get(name, {'type': ['string', 'number']}) for name in placeholders},
            'required': placeholders}
    required = schema.get('required', [])
    required = required if isinstance(required, list) else []
    result = []
    for name in ('params', 'query', 'body', 'headers'):
        if name == 'body' and method in {'GET', 'HEAD'}:
            continue
        field = fields.get(name)
        if not isinstance(field, dict):
            continue
        mandatory = name in required or bool(field.get('required'))
        result.append(f"{name}{'' if mandatory else '?'}: {ts_type(field)}")
    return '{ ' + '; '.join(result) + ' }'


def response_type(schema):
    success = schema.get('success')
    if isinstance(success, dict) and ('body' in success or 'status' in success):
        status = success.get('status')
        status_type = str(status) if type(status) is int and 200 <= status < 300 else 'number'
        body_type = 'null' if status == 204 else ts_type(success.get('body'))
        return status_type, body_type
    return 'number', ts_type(schema)


def render(graph):
    descriptors, requests, responses, statuses = [], [], [], []
    for identity, record in sorted(graph['apis'].items()):
        key = literal(identity)
        signature = record['signature']
        descriptors.append(f'  [{key}]: {{ id: {key}, method: {literal(signature["method"])}, path: {literal(signature["path"])} }},')
        requests.append(f'  {key}: {request_type(record["input"], signature["path"], signature["method"])};')
        status, body = response_type(record['output'])
        responses.append(f'  {key}: {body};')
        statuses.append(f'  {key}: {status};')
    return '\n'.join(['export const endpoints = {', *descriptors, '} as const;',
        'export type ApiId = keyof typeof endpoints;',
        'export type Requests = {', *requests, '};',
        'export type Responses = {', *responses, '};',
        'export type SuccessStatuses = {', *statuses, '};', ''])


def sync_transport(output, graph, *, publish=False):
    content = render(graph)
    for relative in (SERVER, CLIENT) if publish else (SERVER,):
        path = output / relative
        if not path.is_file() or path.read_text(encoding='utf-8') != content:
            save_text(path, content)
