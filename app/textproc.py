"""Turn pasted text or uploads (.txt/.md/.html/.mht/.pdf) into speakable prose."""

import codecs
import email
import email.policy
import os
import re
from collections import Counter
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


# Invisible or unspeakable characters, dropped outright. U+FFFD leads the
# list: a bad decode upstream leaves those behind, and they reach the
# transcript as diamond question marks.
_DROP = (
    "�"                                  # replacement character
    "​‌‍⁠﻿"          # zero-width, BOM
    "­͏᠎"                      # soft hyphen, joiners
)
# Every exotic space collapses to a plain one.
_SPACES = (
    "        "
    "       　"
)
# Typography the narrator handles more reliably as ASCII.
_PUNCT = {
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"',
    "′": "'", "″": '"', "«": '"', "»": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-",
    "—": "-", "―": "-", "•": "-", "·": "-",
}
# Typographic ligatures, common in PDF text; espeak reads them unreliably.
_LIGATURES = {
    "ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi",
    "ﬄ": "ffl", "ﬅ": "ft", "ﬆ": "st",
}

_TRANSLATE = {ord(c): None for c in _DROP}
_TRANSLATE.update({ord(c): " " for c in _SPACES})
_TRANSLATE.update({ord(k): v for k, v in _PUNCT.items()})
_TRANSLATE.update({ord(k): v for k, v in _LIGATURES.items()})

# Control characters (tab/newline survive), then emoji, dingbats and arrows:
# espeak either reads their names aloud ("grinning face") or stumbles.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SYMBOL_RE = re.compile(
    "[\U0001f000-\U0001faff←-⇿☀-➿"
    "⬀-⯿︎️]"
)


def clean_characters(text: str) -> str:
    """Drop or fold characters that shouldn't reach the voice or transcript."""
    text = text.translate(_TRANSLATE)
    text = _CONTROL_RE.sub("", text)
    return _SYMBOL_RE.sub("", text)


def normalize_text(text: str) -> str:
    """Whitespace cleanup and punctuation fixes for smoother narration."""
    text = clean_characters(text)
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
    the part boundaries and content-transfer-encoding. Decoding is ours,
    though — Chrome omits the charset on the part, and get_content() would
    then assume ASCII and replace every accent and curly quote with U+FFFD.
    """
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            return decode_html(part.get_payload(decode=True) or b"",
                               part.get_content_charset())
    raise ValueError("No HTML document found in this .mht file")


# -- PDF documents -----------------------------------------------------------

# A block that is nothing but a page number: "3", "Page 3 of 12", "4/10".
_PAGE_NUM_RE = re.compile(r"(?:page\s*)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?", re.I)
# Fraction of the page height treated as the header/footer band.
_EDGE_FRAC = 0.12
# Stop pulling pages well past the request cap; no point extracting a book
# the endpoint will reject anyway (double MAX_TEXT_CHARS, same env override).
_MAX_PDF_CHARS = 2 * int(os.environ.get("MAX_TEXT_CHARS", "200000"))
# A paragraph ending in one of these is complete; anything else may continue
# in the next block (page or column break mid-sentence).
_PARA_END = ".!?…:;\"'"


def _pdf_signature(text: str) -> str:
    """Fold a block for repeat detection: 'Page 3 of 12' == 'Page 4 of 12'."""
    return re.sub(r"\d+", "#", " ".join(text.split()).lower())


def _reflow_block(text: str) -> str:
    """Collapse one PDF text block into a single flat paragraph."""
    # An already-hyphenated compound broken at the line end keeps its hyphen
    # ("state-of-the-\nart"); a plain word wrapped with a hyphen resumes
    # lowercase and rejoins seamlessly ("under-\nstanding").
    text = re.sub(r"(-\w+)-\n(?=[a-z])", r"\1-", text)
    text = re.sub(r"(\w)-\n(?=[a-z])", r"\1", text)
    # Anything else broken at a line-end hyphen keeps the hyphen.
    text = text.replace("-\n", "-")
    return " ".join(text.split())


def pdf_to_speakable(raw: bytes) -> tuple[str, str | None]:
    """Extract (narration_text, doc_title_or_None) from a PDF.

    PDFs are laid out for the eye: text arrives as visual lines and blocks,
    but normalize_text() treats every line as a sentence boundary — which
    becomes a pause in the audio and a cue in the transcript. So the work
    here is reshaping layout into prose, one paragraph per line: repeated
    headers/footers and page numbers dropped, wrapped lines rejoined,
    hyphenation repaired, paragraphs merged across page breaks.
    """
    import pymupdf  # imported lazily to keep startup lean

    try:
        doc = pymupdf.open(stream=raw, filetype="pdf")
    except Exception:
        raise ValueError("Not a readable PDF file")
    with doc:
        if doc.needs_pass:
            raise ValueError("Password-protected PDFs aren't supported")
        flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_PRESERVE_LIGATURES
        pages: list[list[tuple[str, bool]]] = []  # per page: (text, in_edge_band)
        total = 0
        for page in doc:
            height = page.rect.height or 1.0
            blocks = []
            for x0, y0, x1, y1, text, _num, btype in page.get_text(
                    "blocks", flags=flags, sort=True):
                if btype != 0 or not text.strip():
                    continue
                edge = y0 < _EDGE_FRAC * height or y1 > (1 - _EDGE_FRAC) * height
                blocks.append((text, edge))
                total += len(text)
            pages.append(blocks)
            if total > _MAX_PDF_CHARS:
                break

        # Running headers/footers: short edge-band blocks whose digit-folded
        # text recurs on many pages.
        repeats = Counter()
        if len(pages) >= 3:
            for blocks in pages:
                repeats.update({_pdf_signature(t) for t, edge in blocks
                                if edge and len(t.strip()) < 120})
        threshold = max(3, len(pages) // 2)

        paragraphs: list[str] = []
        for blocks in pages:
            for text, edge in blocks:
                if _PAGE_NUM_RE.fullmatch(" ".join(text.split())):
                    continue
                if (edge and len(text.strip()) < 120
                        and repeats[_pdf_signature(text)] >= threshold):
                    continue
                para = _reflow_block(text)
                if not para:
                    continue
                # An unfinished paragraph followed by a lowercase start is one
                # paragraph split by a page or column break.
                if (paragraphs and paragraphs[-1][-1] not in _PARA_END
                        and para[:1].islower()):
                    if paragraphs[-1].endswith("-"):
                        paragraphs[-1] = paragraphs[-1][:-1] + para
                    else:
                        paragraphs[-1] += " " + para
                else:
                    paragraphs.append(para)

        title = ((doc.metadata or {}).get("title") or "").strip()
        if (not title
                or re.search(r"\.(pdf|docx?|indd|qxd)$", title, re.I)
                or title.lower().startswith(("microsoft word", "untitled"))):
            title = None

    text = normalize_text("\n".join(paragraphs))
    if len(re.sub(r"[\W_]", "", text)) < 40:
        raise ValueError(
            "No readable text found — this looks like a scanned or image-only PDF")
    return text, title


def prepare_upload(raw: bytes, filename: str | None) -> tuple[str, str | None]:
    """Turn an uploaded file into (speakable_text, document_title_or_None).

    Raises ValueError with a user-facing message on undecodable input.
    """
    name = (filename or "").lower()
    if name.endswith(".pdf") or raw[:5] == b"%PDF-":
        return pdf_to_speakable(raw)
    if name.endswith((".mht", ".mhtml")):
        return html_to_speakable(mht_to_html(raw))
    if name.endswith((".html", ".htm")):
        return html_to_speakable(decode_html(raw))
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("File must be UTF-8 text or markdown")
    return prepare(content, filename), None


_META_CHARSET_RE = re.compile(rb'charset=["\']?\s*([\w.:-]+)', re.I)


def decode_html(raw: bytes, declared: str | None = None) -> str:
    """Decode page bytes to text, guessing the encoding when it isn't stated.

    Order matters. A BOM is decisive; otherwise strict UTF-8 that parses is
    almost certainly UTF-8 (false positives are vanishingly rare), and only
    when that fails do the declared and <meta> charsets get a turn, with
    cp1252 as the last legacy guess. Every step is strict, so a wrong guess
    falls through rather than silently producing U+FFFD.
    """
    for bom, enc in ((codecs.BOM_UTF8, "utf-8-sig"),
                     (codecs.BOM_UTF16_LE, "utf-16"),
                     (codecs.BOM_UTF16_BE, "utf-16")):
        if raw.startswith(bom):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                break

    meta = m.group(1).decode("ascii", "ignore") if (
        m := _META_CHARSET_RE.search(raw[:4096])) else None
    # UTF-16 has to be tried before UTF-8: its ASCII text is interleaved with
    # NUL bytes, which UTF-8 decodes happily into a string full of them.
    wide = [c for c in (declared, meta) if c and "16" in c.lower()]
    for enc in [*wide, "utf-8", meta, declared, "cp1252"]:
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    # Nothing parsed cleanly; clean_characters() strips the damage later.
    return raw.decode("utf-8", errors="replace")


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
