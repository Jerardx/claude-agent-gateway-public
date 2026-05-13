"""Markdown → Telegram HTML conversion + safe chunking.

Telegram's ``parse_mode=HTML`` accepts a small tag set: ``<b> <i> <u> <s>
<code> <pre> <a> <tg-spoiler> <blockquote>``. Everything else is escaped.
Notably it does NOT support real HTML tables — every prior table-aware
renderer in the Telegram ecosystem flattens them to a ``<pre>`` block.

The public entry point is :func:`render_telegram_html`. The older name
:func:`markdown_to_html` is kept as a thin alias for backwards compatibility.

What this differs from the jarvis-telegram-gateway take:

* **Column alignment from the markdown separator.** ``|:---|---:|:---:|`` is
  parsed for left/right/center per column and applied via ``str.ljust``
  / ``rjust`` / ``center``. The jarvis renderer always left-aligned.
* **Header separator row** in the rendered ``<pre>`` block uses Unicode
  ``─`` glyphs sized to the visible column widths, so the header still
  reads as a header inside the monospaced block.
* **Multi-line blockquotes** are grouped: consecutive ``> `` lines collapse
  into one ``<blockquote>`` instead of separate quotes per line.
* **Spoilers** (``||text||``) and **strike** (``~~text~~``) are supported.
* **Heading levels survive**: H1/H2 keep a blank line above so visually
  they stand out even though Telegram renders them all as ``<b>``.
* **Placeholder sentinels are uniquely typed** (``\\x00CB``, ``\\x00TB``,
  ``\\x00IC``, ``\\x00BQ``) so a mismatched restore would be visible in
  logs as a leftover sentinel rather than corrupting output silently.

Callers that hit a Telegram parse error should retry with the raw text
(see :mod:`claude_agent.bot.sender`).
"""
from __future__ import annotations

import html
import re

TELEGRAM_LIMIT = 4096
SAFE_CHUNK = 4000  # leave headroom for surrounding tags

# Tags Telegram accepts under parse_mode=HTML. We keep them through escaping
# only when they appear via our own placeholder rendering — never trust raw
# agent output to contain valid HTML.
_TG_TAGS = ("b", "i", "u", "s", "code", "pre", "a", "tg-spoiler", "blockquote")

# ── Regexes ─────────────────────────────────────────────────────────────────

_FENCE_RE = re.compile(r"```(\w+)?\n([\s\S]*?)```", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
# Markdown tables: header line, separator (---:|:---), and 1+ body rows. All
# lines must start AND end with a pipe (after optional whitespace).
_TABLE_RE = re.compile(
    r"(?m)"
    r"^[ \t]*\|[^\n]+\|[ \t]*$\n"          # header
    r"^[ \t]*\|[ \t\-:|]+\|[ \t]*$\n"      # separator (only -, :, |, space)
    r"(?:^[ \t]*\|[^\n]+\|[ \t]*$\n?)+"    # body rows (each starts with `|`)
)
# Header lines: 1-6 `#` followed by space and text, anchored to line start.
_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$", re.MULTILINE)
# Blockquote: group of consecutive lines each starting with `>` (with optional
# space after). DOTALL not needed; we iterate line-by-line.
_BQ_BLOCK_RE = re.compile(r"(?m)(?:^[ \t]*>[ \t]?.*(?:\n|$))+")
# Inline markers. Order matters — bold (`**`) is greedier than italic (`*`),
# so we replace bold first. Spoiler / strike are two-char tokens to avoid
# clashing with `|` in tables (table extraction runs first anyway).
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_STRIKE_RE = re.compile(r"~~(.+?)~~", re.DOTALL)
_SPOILER_RE = re.compile(r"\|\|(.+?)\|\|", re.DOTALL)
_ITALIC_STAR_RE = re.compile(r"(?<!\w)\*([^*\n]+)\*(?!\w)")
_ITALIC_UND_RE = re.compile(r"(?<!\w)_([^_\n]+)_(?!\w)")
_LINK_RE = re.compile(r"\[([^\]\n]+?)\]\((https?://[^\s)]+)\)")


# ── Helpers ─────────────────────────────────────────────────────────────────


def _escape_text(text: str) -> str:
    """Plain HTML escape for free text inside a Telegram message."""
    return html.escape(text, quote=False)


def _escape_attr(text: str) -> str:
    """Stricter escape for HTML attribute values (URLs in ``href="..."``)."""
    return html.escape(text, quote=True)


def _parse_table_alignment(sep_line: str, num_cols: int) -> list[str]:
    """Read ``:---``, ``---:``, ``:---:`` markers from a table separator.

    Returns a list of length ``num_cols``: each item is ``"left"`` /
    ``"right"`` / ``"center"`` (defaults to ``"left"``).
    """
    cells = [c.strip() for c in sep_line.strip().strip("|").split("|")]
    out: list[str] = []
    for i in range(num_cols):
        cell = cells[i] if i < len(cells) else "---"
        starts = cell.startswith(":")
        ends = cell.endswith(":")
        if starts and ends:
            out.append("center")
        elif ends:
            out.append("right")
        else:
            out.append("left")
    return out


# Thresholds for the wide-table fallback. A markdown table renders as an
# aligned <pre> when both fit: monospace Telegram on mobile is ~40-50 cols
# wide, beyond that the table forces horizontal scroll and reads poorly.
# Cards render full-width with natural wrap and never overflow.
_TABLE_MAX_CELL_WIDTH = 25
_TABLE_MAX_TOTAL_WIDTH = 55


def _render_table(table_text: str) -> str:
    """Render a markdown table block, picking <pre> or cards by width.

    Narrow tables (every cell ≤ 25 chars AND total ≤ 55 chars) use the
    classic ``<pre>`` with column alignment + ``─`` rule under the header —
    looks like a spreadsheet, mobile-friendly when it fits.

    Wide tables (anything bigger) collapse into key:value cards separated
    by ``─`` rules. Header cells become bold labels; values wrap naturally
    because they're plain HTML, not monospaced — so a 300-char value no
    longer pushes columns off the screen.

    The body is HTML-escaped before the ``<pre>`` / inside card values.
    The whole result returns as a single placeholder string from
    :func:`render_telegram_html` so it bypasses second-pass escaping.
    """
    raw_lines = [ln for ln in table_text.strip().splitlines() if ln.strip()]
    if len(raw_lines) < 2:
        return f"<pre>{_escape_text(table_text.strip())}</pre>"

    # Row 0: header. Row 1: separator. Rest: body.
    header_cells = [c.strip() for c in raw_lines[0].strip().strip("|").split("|")]
    sep_line = raw_lines[1]
    body_rows = [
        [c.strip() for c in ln.strip().strip("|").split("|")]
        for ln in raw_lines[2:]
    ]

    num_cols = max(len(header_cells), *(len(r) for r in body_rows)) if body_rows else len(header_cells)
    alignments = _parse_table_alignment(sep_line, num_cols)

    # Compute widths (use cell text length — close enough for ASCII + cyrillic).
    widths = [0] * num_cols
    for row in [header_cells, *body_rows]:
        for i in range(num_cols):
            cell = row[i] if i < len(row) else ""
            if len(cell) > widths[i]:
                widths[i] = len(cell)

    # Decision point: stay monospaced or switch to cards?
    total_width = sum(widths) + 2 * max(num_cols - 1, 0)
    max_width = max(widths) if widths else 0
    if max_width > _TABLE_MAX_CELL_WIDTH or total_width > _TABLE_MAX_TOTAL_WIDTH:
        return _render_table_as_cards(header_cells, body_rows, num_cols)

    def _pad(cell: str, width: int, align: str) -> str:
        if align == "right":
            return cell.rjust(width)
        if align == "center":
            return cell.center(width)
        return cell.ljust(width)

    def _format_row(row: list[str]) -> str:
        parts = [
            _pad(row[i] if i < len(row) else "", widths[i], alignments[i])
            for i in range(num_cols)
        ]
        return "  ".join(parts).rstrip()

    rule = "  ".join("─" * widths[i] for i in range(num_cols)).rstrip()

    lines = [_format_row(header_cells), rule]
    lines.extend(_format_row(r) for r in body_rows)
    return f"<pre>{_escape_text(chr(10).join(lines))}</pre>"


def _render_cell_inline(text: str) -> str:
    """Minimal inline markdown for a card cell.

    Cells may contain ``**bold**``, ``*italic*``, inline ``\`code\```, and
    plain links. Full markdown (lists, headings, fenced blocks) doesn't
    belong inside one table cell — and a real cell rarely has that anyway,
    so we keep it narrow on purpose to avoid surprises.
    """
    s = _escape_text(text).strip()
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s, flags=re.DOTALL)
    s = re.sub(r"~~(.+?)~~", r"<s>\1</s>", s, flags=re.DOTALL)
    s = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", s)
    # `*italic*` — guarded so it doesn't trip over leftover ** from bold,
    # which was already replaced above.
    s = re.sub(r"(?<![\*\w])\*([^*\n]+)\*(?![\*\w])", r"<i>\1</i>", s)
    # Markdown links: [text](url) → <a href="url">text</a>.
    # URL is left as-is (already escaped); link text was escaped above.
    s = re.sub(
        r"\[([^\]\n]+?)\]\((https?://[^\s)]+)\)",
        lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>',
        s,
    )
    return s


def _render_table_as_cards(
    header_cells: list[str],
    body_rows: list[list[str]],
    num_cols: int,
) -> str:
    """Render a wide markdown table as a stack of key:value cards.

    Each body row becomes one card; the header supplies bold labels.
    Cards are separated by a horizontal rule made of ``─`` characters so
    the visual chunking survives long values. Output is plain HTML
    (``<b>``, ``<i>``, ``<code>``, ``<a>``) — not inside a ``<pre>`` —
    so Telegram wraps long values naturally instead of forcing horizontal
    scroll.

    Header-only tables (no body) degrade to a single card listing the
    labels — uncommon but cheap to handle.
    """
    rule = "─" * 20

    def _card(row: list[str]) -> str:
        lines: list[str] = []
        for i in range(num_cols):
            label = header_cells[i] if i < len(header_cells) else ""
            value = row[i] if i < len(row) else ""
            if not label and not value:
                continue
            label_html = _render_cell_inline(label)
            value_html = _render_cell_inline(value)
            if label_html and value_html:
                lines.append(f"<b>{label_html}:</b> {value_html}")
            elif label_html:
                lines.append(f"<b>{label_html}:</b>")
            elif value_html:
                lines.append(value_html)
        return "\n".join(lines)

    if not body_rows:
        return _card([""] * num_cols)

    cards = [_card(r) for r in body_rows]
    return f"\n{rule}\n".join(cards)


def _render_blockquote(block: str) -> str:
    """Render a consecutive ``> `` line group as a single ``<blockquote>``."""
    lines: list[str] = []
    for raw in block.splitlines():
        m = re.match(r"^[ \t]*>[ \t]?(.*)$", raw)
        lines.append(m.group(1) if m else raw)
    body = "\n".join(lines).strip("\n")
    return f"<blockquote>{_escape_text(body)}</blockquote>"


# ── Main renderer ───────────────────────────────────────────────────────────


def render_telegram_html(text: str) -> str:
    """Convert a markdown subset to Telegram-flavoured HTML.

    Pipeline:

    1. **Stash code blocks, tables, blockquotes, inline code** into
       typed placeholders. Their contents are rendered to safe HTML once
       up-front so subsequent passes never touch them.
    2. **HTML-escape** the remaining text (everything not inside a stash).
    3. Apply markdown transforms to the escaped text: headings, bold,
       strike, spoilers, italic, links.
    4. **Restore** placeholders.

    Order of stashing matters: code blocks first (they may contain pipes,
    asterisks, etc.), then tables (their ``|`` pipes would otherwise match
    spoiler regex), then inline code, then blockquotes.
    """
    if not text:
        return ""

    placeholders: dict[str, str] = {}

    def _stash(prefix: str, rendered: str) -> str:
        key = f"\x00{prefix}{len(placeholders)}\x00"
        placeholders[key] = rendered
        return key

    # 1a. Fenced code blocks
    def _on_fence(m: re.Match) -> str:
        lang = m.group(1) or ""
        body = _escape_text(m.group(2).rstrip("\n"))
        if lang:
            return _stash(
                "CB",
                f'<pre><code class="language-{_escape_attr(lang)}">{body}</code></pre>',
            )
        return _stash("CB", f"<pre>{body}</pre>")

    text = _FENCE_RE.sub(_on_fence, text)

    # 1b. Tables → aligned <pre>
    text = _TABLE_RE.sub(lambda m: _stash("TB", _render_table(m.group(0))), text)

    # 1c. Blockquotes (group consecutive `> ` lines)
    text = _BQ_BLOCK_RE.sub(lambda m: _stash("BQ", _render_blockquote(m.group(0))), text)

    # 1d. Inline code
    text = _INLINE_CODE_RE.sub(
        lambda m: _stash("IC", f"<code>{_escape_text(m.group(1))}</code>"),
        text,
    )

    # 2. Escape the remaining free text. Placeholder sentinels survive because
    # \x00 is not an HTML special char.
    text = _escape_text(text)

    # 3. Markdown transforms on escaped text.
    #    Headings: H1/H2 get a blank line above for visual breathing room
    #    so they still look like a header inside a Telegram message.
    def _on_heading(m: re.Match) -> str:
        level = len(m.group(1))
        body = m.group(2)
        prefix = "\n" if level <= 2 else ""
        return f"{prefix}<b>{body}</b>"

    text = _HEADING_RE.sub(_on_heading, text)
    text = _BOLD_RE.sub(r"<b>\1</b>", text)
    text = _STRIKE_RE.sub(r"<s>\1</s>", text)
    text = _SPOILER_RE.sub(r"<tg-spoiler>\1</tg-spoiler>", text)
    text = _ITALIC_STAR_RE.sub(r"<i>\1</i>", text)
    text = _ITALIC_UND_RE.sub(r"<i>\1</i>", text)
    # Links: text was already HTML-escaped in step 2. URL too — but the URL
    # we matched in the regex below sees the *escaped* URL, so `&amp;`
    # inside is already correct for an `href=""` value.
    text = _LINK_RE.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', text)

    # 4. Restore placeholders.
    for key, val in placeholders.items():
        text = text.replace(key, val)

    return text


# Backwards-compatible alias used by older callers (bot/sender.py imports
# this name). Keep until all callsites move to the new name.
def markdown_to_html(text: str) -> str:
    """Deprecated alias for :func:`render_telegram_html`."""
    return render_telegram_html(text)


# ── Chunking ────────────────────────────────────────────────────────────────


def chunk(text: str, limit: int = SAFE_CHUNK) -> list[str]:
    """Split text at paragraph/line boundaries so each chunk fits Telegram limit."""
    if len(text) <= limit:
        return [text]

    out: list[str] = []
    buf = ""
    for paragraph in text.split("\n\n"):
        candidate = f"{buf}\n\n{paragraph}" if buf else paragraph
        if len(candidate) <= limit:
            buf = candidate
            continue
        if buf:
            out.append(buf)
            buf = ""
        if len(paragraph) <= limit:
            buf = paragraph
            continue
        # paragraph itself too long: split by lines, then by chars
        for line in paragraph.split("\n"):
            if len(line) <= limit:
                if buf and len(buf) + 1 + len(line) <= limit:
                    buf += "\n" + line
                else:
                    if buf:
                        out.append(buf)
                    buf = line
            else:
                # hard split
                if buf:
                    out.append(buf)
                    buf = ""
                for i in range(0, len(line), limit):
                    out.append(line[i:i + limit])
    if buf:
        out.append(buf)
    return out
