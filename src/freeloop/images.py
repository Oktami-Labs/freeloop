"""Opt-in, separately billed OpenAI Images API tool; never reuse subscription credentials."""
from __future__ import annotations

import base64
import http.client
import json
from pathlib import Path
import tempfile
import urllib.error
import urllib.request

NAME = 'generate_image'
KEY_ENV = 'FREELOOP_IMAGE_API_KEY'
MODEL = 'gpt-image-2.5-flare'
ENDPOINT = 'https://api.openai.com/v1/images/generations'
TIMEOUT = 300
LIMIT = 32 * 1024 * 1024
TOOL = {'type': 'function', 'function': {
    'name': NAME,
    'description': 'Generate one PNG with the separately billed OpenAI Images API, only when the user requests '
                   'an image. Returns a saved local document link. Do not retry an uncertain call automatically.',
    'parameters': {'type': 'object', 'properties': {'prompt': {'type': 'string', 'minLength': 1}},
                   'required': ['prompt'], 'additionalProperties': False}}}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # never forward the API key elsewhere


def generate(args: dict, key: str, directory: Path) -> tuple[str, bool]:
    prompt = args.get('prompt')
    if set(args) != {'prompt'} or not isinstance(prompt, str) or not prompt.strip():
        return 'generate_image expects a non-empty prompt string.', True
    req = urllib.request.Request(ENDPOINT, headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'},
                                 data=json.dumps({'model': MODEL, 'prompt': prompt, 'n': 1,
                                                  'output_format': 'png'}).encode())
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=TIMEOUT) as response:
            raw = response.read(LIMIT + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        return f'OpenAI Images returned HTTP {exc.code}; check API access, credits, and prompt. No image saved.', True
    except (OSError, http.client.HTTPException):
        return 'OpenAI Images connection failed. The request may have been billed; do not retry automatically.', True
    if len(raw) > LIMIT:
        return 'Image response exceeded the size limit; no image saved.', True
    try:
        png = base64.b64decode(json.loads(raw)['data'][0]['b64_json'], validate=True)
        if not png.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('not PNG')
    except (IndexError, KeyError, ValueError, TypeError):
        return 'OpenAI Images did not return a valid base64 PNG; no image saved.', True
    with tempfile.NamedTemporaryFile(dir=directory, prefix='image-', suffix='.png', delete=False) as f:
        path = Path(f.name)
        try:
            f.write(png)
            f.flush()
        except OSError:
            path.unlink(missing_ok=True)
            raise
    return f'Generated with {MODEL} (separate API billing). [Open image]({path.resolve().as_uri()})', False
