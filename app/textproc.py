"""Turn pasted text or uploads (.txt/.md/.html/.mht) into speakable prose."""

import email
import email.policy
import re
from html.parser import HTMLParser

import markdown

# Tags whose entire content should not be narrated.
_SKIP_TAGS = {"script", "style", "pre", "code"}
# Tags that end a spoken "sentence" (headings, paragraphs, list items...).
_BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote",
               "td", "th", "tr", "div", "br", "hr"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip_depth:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def markdown_to_speakable(md_text: str) -> str:
    """Render markdown to HTML, then extract narration text.

    Code blocks are dropped (nobody wants code read aloud character by
    character); link anchor text and heading text are kept.
    """
    html = markdown.markdown(md_text, extensions=["fenced_code", "tables"])
    extractor = _TextExtractor()
    extractor.feed(html)
    return normalize_text(extractor.text())


def normalize_text(text: str) -> str:
    """Whitespace cleanup and punctuation fixes for smoother narration."""
    text = text.replace(" ", " ")
    # Ensure block boundaries (e.g. headings) end with sentence punctuation
    # so the TTS model pauses instead of running lines together.
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line[-1] not in ".!?;:,…":
            line += "."
        lines.append(line)
    text = " ".join(lines)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def prepare(raw: str, filename: str | None = None) -> str:
    """Entry point: pick markdown vs plain handling based on filename."""
    if filename and filename.lower().endswith((".md", ".markdown")):
        return markdown_to_speakable(raw)
    return normalize_text(raw)


# -- web pages (.html and .mht/.mhtml single-file archives) ------------------

# Page chrome that should never be narrated (on top of _SKIP_TAGS).
_PAGE_SKIP_TAGS = _SKIP_TAGS | {
    "noscript", "svg", "iframe", "form", "button", "select", "option",
    "label", "nav", "header", "footer", "aside", "template", "figcaption",
}
# If the page marks its main content, narrate only that.
_MAIN_TAGS = {"article", "main"}


class _PageExtractor(HTMLParser):
    """Extract readable text from a full web page.

    Collects body text and, in parallel, text inside <article>/<main> (or
    role="main"); if the page marks a substantial main region, only that is
    used, which drops sidebars and comment sections _PAGE_SKIP_TAGS misses.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[tuple[str, bool]] = []  # (text, inside_main)
        self.title_parts: list[str] = []
        self._skip_depth = 0
        self._main_depth = 0
        self._in_title = False

    def _is_main(self, tag, attrs) -> bool:
        return tag in _MAIN_TAGS or dict(attrs).get("role") == "main"

    def handle_starttag(self, tag, attrs):
        if tag in _PAGE_SKIP_TAGS:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True
        if self._is_main(tag, attrs):
            self._main_depth += 1

    def handle_endtag(self, tag):
        if tag in _PAGE_SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag == "title":
            self._in_title = False
        elif tag in _BLOCK_TAGS:
            self.parts.append(("\n", self._main_depth > 0))
        # Closing tags carry no attrs; a role="main" div decrements here too,
        # which is safe: extra decrements only widen scope back to the body.
        if tag in _MAIN_TAGS:
            self._main_depth = max(0, self._main_depth - 1)

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)
        elif not self._skip_depth:
            self.parts.append((data, self._main_depth > 0))

    def result(self) -> tuple[str, str | None]:
        main = "".join(t for t, in_main in self.parts if in_main)
        body = "".join(t for t, _ in self.parts)
        # Trust a marked main region only if it holds real content.
        text = main if len(main.strip()) >= 200 else body
        title = " ".join("".join(self.title_parts).split()) or None
        return text, title


def html_to_speakable(html: str) -> tuple[str, str | None]:
    """Extract (narration_text, page_title) from a full HTML document."""
    extractor = _PageExtractor()
    extractor.feed(html)
    text, title = extractor.result()
    return normalize_text(text), title


def mht_to_html(raw: bytes) -> str:
    """Pull the HTML document out of an MHTML/.mht single-file web archive.

    MHT is MIME multipart (the email wire format): the stdlib parser handles
    the part boundaries, content-transfer-encoding, and charsets.
    """
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            return part.get_content()
    raise ValueError("No HTML document found in this .mht file")


def prepare_upload(raw: bytes, filename: str | None) -> tuple[str, str | None]:
    """Turn an uploaded file into (speakable_text, document_title_or_None).

    Raises ValueError with a user-facing message on undecodable input.
    """
    name = (filename or "").lower()
    if name.endswith((".mht", ".mhtml")):
        return html_to_speakable(mht_to_html(raw))
    if name.endswith((".html", ".htm")):
        return html_to_speakable(_decode_html(raw))
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("File must be UTF-8 text or markdown")
    return prepare(content, filename), None


def _decode_html(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    m = re.search(rb'charset=["\']?([\w-]+)', raw[:2048])
    if m:
        try:
            return raw.decode(m.group(1).decode("ascii", "ignore"))
        except (UnicodeDecodeError, LookupError):
            pass
    return raw.decode("latin-1", errors="replace")


_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+")


# The first chunks are kept short so the first audio part is ready (and
# playing) within seconds; later chunks grow to the full size for efficiency.
_CHUNK_RAMP = (150, 275)


def chunk_text(text: str, max_chars: int = 400) -> list[str]:
    """Split text on sentence boundaries into chunks of ~max_chars.

    A single sentence longer than max_chars is further split on commas or
    spaces so no chunk overwhelms the model.
    """
    chunks: list[str] = []
    current = ""

    def limit() -> int:
        return min(_CHUNK_RAMP[len(chunks)] if len(chunks) < len(_CHUNK_RAMP)
                   else max_chars, max_chars)

    for sentence in _SENTENCE_RE.split(text):
        for piece in _split_long(sentence, max_chars):
            if current and len(current) + len(piece) + 1 > limit():
                chunks.append(current)
                current = piece
            else:
                current = f"{current} {piece}".strip()
    if current:
        chunks.append(current)
    return chunks


def _split_long(sentence: str, max_chars: int) -> list[str]:
    if len(sentence) <= max_chars:
        return [sentence]
    parts: list[str] = []
    current = ""
    for word in re.split(r"(?<=,)\s+|\s+", sentence):
        if current and len(current) + len(word) + 1 > max_chars:
            parts.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        parts.append(current)
    return parts


def split_sentences(text: str) -> list[str]:
    """Split a chunk into sentence cues, on the same boundaries chunk_text
    uses. Lives server-side only: the lookbehind regex needs iOS 16.4+ in JS.
    """
    return [s for s in _SENTENCE_RE.split(text) if s.strip()]


def default_title(text: str, max_words: int = 8) -> str:
    words = text.split()
    title = " ".join(words[:max_words]).rstrip(".,;:!?")
    return title + ("…" if len(words) > max_words else "")
