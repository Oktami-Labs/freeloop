"""One human decision at a time; a choice of one, several, or a written answer."""
from __future__ import annotations

from typing import Any

NAME = 'ask_user'
Answer = str | list[str]


def tool(forms: bool) -> dict[str, Any]:
    fields: dict[str, Any] = {
        'question': {'type': 'string', 'maxLength': 240},
        'options': {'type': 'array', 'minItems': 2, 'maxItems': 4, 'items': {
            'type': 'object', 'additionalProperties': False, 'required': ['label'], 'properties': {
                'label': {'type': 'string', 'maxLength': 64}, 'description': {'type': 'string', 'maxLength': 160}}}},
        'recommended': {'type': 'string', 'description': 'Optional for single choice: the exact label you recommend.'},
    }
    if forms:
        fields['mode'] = {'type': 'string', 'enum': ['single', 'multi', 'text'], 'description':
                          'Default single. Give 2–4 options for single or multi; omit options for a written answer.'}
    return {'type': 'function', 'function': {
        'name': NAME, 'description': 'Ask the person for a decision needed to proceed. Call this alone. '
        'For choices, give distinct options with short trade-offs. They may also type their own answer.',
        'parameters': {'type': 'object', 'additionalProperties': False, 'properties': fields,
                       'required': ['question'] if forms else ['question', 'options']},
    }}


def _text(value: object, limit: int, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        raise ValueError(f'{field} needs non-empty, single-line printable text (max {limit} characters)')
    return value.strip()


def question(args: Any, *, forms: bool = True) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise ValueError('expected a question')
    title = _text(args.get('question'), 240, 'question')
    mode = args.get('mode', 'single')
    if mode not in ('single', 'multi', 'text') or (not forms and mode != 'single'):
        raise ValueError('unsupported question mode for this client')
    options = args.get('options', [])
    if mode == 'text':
        if options != [] or 'recommended' in args:
            raise ValueError('omit options and recommended for text mode')
    elif not isinstance(options, list) or not 2 <= len(options) <= 4:
        raise ValueError('give between 2 and 4 options')
    rows = []
    for opt in options:
        if not isinstance(opt, dict):
            raise ValueError('each option needs a label')
        row = {'label': _text(opt.get('label'), 64, 'label')}
        if 'description' in opt:
            row['description'] = _text(opt['description'], 160, 'description')
        rows.append(row)
    labels = [r['label'] for r in rows]
    if len(set(s.casefold() for s in labels)) != len(labels):
        raise ValueError('option labels must be distinct')
    rec = args.get('recommended')
    if rec is not None and (mode != 'single' or rec not in labels):
        raise ValueError('recommended must match a single-choice label')
    return {'question': title, 'mode': mode, 'options': rows, 'recommended': rec}


def answer(cmd: dict[str, Any], q: dict[str, Any]) -> Answer:
    labels = [r['label'] for r in q['options']]

    def label(index: Any) -> str:
        if type(index) is not int or not 0 <= index < len(labels):
            raise ValueError('not an option for this question')
        return labels[index]

    fields = cmd.keys() & {'text', 'option', 'options'}
    mode = q['mode']
    if mode == 'multi':
        indices = cmd.get('options', [])
        if 'option' in fields or not isinstance(indices, list) or len(indices) > len(labels):
            raise ValueError('supply option indices, with optional written text')
        selected = [label(i) for i in indices]
        if len(set(selected)) != len(selected):
            raise ValueError('duplicate choice')
        if 'text' in fields:
            selected.append(_text(cmd['text'], 2000, 'answer'))
        if not selected:
            raise ValueError('choose at least one option or type an answer')
        return selected
    if fields == {'text'}:
        return _text(cmd['text'], 2000, 'answer')
    if mode == 'single' and fields == {'option'}:
        return label(cmd['option'])
    raise ValueError('supply a written answer' if mode == 'text' else 'supply one option index or a written answer')
