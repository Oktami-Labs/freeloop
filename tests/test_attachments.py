import os
import pytest
from freeloop import attachments


@pytest.mark.parametrize('problem', ['missing', 'wrong header', 'too large', 'symlink', 'directory', 'fifo', 'svg'])
def test_path_survives_without_sending_bytes(tmp_path, problem):
    p = tmp_path / ('test.svg' if problem == 'svg' else 'test.png')
    if problem == 'wrong header':
        p.write_text('private, not a PNG')
    elif problem == 'too large':
        with p.open('wb') as f:
            f.truncate(attachments.MAX_BYTES + 1)
    elif problem == 'symlink':
        p.symlink_to(tmp_path / 'elsewhere')
    elif problem == 'directory':
        p.mkdir()
    elif problem == 'fifo':
        if not hasattr(os, 'mkfifo'):
            pytest.skip('no fifos')
        os.mkfifo(p)
    content, caption, n, warnings = attachments.prepare('go', [{'path': str(p)}], tmp_path, True)
    assert n == 0 and str(p) in caption == content and 'path only' in warnings[0]


def test_text_only_does_not_read_file(tmp_path, monkeypatch):
    monkeypatch.setattr(attachments, '_file', lambda _: pytest.fail('must not read any file'))
    content, _, n, _ = attachments.prepare('see', [{'path': str(tmp_path / 'a.png')}], tmp_path, False)
    assert str(tmp_path / 'a.png') in content and n == 0


@pytest.mark.parametrize('images', [[{'path': 'https://other.invalid/cat.png'}], [{'data': '***'}],
                                    [{'path': '//host/share/pic.png'}], [{'path': '@relative.png'}],
                                    [{'path': '/tmp/a.png'}] * 5, [{'data': 'A' * 6_000_000}]])
def test_bad_attachment_rejected_before_delivery(tmp_path, images):
    with pytest.raises(ValueError):
        attachments.prepare('go', images, tmp_path, True)
    assert not list(tmp_path.iterdir())
