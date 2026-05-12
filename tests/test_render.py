from __future__ import annotations

from claude_agent.bot.render import chunk, markdown_to_html


def test_plain_text_escaped():
    assert markdown_to_html("a < b & c > d") == "a &lt; b &amp; c &gt; d"


def test_bold():
    assert markdown_to_html("**bold**") == "<b>bold</b>"


def test_italic_star_and_underscore():
    assert markdown_to_html("*it*") == "<i>it</i>"
    assert markdown_to_html("_it_") == "<i>it</i>"


def test_inline_code_escapes_inside():
    assert markdown_to_html("`<x>`") == "<code>&lt;x&gt;</code>"


def test_link():
    out = markdown_to_html("see [here](https://example.com)")
    assert out == 'see <a href="https://example.com">here</a>'


def test_fenced_code_block_with_lang():
    src = "```python\nprint('hi')\n```"
    out = markdown_to_html(src)
    assert out.startswith('<pre><code class="language-python">')
    assert "print(&#x27;hi&#x27;)" in out or "print('hi')" in out
    assert out.endswith("</code></pre>")


def test_fenced_code_block_no_lang():
    src = "```\nplain code\n```"
    out = markdown_to_html(src)
    assert out == "<pre>plain code\n</pre>"


def test_chunk_short_unchanged():
    assert chunk("hello") == ["hello"]


def test_chunk_splits_at_paragraph():
    text = ("a" * 100 + "\n\n" + "b" * 100 + "\n\n" + "c" * 100)
    parts = chunk(text, limit=120)
    assert len(parts) >= 2
    for p in parts:
        assert len(p) <= 120


def test_chunk_hard_split_long_line():
    text = "x" * 1000
    parts = chunk(text, limit=300)
    assert all(len(p) <= 300 for p in parts)
    assert "".join(parts) == text
