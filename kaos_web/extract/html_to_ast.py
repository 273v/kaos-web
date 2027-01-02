"""Convert HTML element trees to kaos-content AST nodes.

This module is a thin wrapper around ``kaos_content.parsers.html`` that
adds readability-based content extraction (L3 learned model with
heuristic fallback).  The core HTML-to-AST walker lives in kaos-content
so that sibling packages (kaos-source, kaos-pdf, etc.) can convert HTML
without depending on kaos-web.

For raw (no-readability) conversion, use
``kaos_content.parsers.html.parse_html`` directly.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Collection

from lxml import html as lxml_html
from lxml.html import HtmlElement

from kaos_content import serialize_text
from kaos_content.model.attr import SourceRef
from kaos_content.model.document import ContentDocument
from kaos_content.model.metadata import DocumentMetadata
from kaos_content.parsers.html import (
    empty_document,
    extractor_scope,
    looks_like_xbrl,
    parse_html,
    pre_content_scope,
    process_children_as_blocks,
    process_element,
)
from kaos_core.logging import get_logger
from kaos_web.extract.readability import (
    _wrap_parts,
    document_body,
    region_word_count,
    remove_hidden_overlays,
    with_primary_heading,
)
from kaos_web.extract.readability import extract_content as readability_extract
from kaos_web.extract.readability_l3 import extract_content_l3

logger = get_logger(__name__)

# Minimum words from readability before we accept its result.
# Below this threshold, we try semantic container fallback.
_MIN_READABILITY_WORDS = 50


def _find_semantic_container(body: HtmlElement) -> HtmlElement | None:
    """Find the best semantic container when readability returns too little.

    Tries <main> first, then the common parent of multiple <article> elements,
    then [role=main]. Returns None if no semantic container has enough content.
    """
    # Try <main> first (most semantically correct)
    main_el = body.find(".//main")
    if main_el is not None:
        word_count = len((main_el.text_content() or "").split())
        if word_count >= _MIN_READABILITY_WORDS:
            return main_el

    # Try role="main"
    for el in body.iter():
        if isinstance(el.tag, str) and el.get("role") == "main":
            word_count = len((el.text_content() or "").split())
            if word_count >= _MIN_READABILITY_WORDS:
                return el

    # Try the common parent of multiple <article> elements (listing pattern)
    articles = body.findall(".//article")
    if len(articles) > 1:
        parent = articles[0].getparent()
        if parent is not None:
            word_count = len((parent.text_content() or "").split())
            if word_count >= _MIN_READABILITY_WORDS:
                return parent
    elif len(articles) == 1:
        word_count = len((articles[0].text_content() or "").split())
        if word_count >= _MIN_READABILITY_WORDS:
            return articles[0]

    return None


def _parse_page(html_content: str, *, remove_overlays: bool) -> HtmlElement:
    """Parse the whole page for the fallback regions (declared main, body).

    Overlays are removed here too, so that a fallback to ``<body>`` does not
    bring back the modal dialog the extractors were told to ignore.
    """
    doc = lxml_html.document_fromstring(html_content)
    if remove_overlays:
        body = document_body(doc)
        if body is not None:
            remove_hidden_overlays(body)
    return doc


def _word_trigrams(text: str) -> set[tuple[str, ...]]:
    words = text.lower().split()
    return {tuple(words[i : i + 3]) for i in range(len(words) - 2)}


def _declared_main(body: HtmlElement) -> HtmlElement | None:
    """The page's declared main region (``<main>`` / ``role="main"``), if it has text.

    The largest such element with at least ``_MIN_READABILITY_WORDS`` words.
    """
    best: HtmlElement | None = None
    best_words = 0
    for el in body.iter():
        if not isinstance(el.tag, str):
            continue
        if el.tag.lower() != "main" and (el.get("role") or "").lower() != "main":
            continue
        words = len((el.text_content() or "").split())
        if words >= _MIN_READABILITY_WORDS and words > best_words:
            best, best_words = el, words
    return best


def _outside_declared_main(root: HtmlElement, main_el: HtmlElement) -> bool:
    """True if the extracted region shares little text with the declared main.

    Text-based, because the learned model may return a wrapper built from
    detached sibling regions. Less than half of the region's word trigrams
    inside ``main_el`` means the model picked navigation, a sidebar or a
    footer instead of the region the page marks as its main content.
    """
    region = _word_trigrams(root.text_content() or "")
    if not region:
        return True
    inside = _word_trigrams(main_el.text_content() or "")
    return len(region & inside) < 0.5 * len(region)


# Extracted regions that are themselves a structural element: their
# children (rows, items) only mean something inside it, so the region is
# converted as one element instead of child by child.
_STRUCTURAL_ROOT_TAGS = frozenset(
    {
        "table",
        "ul",
        "ol",
        "dl",
        "pre",
        "blockquote",
        "figure",
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
    }
)
_TABLE_PART_TAGS = frozenset({"tr", "thead", "tbody", "tfoot"})


def _root_blocks(root: HtmlElement, url: str) -> list:
    """Convert the extracted region to blocks, keeping a table or list whole.

    The learned extractor can return a ``<table>`` / ``<ul>`` / ``<ol>`` itself,
    or a wrapper holding only table rows (sibling row regions it merged).
    Walking such a root child by child turned every cell into its own
    paragraph and detached values from their row and column labels.
    """
    tag = root.tag.lower() if isinstance(root.tag, str) else ""
    if tag in ("tbody", "thead", "tfoot"):
        tag = root.tag = "table"
    elif tag != "table":
        kids = [c for c in root if isinstance(c.tag, str)]
        if kids and all(c.tag.lower() in _TABLE_PART_TAGS for c in kids):
            tag = root.tag = "table"
    if tag == "table" and _is_layout_table(root):
        return process_children_as_blocks(root, url)
    if tag in _STRUCTURAL_ROOT_TAGS:
        return process_element(root, url)
    return process_children_as_blocks(root, url)


def _is_layout_table(table: HtmlElement) -> bool:
    """True if ``table`` lays out page content rather than holding data.

    Structural tests in the spirit of Readability's data-table check: a
    nested table, a single row or a single column, or one cell holding at
    least half of the table's text (an article placed in a layout cell).
    """
    if table.find(".//table") is not None:
        return True
    rows = list(table.iter("tr"))
    if len(rows) <= 1:
        return True
    widths = [
        sum(1 for c in r if isinstance(c.tag, str) and c.tag.lower() in ("td", "th")) for r in rows
    ]
    if max(widths, default=0) <= 1:
        return True
    total = len((table.text_content() or "").strip())
    if total == 0:
        return True
    biggest = max(
        (len((c.text_content() or "").strip()) for r in rows for c in r if isinstance(c.tag, str)),
        default=0,
    )
    return biggest >= 200 and biggest * 2 >= total


_FINGERPRINT_WORD = re.compile(r"\w+")


def text_fingerprint(text: str) -> str:
    """Fingerprint of a text's words, for matching extracted text across pages.

    SHA-1 of the lower-cased word tokens joined by single spaces: layout
    (line breaks, list markers, table pipes) does not change it, any change
    in the words does. Callers fingerprint the text ``html_to_document``
    produced for pages of one site to find regions that repeat on many of
    them (site boilerplate) and pass those fingerprints back as
    ``boilerplate``.
    """
    words = _FINGERPRINT_WORD.findall(text.lower())
    return hashlib.sha1(" ".join(words).encode("utf-8"), usedforsecurity=False).hexdigest()


def _region_text(el: HtmlElement, url: str) -> str:
    """Text the walker would produce for ``el`` as a region (no tree changes)."""
    tag = el.tag.lower() if isinstance(el.tag, str) else ""
    blocks = (
        process_element(el, url) if tag in ("ol", "ul") else process_children_as_blocks(el, url)
    )
    return serialize_text(
        ContentDocument.model_construct(
            metadata=DocumentMetadata.model_construct(
                title=None,
                authors=(),
                date=None,
                language=None,
                source=None,
                document_type=None,
                extra={},
            ),
            body=tuple(blocks),
            footnotes={},
            definitions={},
            annotations=(),
        )
    )


def _boilerplate_rejector(boilerplate: Collection[str], url: str) -> Callable[[HtmlElement], bool]:
    """Predicate: is this region's whole text a known boilerplate fingerprint?

    The fingerprint must match the region's entire text. A content region
    that merely *contains* a shared block (a legal disclaimer at the end of
    every article) has a different fingerprint and is never rejected.
    """
    cache: dict[int, bool] = {}

    def reject(el: HtmlElement) -> bool:
        key = id(el)
        if key not in cache:
            try:
                cache[key] = text_fingerprint(_region_text(el, url)) in boilerplate
            except Exception as exc:  # pragma: no cover - defensive
                logger.debug("html_to_ast: boilerplate check failed: %s", exc)
                cache[key] = False
        return cache[key]

    return reject


def html_to_document(
    html_content: str,
    *,
    url: str = "",
    extract_content: bool = True,
    content_scope: float = 0.5,
    strip_xbrl: bool | None = None,
    pre_content_mode: str = "code",
    boilerplate: Collection[str] | None = None,
    remove_overlays: bool = True,
    include_heading: bool = True,
) -> ContentDocument:
    """Convert HTML to a ContentDocument AST.

    Args:
        html_content: Raw HTML string.
        url: Source URL for provenance and relative URL resolution.
        extract_content: If True, run content extraction first.
            If False, convert the entire HTML body.
        content_scope: Extraction breadth from 0.0 (strict) to 1.0
            (permissive). Default 0.5. At ``<= 0.05`` the single core
            region is returned alone; at ``>= 0.95`` its parent container;
            in between, the core region with up to two peer regions. The
            value also sets the score thresholds for the core region. It
            has no effect when the region comes from a fallback (declared
            ``<main>``, heuristic readability, semantic container, whole
            body), and a page with one dominant region gives the same
            output across a band. Only applies when
            ``extract_content=True``.
        strip_xbrl: If ``True``, preprocess the HTML to strip Inline
            XBRL (iXBRL) markup before parsing.  If ``None``
            (default), auto-detect XBRL and strip if present.  If
            ``False``, skip XBRL stripping even if detected.

            SEC EDGAR filings use iXBRL which wraps HTML in ``ix:``
            namespace elements that lxml and readability models
            cannot process.  This parameter enables the kaos-web
            pipeline to handle EDGAR filings natively.

            Inline XBRL input (``strip_xbrl=True``, or auto-detected)
            is converted whole, as with ``extract_content=False``:
            such documents have no navigation or other page chrome,
            and their text is laid out as many sibling page blocks
            that content extraction cannot select as one region.
        pre_content_mode: How to interpret ``<pre>`` tag content.
            ``"code"`` (default) emits a ``CodeBlock`` preserving
            whitespace. ``"prose"`` treats the inner text as
            blank-line-separated prose and emits ``Paragraph`` blocks.
            Use ``"prose"`` for sources (e.g. Federal Register
            ``raw_text_url``) that abuse ``<pre>`` as a plain-text
            container.
        boilerplate: Optional set of :func:`text_fingerprint` values of
            regions known to be site boilerplate (text that repeats,
            identically, on many different pages of the same site, such
            as a sidebar, a translation widget or a facet list). A
            candidate region whose whole text has one of these
            fingerprints is never selected; the next-best region wins. If
            every candidate is boilerplate, the page's declared ``<main>``
            is used, then heuristic readability, then the whole body. The
            source used is recorded in ``metadata.extra["region_source"]``
            (``"l3"``, ``"main"``, ``"readability"``, ``"semantic"`` or
            ``"body"``) whenever ``boilerplate`` is given.
        remove_overlays: Remove modal dialogs, cookie / consent banners
            and hidden navigation menus before a region is chosen
            (default). A site-wide policy or contact modal is otherwise
            often the longest text on the page and is returned as its
            main content. Dialogs (``role="dialog"``, ``aria-modal``,
            closed ``<dialog>``) and hidden elements named like an
            overlay are removed only outside ``<main>`` / ``<article>``;
            content that is merely hidden (accordion bodies, tab panels,
            "read more" text) is always kept. See
            :func:`kaos_web.extract.readability.remove_hidden_overlays`.
        include_heading: When the chosen region holds no ``<h1>``, add
            the block that holds the page's ``<h1>`` (with the sub-title
            and contact links beside it) and the blocks between it and
            the region (default). Site navigation, footers, asides and
            forms are never added. Set ``False`` for the bare region. See
            :func:`kaos_web.extract.readability.with_primary_heading`.

    Returns:
        ContentDocument with Block/Inline AST nodes and provenance.
    """
    # Inline XBRL filings are converted whole. They carry no site chrome,
    # and their text is a flat run of sibling page/paragraph blocks under
    # <body> with no article container, so container-scoring extraction
    # can only pick a table or a few page blocks and drops the rest.
    is_xbrl = strip_xbrl is True or (strip_xbrl is None and looks_like_xbrl(html_content))

    # For raw (no-readability) conversion, delegate to kaos-content.
    if not extract_content or is_xbrl:
        with extractor_scope("kaos-web"):
            return parse_html(
                html_content,
                url=url,
                strip_xbrl=is_xbrl,
                pre_content_mode=pre_content_mode,
            )

    if not html_content or not html_content.strip():
        return empty_document()

    root: HtmlElement | None = None
    full_doc: HtmlElement | None = None  # Parsed once, reused if needed
    reject = _boilerplate_rejector(boilerplate, url) if boilerplate else None
    region_source = "l3"

    # Try Level 3 learned model first, fall back to heuristic readability.
    try:
        root = extract_content_l3(
            html_content,
            content_scope=content_scope,
            reject=reject,
            remove_overlays=remove_overlays,
            include_heading=include_heading,
        )
    except Exception as exc:
        logger.debug("html_to_ast: fallback from L3 extraction to L3 retry/heuristic: %s", exc)
        root = None

    # If L3 returned nothing and scope was strict, retry with default scope
    # before falling back to the heuristic (which ignores content_scope).
    if root is None and content_scope < 0.4:
        try:
            root = extract_content_l3(
                html_content,
                content_scope=0.5,
                reject=reject,
                remove_overlays=remove_overlays,
                include_heading=include_heading,
            )
        except Exception as exc:
            logger.debug(
                "html_to_ast: fallback from L3 retry (scope=0.5) to heuristic readability: %s",
                exc,
            )

    if root is None:
        region_source = "readability"
        if reject is not None:
            # The boilerplate test is on the bare region: with the heading
            # block added its text no longer equals the known fingerprint.
            bare = readability_extract(
                html_content, remove_overlays=remove_overlays, include_heading=False
            )
            rejected = bare is None or reject(bare)
        else:
            rejected = False
        if not rejected:
            root = readability_extract(
                html_content, remove_overlays=remove_overlays, include_heading=include_heading
            )

    # Guard: the page declares its main region (``<main>`` or
    # ``role="main"``) and the extracted region lies outside it -- the
    # model picked a navigation drawer, sidebar or footer. Use the
    # declared region instead.
    if root is not None:
        try:
            full_doc = _parse_page(html_content, remove_overlays=remove_overlays)
        except Exception as exc:
            logger.debug("html_to_ast: declared-main check skipped: %s", exc)
            full_doc = None
        full_body = document_body(full_doc) if full_doc is not None else None
        main_el = _declared_main(full_body) if full_body is not None else None
        if (
            main_el is not None
            and _outside_declared_main(root, main_el)
            and (reject is None or not reject(main_el))
        ):
            root = main_el
            region_source = "main"

    # Guard: if extraction returned a suspiciously small fragment,
    # fall back to semantic container extraction.
    if root is not None:
        # The region is judged without the heading block added to it: a
        # heading does not turn a fragment into the page's content.
        readability_words = region_word_count(root)
        if readability_words < _MIN_READABILITY_WORDS and full_doc is None:
            try:
                full_doc = _parse_page(html_content, remove_overlays=remove_overlays)
            except Exception as exc:
                logger.debug(
                    "html_to_ast: fallback from semantic container parsing to body: %s",
                    exc,
                )
                full_doc = None
        if readability_words < _MIN_READABILITY_WORDS:
            full_body = document_body(full_doc) if full_doc is not None else None
            if full_body is not None:
                body_words = len((full_body.text_content() or "").split())
                if body_words > _MIN_READABILITY_WORDS * 4:
                    # Extraction returned too little -- try semantic containers.
                    semantic = _find_semantic_container(full_body)
                    root = semantic if semantic is not None else full_body
                    region_source = "semantic" if semantic is not None else "body"

    # Boilerplate guard: the chosen region is still known site boilerplate
    # (or every candidate was): use the declared main region if it is not
    # boilerplate itself, otherwise the whole body.
    if reject is not None and (root is None or (region_source != "body" and reject(root))):
        root = None
        if full_doc is None:
            try:
                full_doc = _parse_page(html_content, remove_overlays=remove_overlays)
            except Exception as exc:
                logger.debug("html_to_ast: boilerplate fallback parse failed: %s", exc)
                full_doc = None
        full_body = document_body(full_doc) if full_doc is not None else None
        main_el = _declared_main(full_body) if full_body is not None else None
        if main_el is not None and not reject(main_el):
            root, region_source = main_el, "main"
        else:
            region_source = "body"

    # A fallback region taken from the whole page (declared main, semantic
    # container) gets the page's heading block like an extracted region.
    if include_heading and root is not None and region_source in ("main", "semantic"):
        full_body = document_body(full_doc) if full_doc is not None else None
        if full_body is not None and root is not full_body:
            widened = with_primary_heading([root], full_body)
            root = _wrap_parts(widened, added=len(widened) - 1)

    if root is None:
        # Parse full document and use <body>.
        if full_doc is None:
            try:
                full_doc = _parse_page(html_content, remove_overlays=remove_overlays)
            except Exception as exc:
                logger.debug(
                    "html_to_ast: fallback from full-body parsing to empty document: %s",
                    exc,
                )
                return empty_document()
        root = document_body(full_doc) if full_doc is not None else None
        if root is None:
            return empty_document()

    # Set extractor to "kaos-web" for provenance since this path applies
    # kaos-web's readability extraction on top of the kaos-content walker.
    # Nest ``pre_content_scope`` so the chosen ``<pre>`` interpretation
    # applies equally when readability extraction surfaces a ``<pre>``.
    with extractor_scope("kaos-web"), pre_content_scope(pre_content_mode):
        blocks = _root_blocks(root, url)

    # Extract title from the original HTML for metadata.
    title: str | None = None
    try:
        full_doc = lxml_html.document_fromstring(html_content)
        title_el = full_doc.find(".//title")
        if title_el is not None and title_el.text:
            title = title_el.text.strip() or None
    except Exception as exc:
        logger.debug("html_to_ast: title extraction failed, skipping: %s", exc)

    metadata = DocumentMetadata.model_construct(
        title=title,
        authors=(),
        date=None,
        language=None,
        source=SourceRef.model_construct(uri=url, mime_type="text/html", artifact_id=None)
        if url
        else None,
        document_type=None,
        extra={"region_source": region_source} if boilerplate else {},
    )

    return ContentDocument.model_construct(
        metadata=metadata,
        body=tuple(blocks),
        footnotes={},
        definitions={},
        annotations=(),
    )
