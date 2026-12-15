"""DeepSeek access through the OpenAI SDK, with safe configuration and errors.

Keys, prompts, dataset values and raw provider errors are never logged or
included in an exception message.
"""
import asyncio
from dataclasses import dataclass, field
import logging
import math
import os
from pathlib import Path

from dotenv import load_dotenv
import openai

ENV_FILE = Path(__file__).resolve().parents[1] / '.env'
DEFAULT_BASE_URL = 'https://api.deepseek.com'
DEFAULT_MODEL = 'deepseek-flash'

# The SDK's debug logging can include request bodies, so keep it off.
for _name in ('openai', 'httpx2', 'httpcore2'):
    logging.getLogger(_name).setLevel(logging.WARNING)


# The SDK would otherwise forward OPENAI_ORG_ID and OPENAI_PROJECT_ID to DeepSeek.
_NO_OPENAI_HEADERS = {'OpenAI-Organization': openai.Omit(), 'OpenAI-Project': openai.Omit()}


class AIError(Exception):
    """An AI failure that is safe to show to the user."""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


ERRORS = {
    'not_configured': (503, 'ai_not_configured', 'AI questions are not set up. Add a DeepSeek API key to backend/.env and restart the backend.'),
    'invalid_settings': (503, 'ai_not_configured', 'The AI settings in backend/.env are not valid. Check the timeout and output limit.'),
    'invalid_key': (502, 'ai_invalid_key', 'The AI service rejected the API key. Check the key in backend/.env.'),
    'balance': (503, 'ai_insufficient_balance', 'The AI service account has insufficient balance.'),
    'rate_limited': (429, 'ai_rate_limited', 'The AI service is receiving too many requests. Try again shortly.'),
    'timeout': (504, 'ai_timeout', 'The AI service took too long to answer. Try again or ask a simpler question.'),
    'connection': (502, 'ai_connection_failed', 'Could not connect to the AI service. Check the internet connection.'),
    'bad_request': (502, 'ai_bad_request', 'The AI service could not process the request. Check the configured model and base URL.'),
    'unavailable': (503, 'ai_unavailable', 'The AI service is temporarily unavailable. Try again shortly.'),
    'bad_response': (502, 'ai_bad_response', 'The AI service returned an empty or unreadable answer. Try again.'),
    'internal': (500, 'ai_internal_error', 'The question could not be answered because of an internal error.'),
}


def ai_error(name):
    return AIError(*ERRORS[name])


def load_environment():
    """Load backend/.env without overriding real environment variables."""
    load_dotenv(ENV_FILE, override=False, encoding='utf-8-sig')


@dataclass(frozen=True)
class AIConfig:
    api_key: str = field(repr=False)
    base_url: str
    model: str
    timeout: float
    max_output_tokens: int


def _setting(name, default=''):
    return (os.getenv(name) or '').strip() or default


def load_config():
    """Read the settings now, so the app starts normally without a key."""
    api_key = _setting('DEEPSEEK_API_KEY')
    if not api_key:
        raise ai_error('not_configured')
    if not api_key.isascii() or not api_key.isprintable() or ' ' in api_key:
        raise ai_error('invalid_key')
    try:
        timeout = float(_setting('DEEPSEEK_TIMEOUT_SECONDS', '45'))
        max_output_tokens = int(_setting('DEEPSEEK_MAX_OUTPUT_TOKENS', '1500'))
    except ValueError:
        raise ai_error('invalid_settings') from None
    if not math.isfinite(timeout) or timeout <= 0 or max_output_tokens <= 0:
        raise ai_error('invalid_settings')
    return AIConfig(api_key, _setting('DEEPSEEK_BASE_URL', DEFAULT_BASE_URL),
                    _setting('DEEPSEEK_MODEL', DEFAULT_MODEL), timeout, max_output_tokens)


def status():
    try:
        load_config()
        configured = True
    except AIError:
        configured = False
    return {'configured': configured, 'model': _setting('DEEPSEEK_MODEL', DEFAULT_MODEL)}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class Reply:
    content: str
    tool_calls: list
    finish_reason: str
    input_tokens: int
    output_tokens: int


def _http_client():
    """Use the SDK's own HTTP client; tests replace this with an offline one."""
    return None


async def _request(config, messages, tools, tool_choice, time_limit):
    async with openai.AsyncOpenAI(api_key=config.api_key, base_url=config.base_url, timeout=time_limit,
                                  max_retries=1, http_client=_http_client(),
                                  default_headers=_NO_OPENAI_HEADERS) as client:
        # The SDK timeout restarts whenever bytes arrive, so also enforce a total limit.
        return await asyncio.wait_for(client.chat.completions.create(
            model=config.model, messages=messages, tools=tools, tool_choice=tool_choice,
            temperature=0.1, max_tokens=config.max_output_tokens,
            extra_body={'thinking': {'type': 'disabled'}}), time_limit)


def _error_name(exc):
    if isinstance(exc, (TimeoutError, openai.APITimeoutError)):
        return 'timeout'
    if isinstance(exc, openai.APIConnectionError):
        return 'connection'
    if isinstance(exc, openai.APIStatusError):
        code = exc.status_code
        names = {401: 'invalid_key', 403: 'invalid_key', 402: 'balance', 408: 'timeout', 429: 'rate_limited'}
        return names.get(code, 'unavailable' if code >= 500 else 'bad_request')
    return 'bad_response' if isinstance(exc, (openai.APIError, ValueError)) else 'internal'


def _read(completion):
    """Check the parts of the provider response that the application relies on."""
    choice = completion.choices[0]
    if choice.finish_reason == 'insufficient_system_resource':  # DeepSeek-specific.
        raise ai_error('unavailable')
    calls = [ToolCall(call.id, call.function.name, call.function.arguments or '')
             for call in choice.message.tool_calls or []]
    content = choice.message.content or ''
    if not isinstance(content, str) or any(not isinstance(value, str) or not value
                                           for call in calls for value in (call.id, call.name)):
        raise ai_error('bad_response')
    usage = completion.usage
    return Reply(content, calls, choice.finish_reason,
                 (usage and usage.prompt_tokens) or 0, (usage and usage.completion_tokens) or 0)


def complete(config, messages, tools, tool_choice, time_left):
    """Make one model call in at most the configured timeout and the time left."""
    time_limit = min(config.timeout, time_left)
    if time_limit <= 0:
        raise ai_error('timeout')
    try:
        completion = asyncio.run(_request(config, messages, tools, tool_choice, time_limit))
    except Exception as exc:
        name = _error_name(exc)
    else:
        try:
            return _read(completion)
        except (AttributeError, IndexError, TypeError):
            name = 'bad_response'
    raise ai_error(name)  # Raised outside the handler so the provider error is not attached.
