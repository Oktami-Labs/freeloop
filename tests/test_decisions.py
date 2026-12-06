import pytest
from freeloop import decisions


@pytest.mark.parametrize('bad', [
    {'mode': 'maybe'}, {'mode': 'text', 'options': [{'label': 'A'}]},
    {'mode': 'single'}, {'mode': 'multi', 'options': [{'label': 'A'}]},
    {'mode': 'multi', 'options': [{'label': 'A'}, {'label': 'a'}]},
    {'mode': 'multi', 'options': [{'label': 'A'}, {'label': 'B'}], 'recommended': 'A'},
])
def test_invalid_form_rejected_before_display(bad):
    with pytest.raises(ValueError):
        decisions.question({'question': 'Which?', **bad})


def test_multi_can_have_only_checks_or_only_written_text():
    q = decisions.question({'mode': 'multi', 'question': 'Which?', 'options': [{'label': 'A'}, {'label': 'B'}]})
    assert decisions.answer({'options': [1]}, q) == ['B']
    assert decisions.answer({'text': 'Neither'}, q) == ['Neither']
