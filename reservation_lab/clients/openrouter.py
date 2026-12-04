"""Real OpenRouter tool-calling adapter using only the Python standard library.

Set OPENROUTER_API_KEY locally and select a tool-capable model with the single
OPENROUTER_MODEL line. Requests use Chat Completions, while application code
continues to execute local tools and enforce booking constraints.
No credentials means an explicit unconfigured agent, never a scripted fallback.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..agent import TOOL_SCHEMAS
from ..prompting import DIRECTIVE, PROMPT_VERSION

ENDPOINT = 'https://openrouter.ai/api/v1/chat/completions'
DEFAULT_MODEL = 'openai/gpt-4.1-mini'
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
TOOL_DEFINITIONS = {tool['name']:tool for tool in TOOL_SCHEMAS}


def _reject_nonfinite(value):
    raise ValueError('Non-finite JSON value')


def _finite_json_loads(raw):
    value = json.loads(raw, parse_constant=_reject_nonfinite)
    # Numeric exponents such as 1e999 become infinity without parse_constant
    # being called. Validate the entire decoded tree before it can be persisted.
    json.dumps(value, allow_nan=False)
    return value


class _NoRedirect(HTTPRedirectHandler):
    # An API redirect must not forward the bearer credential to another origin.
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class OpenRouterModel:
    """Call the configured model over HTTPS, without automatic request retries.

    Args:
        model: Optional OpenRouter model slug. Overrides OPENROUTER_MODEL;
            defaults to openai/gpt-4.1-mini. Select a model supporting tools.

    OPENROUTER_API_KEY is required. It is sent only in the authorization header,
    never in persisted configuration or error text. Each request times out after
    45 seconds; response bodies are limited to 2 MiB. Assistant tool calls and
    provider reasoning metadata are preserved verbatim for subsequent turns.
    Tool execution remains serial in the application; no provider-specific
    parallel_tool_calls option is required for routing. Each response must choose
    one of the registered tools, including read-only prompt navigation and
    explicit completion. Stage instructions arrive as normal open_prompt tool
    results; the adapter never classifies events or selects a stage.
    """
    def __init__(self, model=None):
        token = os.environ.get('OPENROUTER_API_KEY', '').strip()
        if not token:
            raise ValueError('OPENROUTER_API_KEY is required for real agent runs')
        if any(ord(character) < 33 or ord(character) == 127 for character in token):
            raise ValueError('OPENROUTER_API_KEY must be a single token')
        selected = model if model is not None else os.environ.get('OPENROUTER_MODEL', DEFAULT_MODEL)
        if not isinstance(selected, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}', selected):
            raise ValueError('OPENROUTER_MODEL must be a model slug such as openai/gpt-4.1-mini')
        self.model = selected
        self._token = token
        self._opener = build_opener(_NoRedirect())
        self.configuration = {'kind': 'real_model', 'provider': 'openrouter',
            'model': self.model, 'api_endpoint': ENDPOINT, 'prompt_version': PROMPT_VERSION,
            'entry_prompt_sha256': hashlib.sha256(DIRECTIVE.encode()).hexdigest(),
            'application_tool_execution': 'serial', 'tool_choice': 'required',
            'max_tokens': 1800, 'timeout_seconds': 45}

    def respond(self, context: dict, history: list[dict], tools: list[dict]) -> dict:
        """Return requested calls, text, continuation output and available usage.

        Malformed JSON arguments are passed as None to the application tool
        validator and consume the usual durable budget. Transport/provider error
        bodies are intentionally excluded from exceptions and persistent traces.
        ``tools`` is a nonempty list of distinct canonical tool definitions.
        The runtime may expose only navigation initially and add documented tools
        after the model opens prompts. Prior assistant calls and tool results
        remain in history even when a later request exposes a different subset.
        """
        if not isinstance(tools,list) or not tools:
            raise ValueError('OpenRouter requires a nonempty subset of canonical tools')
        names=[]
        for tool in tools:
            name=tool.get('name') if isinstance(tool,dict) else None
            if (not isinstance(name,str) or name not in TOOL_DEFINITIONS
                    or tool!=TOOL_DEFINITIONS[name] or name in names):
                raise ValueError('OpenRouter tools must be distinct canonical definitions')
            names.append(name)
        messages = [{'role': 'system', 'content': DIRECTIVE},
                    {'role': 'user', 'content': json.dumps(context, sort_keys=True)}]
        for entry in history:
            if entry.get('type') == 'model':
                for output in entry.get('output', []):
                    if not isinstance(output, dict) or output.get('role') != 'assistant':
                        raise RuntimeError('Model history uses another API format; resume with a fresh episode')
                    messages.append(output)
            elif entry.get('type') == 'tool':
                messages.append({'role': 'tool', 'tool_call_id': entry['call_id'],
                                 'content': json.dumps(entry['result'], sort_keys=True)})
        functions = [{'type': 'function', 'function': {key: tool[key]
            for key in ('name', 'description', 'parameters', 'strict') if key in tool}}
            for tool in tools]
        payload = {'model': self.model, 'messages': messages, 'tools': functions,
                   'tool_choice': 'required', 'max_tokens': 1800,
                   'provider': {'require_parameters': True}}
        request = Request(ENDPOINT, data=json.dumps(payload, allow_nan=False).encode(),
            headers={'Authorization': 'Bearer ' + self._token,
                     'Content-Type': 'application/json', 'Accept': 'application/json'}, method='POST')
        try:
            with self._opener.open(request, timeout=45) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            code = error.code
            error.close()
            raise RuntimeError(f'OpenRouter request failed (HTTP {code}); check the token, model and account limits') from None
        except (URLError, OSError, TimeoutError):
            raise RuntimeError('OpenRouter connection failed or timed out; this episode can be resumed') from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RuntimeError('OpenRouter response exceeded the 2 MiB limit')
        try:
            data = _finite_json_loads(raw)
            if not isinstance(data, dict) or data.get('error'):
                raise ValueError('Provider error')
            message = data['choices'][0]['message']
            if not isinstance(message, dict) or message.get('role') != 'assistant':
                raise ValueError('Invalid assistant message')
            tool_calls = message.get('tool_calls') or []
            if not isinstance(tool_calls, list):
                raise ValueError('Invalid tool calls')
            calls = []
            for call in tool_calls:
                function = call['function']
                if call.get('type') != 'function' or not isinstance(call['id'], str) or not call['id'] or not isinstance(function['name'], str):
                    raise ValueError('Invalid function call')
                try:
                    arguments = _finite_json_loads(function['arguments'])
                except (ValueError, TypeError):
                    arguments = None
                calls.append({'id': call['id'], 'name': function['name'], 'arguments': arguments})
            content = message.get('content')
            if content is not None and not isinstance(content, str):
                raise ValueError('Invalid assistant content')
            # Replay original reasoning metadata, including encrypted reasoning,
            # and tool_calls without rewriting their IDs or argument strings.
            assistant = {key: message[key] for key in
                ('role', 'content', 'tool_calls', 'reasoning', 'reasoning_details') if key in message}
            usage = data.get('usage')
            if usage is not None and not isinstance(usage, dict):
                raise ValueError('Invalid usage')
        except (ValueError, TypeError, KeyError, IndexError):
            raise RuntimeError('OpenRouter returned an invalid model response') from None
        if isinstance(data.get('model'), str):
            self.configuration['resolved_model'] = data['model']
        return {'calls': calls, 'text': content or '', 'output': [assistant],
                'usage': usage, 'response_id': data.get('id')}


def configured_model(scripted=False, model=None):
    """Choose explicit offline software mode or a configured real OpenRouter model.

    ``scripted=True`` is opt-in only. Without OPENROUTER_API_KEY this returns
    None, allowing the worker to persist a recoverable model_unconfigured state.
    """
    if scripted:
        from ..scripted import ScriptedModel
        return ScriptedModel()
    if not os.environ.get('OPENROUTER_API_KEY', '').strip():
        return None
    return OpenRouterModel(model=model)
