"""Readability algorithm for extracting main content from HTML.

Port of Mozilla's Readability.js / readability-lxml approach. Takes raw HTML and
returns the cleaned main-content element subtree.
"""

from __future__ import annotations

import math
import re

from lxml import html as lxml_html
from lxml.html import HtmlElement

# ---------------------------------------------------------------------------
# Regex patterns for candidate classification
# ---------------------------------------------------------------------------

_NEGATIVE_RE = re.compile(
    r"comment|sidebar|footer|footnote|\bnav\b|(?:^|[-_ ])ad(?:[-_ ]|$)|sponsor|social|share|widget"
    r"|popup|banner|cookie|modal|\bmenu\b|breadcrumb|pager|pagination|promo|related"
    r"|shoutbox|combx|masthead|media|\bmeta\b|outbrain|taboola|disqus",
    re.IGNORECASE,
)

_POSITIVE_RE = re.compile(
    r"article|body|content|entry|main|post|text|blog|story|hentry|page",
    re.IGNORECASE,
)

# Block-level elements that indicate a <div> is truly structural.
_BLOCK_LEVEL_TAGS = frozenset(
    {
        "p",
        "ul",
        "ol",
        "table",
        "pre",
        "blockquote",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "article",
        "header",
        "footer",
        "dl",
        "figure",
        "figcaption",
        "details",
        "address",
        "fieldset",
        "form",
        "aside",
        "main",
        "nav",
        "div",
    }
)

# Tags that are always removed before scoring.
_STRIP_TAGS = frozenset(
    {
        "script",
        "style",
        "link",
        "noscript",
        "iframe",
        "embed",
        "object",
        "applet",
        "svg",
    }
)

_WHITESPACE_RE = re.compile(r"\s+")

# Tags scored as content paragraphs.
_SCORE_TAGS = frozenset({"p", "pre", "td"})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def document_body(doc: HtmlElement) -> HtmlElement | None:
    """Return the document's ``<body>`` element, or ``None`` if it has none.

    ``HtmlElement.body`` raises ``IndexError`` on lxml 5.x when the parsed
    document has no ``<body>`` (e.g. ``"<html></html>"``); newer libxml2
    always synthesizes one. Normalize both to ``None``.
    """
    try:
        return doc.body
    except IndexError:
        return None


def _class_id_string(el: HtmlElement) -> str:
    """Combine class and id into a single string for regex matching."""
    parts: list[str] = []
    cls = el.get("class", "")
    if cls:
        parts.append(cls)
    eid = el.get("id", "")
    if eid:
        parts.append(eid)
    return " ".join(parts)


def _class_weight(el: HtmlElement) -> float:
    """Score +25 for positive class/id, -25 for negative."""
    weight = 0.0
    ci = _class_id_string(el)
    if not ci:
        return weight
    if _NEGATIVE_RE.search(ci):
        weight -= 25.0
    if _POSITIVE_RE.search(ci):
        weight += 25.0
    return weight


def _tag_weight(el: HtmlElement) -> float:
    """Base score adjustment by tag name."""
    tag = el.tag
    if tag in ("article", "div"):
        return 5.0
    if tag in ("pre", "blockquote"):
        return 3.0
    if tag in ("form", "aside"):
        return -3.0
    if tag in ("nav", "footer", "header"):
        return -5.0
    return 0.0


def _text_content(el: HtmlElement) -> str:
    """Get all text content of an element (including children)."""
    return el.text_content() or ""


def _link_density(el: HtmlElement) -> float:
    """Fraction of text inside <a> tags relative to total text."""
    total = len(_text_content(el))
    if total == 0:
        return 0.0
    link_len = 0
    for a in el.iter("a"):
        link_len += len(_text_content(a))
    return link_len / total


def _inner_text_length(el: HtmlElement) -> int:
    """Length of text content after stripping whitespace."""
    return len(_text_content(el).strip())


def _has_block_child(el: HtmlElement) -> bool:
    """Check if the element has any block-level child elements."""
    return any(isinstance(child.tag, str) and child.tag in _BLOCK_LEVEL_TAGS for child in el)


# ---------------------------------------------------------------------------
# Main algorithm
# ---------------------------------------------------------------------------


def _strip_unlikely(root: HtmlElement) -> None:
    """Remove elements that are unlikely to be main content."""
    to_remove: list[HtmlElement] = []
    for el in root.iter():
        # Skip non-element nodes and key structural tags.
        if not isinstance(el.tag, str):
            continue
        tag = el.tag
        if tag in ("html", "body", "article", "main"):
            continue
        if tag in _STRIP_TAGS:
            to_remove.append(el)
            continue
        ci = _class_id_string(el)
        if not ci:
            continue
        if _NEGATIVE_RE.search(ci) and not _POSITIVE_RE.search(ci) and _inner_text_length(el) < 200:
            to_remove.append(el)

    for el in to_remove:
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)


def _transform_divs(root: HtmlElement) -> None:
    """Convert phrasing-only divs to <p> tags."""
    for div in list(root.iter("div")):
        if not _has_block_child(div):
            div.tag = "p"


def _score_candidates(root: HtmlElement) -> dict[HtmlElement, float]:
    """Score all candidate containers by content density."""
    candidates: dict[HtmlElement, float] = {}

    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if el.tag not in _SCORE_TAGS:
            continue

        text = _text_content(el).strip()
        if len(text) < 25:
            continue

        parent = el.getparent()
        grandparent = parent.getparent() if parent is not None else None

        # Initialize parent/grandparent if needed.
        if parent is not None and parent not in candidates:
            candidates[parent] = _class_weight(parent) + _tag_weight(parent)
        if grandparent is not None and grandparent not in candidates:
            candidates[grandparent] = _class_weight(grandparent) + _tag_weight(grandparent)

        # Base score: 1 point per scored paragraph.
        score = 1.0

        # Comma bonus.
        score += text.count(",")

        # Length bonus: min(floor(len/100), 3).
        score += min(math.floor(len(text) / 100), 3)

        # Add to parent and grandparent.
        if parent is not None:
            candidates[parent] = candidates.get(parent, 0.0) + score
        if grandparent is not None:
            candidates[grandparent] = candidates.get(grandparent, 0.0) + score * 0.5

    return candidates


def _select_best(candidates: dict[HtmlElement, float]) -> HtmlElement | None:
    """Select the highest-scoring candidate, adjusted by link density."""
    if not candidates:
        return None

    best: HtmlElement | None = None
    best_score = -1e9

    for el, score in candidates.items():
        adjusted = score * (1.0 - _link_density(el))
        if adjusted > best_score:
            best_score = adjusted
            best = el

    return best


def _collect_siblings(
    best: HtmlElement,
    best_score: float,
    candidates: dict[HtmlElement, float],
) -> list[HtmlElement]:
    """Collect qualifying sibling elements around the best candidate."""
    parent = best.getparent()
    if parent is None:
        return [best]

    threshold = max(10.0, best_score * 0.2)
    result: list[HtmlElement] = []

    for sibling in parent:
        if sibling is best:
            result.append(sibling)
            continue
        if not isinstance(sibling.tag, str):
            continue

        sib_score = candidates.get(sibling, 0.0)
        # Boost siblings with matching class.
        if sibling.get("class") and sibling.get("class") == best.get("class"):
            sib_score += best_score * 0.2

        adjusted = sib_score * (1.0 - _link_density(sibling))
        if adjusted >= threshold:
            result.append(sibling)
        elif sibling.tag == "p":
            # Include sibling paragraphs with minimal link density and some text.
            ld = _link_density(sibling)
            text_len = _inner_text_length(sibling)
            if text_len > 80 and ld < 0.25:
                result.append(sibling)

    return result


def extract_content(
    html: str, *, remove_overlays: bool = True, include_heading: bool = True
) -> HtmlElement | None:
    """Extract main content from HTML using a readability algorithm.

    Returns the cleaned content element tree, or ``None`` if no content found.
    The result is an ``lxml.html.HtmlElement`` containing the extracted content
    subtree.  Callers can serialize with ``lxml.html.tostring(el)`` or pass it
    directly to ``html_to_document``.

    Args:
        html: Raw HTML string (may be a full page or a fragment).
        remove_overlays: Remove modal dialogs, consent banners and hidden
            menus before scoring (:func:`remove_hidden_overlays`).
        include_heading: Add the block holding the page's ``<h1>`` when the
            chosen region lacks one (:func:`with_primary_heading`).

    Returns:
        Cleaned content element, or ``None`` if extraction fails.
    """
    if not html or not html.strip():
        return None

    try:
        doc = lxml_html.document_fromstring(html)
    except Exception:
        return None

    body = document_body(doc)
    if body is None:
        return None

    # Step 0: Remove overlays (dialogs, consent banners, hidden menus).
    if remove_overlays:
        remove_hidden_overlays(body)

    # Step 1: Strip unlikely candidates.
    _strip_unlikely(body)

    # Step 2: Transform phrasing-only divs to <p>.
    _transform_divs(body)

    # Step 3: Score candidates.
    candidates = _score_candidates(body)

    if not candidates:
        # Fallback: return body if it has meaningful text.
        if _inner_text_length(body) > 50:
            return body
        return None

    # Step 4: Select best candidate.
    best = _select_best(candidates)
    if best is None:
        return None

    # Compute the adjusted best score for sibling threshold.
    best_adjusted = candidates.get(best, 0.0) * (1.0 - _link_density(best))

    # Step 5: Collect qualifying siblings.
    siblings = _collect_siblings(best, best_adjusted, candidates)

    chosen = len(siblings)
    if include_heading:
        siblings = with_primary_heading(siblings, body)
    return _wrap_parts(siblings, added=len(siblings) - chosen)


# ---------------------------------------------------------------------------
# Hidden overlays (modal dialogs, consent banners, hidden menus)
# ---------------------------------------------------------------------------
#
# Hidden is not the same as not content. Measured on 2,734 stored profile
# pages from 20 sites, subtrees of 200+ characters that are hidden by
# attribute or inline style are, far more often than not, real content:
# accordion and "read more" bodies, inactive tab panels, and server-streamed
# segments parked in ``<div hidden id="S:0">`` until a script moves them
# into place. Removing every hidden subtree would delete that text. So a
# hidden subtree is removed only with a second sign that it is an overlay:
# it is a dialog, it is named like one, or it is a navigation menu. And
# nothing inside the page's declared content (``<main>``, ``role="main"``,
# ``<article>``) is removed by those rules: there a hidden panel is content.

_HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.IGNORECASE
)

# Names of layers drawn over the page. Only consulted for hidden elements.
_OVERLAY_NAME_RE = re.compile(
    r"modal|popup|pop-up|lightbox|off-?canvas|drawer|overlay|dialog|flyout", re.IGNORECASE
)

# Cookie / consent containers, matched against the start of a class token or
# of the id, so "tag-gdpr" or "category-cookie-consent" on a post never match.
_CONSENT_NAME_RE = re.compile(
    r"(?:onetrust|ot-sdk-|optanon|cookiebot|cybotcookiebot|cookieconsent|cookie-law-info"
    r"|cookie[-_]?(?:consent|banner|notice|bar|popup|modal|overlay|dialog)"
    r"|(?:consent|gdpr|ccpa|privacy)[-_](?:banner|bar|popup|modal|manager|overlay|dialog|notice)"
    r"|cmplz-|cky-consent|cky-modal|osano-cm|truste[-_]|trustarc|usercentrics|didomi"
    r"|iubenda-cs|termly-|klaro|cc-window|cc-banner|borlabs-cookie|moove_gdpr|hs-eu-cookie)",
    re.IGNORECASE,
)

_DIALOG_ROLES = frozenset({"dialog", "alertdialog"})
_MENU_ROLES = frozenset({"navigation", "menu", "menubar"})
_CONTENT_CONTAINER_TAGS = frozenset({"main", "article"})

# Pruning is undone if it would leave less text than this: the page's
# content then *is* the dialog (or the page hides its shell until scripts run).
_MIN_TEXT_AFTER_PRUNE = 200


def _is_hidden(el: HtmlElement) -> bool:
    """Hidden by attribute or inline style (stylesheets are not consulted)."""
    if (el.get("aria-hidden") or "").strip().lower() == "true":
        return True
    hidden = el.get("hidden")
    # ``hidden="until-found"`` is searchable, revealable content.
    if hidden is not None and hidden.strip().lower() != "until-found":
        return True
    style = el.get("style")
    return bool(style and _HIDDEN_STYLE_RE.search(style))


def _is_dialog(el: HtmlElement) -> bool:
    if (el.get("role") or "").strip().lower() in _DIALOG_ROLES:
        return True
    if (el.get("aria-modal") or "").strip().lower() == "true":
        return True
    return el.tag == "dialog" and el.get("open") is None


def _is_consent_container(el: HtmlElement) -> bool:
    eid = el.get("id")
    if eid and _CONSENT_NAME_RE.match(eid):
        return True
    return any(_CONSENT_NAME_RE.match(token) for token in (el.get("class") or "").split())


def _is_declared_content(el: HtmlElement) -> bool:
    return el.tag in _CONTENT_CONTAINER_TAGS or (el.get("role") or "").strip().lower() == "main"


def _holds_declared_content(el: HtmlElement) -> bool:
    return any(isinstance(d.tag, str) and _is_declared_content(d) for d in el.iterdescendants())


def _is_overlay(el: HtmlElement, *, in_content: bool) -> bool:
    """Is ``el`` a layer over the page rather than part of it?"""
    if _is_consent_container(el):
        return True
    if in_content:
        return False
    if _is_dialog(el):
        return True
    if not _is_hidden(el):
        return False
    if el.tag == "nav" or (el.get("role") or "").strip().lower() in _MENU_ROLES:
        return True
    return bool(_OVERLAY_NAME_RE.search(_class_id_string(el)))


def find_hidden_overlays(body: HtmlElement) -> list[HtmlElement]:
    """Find modal dialogs, consent banners and hidden menus under ``body``.

    A site-wide modal (a policy text, a contact form) is markup on every
    page, is not part of what the page says, and is often longer than the
    page's own content, so it must not take part in choosing the region.

    Found, wherever they are: cookie / consent containers, recognised by
    vendor and role names at the start of the id or of a class token.

    Found outside the page's declared content (``<main>``,
    ``role="main"``, ``<article>``):

    * dialogs: ``role="dialog"`` / ``"alertdialog"``, ``aria-modal="true"``,
      a ``<dialog>`` without ``open``;
    * elements that are hidden (``aria-hidden="true"``, the ``hidden``
      attribute, inline ``display:none`` / ``visibility:hidden``) *and*
      named like an overlay (modal, popup, lightbox, drawer, ...) or are a
      navigation menu (``<nav>``, ``role="navigation"`` / ``"menu"``).

    Not found: anything merely hidden. Accordion and "read more" bodies,
    inactive tab panels and server-streamed segments are hidden the same way
    and hold real content. Also not found: an element that holds the
    declared content. The result is empty when removing the overlays would
    leave the page without text.

    Returns:
        The outermost overlay elements, none inside another.
    """
    found: list[HtmlElement] = []
    stack: list[tuple[HtmlElement, bool]] = [(child, False) for child in body]
    while stack:
        el, in_content = stack.pop()
        if not isinstance(el.tag, str):
            continue
        if _is_overlay(el, in_content=in_content) and not (
            _is_declared_content(el) or _holds_declared_content(el)
        ):
            found.append(el)
            continue
        inside = in_content or _is_declared_content(el)
        stack.extend((child, inside) for child in el)

    if not found:
        return []
    overlay_text = sum(_inner_text_length(el) for el in found)
    if _inner_text_length(body) - overlay_text < _MIN_TEXT_AFTER_PRUNE:
        return []
    return found


def remove_hidden_overlays(body: HtmlElement) -> int:
    """Remove the elements :func:`find_hidden_overlays` finds.

    Tail text of a removed element is preserved.

    Returns:
        The number of subtrees removed.
    """
    found = find_hidden_overlays(body)
    for el in found:
        el.drop_tree()
    return len(found)


# ---------------------------------------------------------------------------
# Primary heading
# ---------------------------------------------------------------------------

# Regions that only mean something inside their parent are never re-wrapped.
_CONTEXT_BOUND_TAGS = frozenset(
    {"tr", "thead", "tbody", "tfoot", "td", "th", "li", "dt", "dd", "caption"}
)
_CHROME_TAGS = frozenset({"nav", "footer", "aside"})
_CHROME_ROLES = frozenset({"navigation", "contentinfo", "complementary", "search", "menu"})
_SKIP_BETWEEN_TAGS = frozenset({"nav", "footer", "aside", "form"})
_CONTACT_SCHEMES = ("tel:", "mailto:", "sms:", "fax:")
_HOME_HREF_RE = re.compile(
    r"^(?:(?:https?:)?//[^/?#]+)?/?(?:index\.\w+)?(?:[?#].*)?$", re.IGNORECASE
)

# A heading block larger than this is narrowed toward the heading itself.
# Name, job title, offices, phone and e-mail links fit several times over; a
# page wrapper that also holds the site menu or the whole first screen does
# not.
_MAX_HEADING_BLOCK_CHARS = 1500
# More ordinary links than this make a block a menu, not a heading block.
_MAX_HEADING_BLOCK_LINKS = 12


def _is_chrome(el: HtmlElement) -> bool:
    return el.tag in _CHROME_TAGS or (el.get("role") or "").strip().lower() in _CHROME_ROLES


def _page_link_count(el: HtmlElement) -> int:
    """Links to other pages (phone, e-mail and same-page links excluded)."""
    count = 0
    for a in el.iter("a"):
        href = (a.get("href") or "").strip().lower()
        if href and not href.startswith("#") and not href.startswith(_CONTACT_SCHEMES):
            count += 1
    return count


def _links_home(h1: HtmlElement) -> bool:
    """Is the heading just a link to the site root (the site name or logo)?"""
    anchors = list(h1.iter("a"))
    parent = h1.getparent()
    if not anchors and parent is not None and parent.tag == "a":
        anchors = [parent]
    if len(anchors) != 1:
        return False
    anchor = anchors[0]
    href = (anchor.get("href") or "").strip()
    if not href or href.startswith("#") or not _HOME_HREF_RE.match(href):
        return False
    return _inner_text_length(anchor) >= _inner_text_length(h1)


def _has_heading(el: HtmlElement) -> bool:
    return any(_inner_text_length(h) > 0 for h in el.iter("h1"))


def _heading_text(h1: HtmlElement) -> str:
    return _WHITESPACE_RE.sub(" ", _text_content(h1)).strip().lower()


def _chain(el: HtmlElement, stop: HtmlElement) -> list[HtmlElement] | None:
    """``el`` and its ancestors up to and including ``stop``; None if not under it."""
    chain = [el]
    while chain[-1] is not stop:
        parent = chain[-1].getparent()
        if parent is None:
            return None
        chain.append(parent)
    return chain


def _overlaps(el: HtmlElement, parts: list[HtmlElement]) -> bool:
    """Is ``el`` one of ``parts``, inside one, or around one?"""
    part_ids = {id(p) for p in parts}
    if id(el) in part_ids or any(id(a) in part_ids for a in el.iterancestors()):
        return True
    return any(id(d) in part_ids for d in el.iterdescendants())


_TEXT_UNIT_TAGS = ("p", "li", "td", "dd", "blockquote", "h2", "h3", "h4", "h5", "h6")
_MIN_TEXT_UNIT_CHARS = 30


def _text_units(el: HtmlElement) -> set[str]:
    """Paragraph-sized texts in ``el``, for spotting a second copy of a block."""
    units: set[str] = set()
    for node in el.iter(*_TEXT_UNIT_TAGS):
        text = _WHITESPACE_RE.sub(" ", _text_content(node)).strip().lower()
        if len(text) >= _MIN_TEXT_UNIT_CHARS:
            units.add(text)
    return units


def _repeats(el: HtmlElement, seen: set[str]) -> bool:
    """Is ``el`` a second copy of text already chosen (or the reverse)?

    Pages often carry the same content twice, one copy per screen size (tabs
    for wide screens, an accordion for narrow ones) with a stylesheet showing
    one. Half of the paragraphs in common, counted either way, is a copy.
    """
    units = _text_units(el)
    if not units or not seen:
        return False
    common = len(units & seen)
    return common * 2 >= len(units) or common * 2 >= len(seen)


def _heading_block_too_broad(el: HtmlElement, parts: list[HtmlElement], seen: set[str]) -> bool:
    if _inner_text_length(el) > _MAX_HEADING_BLOCK_CHARS:
        return True
    if _page_link_count(el) > _MAX_HEADING_BLOCK_LINKS:
        return True
    if any(isinstance(d.tag, str) and (_is_chrome(d) or d.tag == "form") for d in el.iter()):
        return True
    return _overlaps(el, parts) or _repeats(el, seen)


def _skip_between(el: HtmlElement, parts: list[HtmlElement]) -> bool:
    """Should a block between the heading and the region be left out?"""
    if el.tag in _SKIP_BETWEEN_TAGS or _is_chrome(el):
        return True
    if _inner_text_length(el) == 0 or _overlaps(el, parts):
        return True
    ci = _class_id_string(el)
    if ci and _NEGATIVE_RE.search(ci) and not _POSITIVE_RE.search(ci):
        return True
    # A menu: mostly links, and many of them.
    if _page_link_count(el) > _MAX_HEADING_BLOCK_LINKS and _link_density(el) > 0.5:
        return True
    # A large block with almost no running text: filter facets, option lists.
    length = _inner_text_length(el)
    if length <= _MAX_HEADING_BLOCK_CHARS:
        return False
    running = sum(_inner_text_length(node) for node in el.iter("p", "li", "blockquote", "dd"))
    return running * 10 < length


def with_primary_heading(parts: list[HtmlElement], body: HtmlElement) -> list[HtmlElement]:
    """Add the block holding the page's ``<h1>`` to the chosen region.

    Region scoring rewards long prose, so the chosen region is often the
    body text alone while the page's heading -- with the sub-title, phone and
    e-mail links printed beside it -- sits in a sibling or cousin container.
    The region is widened to the nearest ancestor that holds both, but only
    along the path between them; the ancestor itself is not taken, since it
    may be the whole page.

    With ``A`` the nearest common ancestor of the heading and the first
    region, the result is, in document order:

    * the heading block: the child of ``A`` that holds the ``<h1>``,
      narrowed toward the ``<h1>`` while it holds a region, holds
      ``<nav>`` / ``<footer>`` / ``<aside>`` / ``<form>``, has more than
      ``_MAX_HEADING_BLOCK_CHARS`` characters or more than
      ``_MAX_HEADING_BLOCK_LINKS`` page links;
    * the children of ``A`` between the heading block and the region, except
      navigation, footers, asides, forms, blocks named like page chrome
      (breadcrumbs, share bars, ...), link menus, blocks over
      ``_MAX_HEADING_BLOCK_CHARS`` with almost no running text (filter
      facets, option lists), and blocks that repeat
      the heading or text already chosen (a second copy of the content for
      another screen size);
    * the regions.

    The heading is the ``<h1>`` nearest the region (deepest common
    ancestor, then document order). Headings inside ``<nav>`` / ``<footer>``
    / ``<aside>`` and headings that only link to the site root (a site name)
    are not page headings. Nothing is added when a region already holds an
    ``<h1>``, when the regions are table rows, cells or list items, or when
    the heading comes after the region.

    A ``<header>`` element on the path to the added heading is renamed to
    ``<div>``: the AST walker drops ``<header>`` as page chrome, and a header
    that holds the primary heading is content.

    Args:
        parts: The chosen regions, in document order, still attached to the
            tree under ``body``.
        body: The document's ``<body>``.

    Returns:
        ``parts``, or a new list with the heading block and the blocks
        between it and the region placed first.
    """
    if not parts or any(p.tag in _CONTEXT_BOUND_TAGS or p.tag == "h1" for p in parts):
        return parts
    if any(_has_heading(p) for p in parts):
        return parts

    anchor = parts[0]
    anchor_chain = _chain(anchor, body)
    if anchor_chain is None or len(anchor_chain) < 2:
        return parts
    anchor_level = {id(el): level for level, el in enumerate(anchor_chain)}

    best: tuple[int, list[HtmlElement]] | None = None
    for h1 in body.iter("h1"):
        if _inner_text_length(h1) == 0 or _links_home(h1):
            continue
        chain: list[HtmlElement] = [h1]
        level: int | None = None
        while True:
            parent = chain[-1].getparent()
            if parent is None or _is_chrome(parent):
                break
            if id(parent) in anchor_level:
                level = anchor_level[id(parent)]
                break
            chain.append(parent)
        # ``level`` 0 would mean the heading is inside the region itself.
        if level is None or level == 0:
            continue
        if best is None or level < best[0]:
            best = (level, chain)
    if best is None:
        return parts

    level, heading_chain = best
    ancestor = anchor_chain[level]
    region_branch = anchor_chain[level - 1]
    heading_branch = heading_chain[-1]
    children = list(ancestor)
    start, end = children.index(heading_branch), children.index(region_branch)
    if start > end:
        return parts

    # Narrow the heading block toward the <h1> while it is too broad.
    seen: set[str] = set()
    for part in parts:
        seen |= _text_units(part)
    block = heading_chain[0]
    for candidate in reversed(heading_chain):
        if not _heading_block_too_broad(candidate, parts, seen):
            block = candidate
            break
    for el in heading_chain[: heading_chain.index(block) + 1]:
        if el.tag == "header":
            el.tag = "div"
    for el in block.iter("header"):
        if _has_heading(el):
            el.tag = "div"

    seen |= _text_units(block)
    heading_text = _heading_text(heading_chain[0])
    middle: list[HtmlElement] = []
    for el in children[start + 1 : end]:
        if not isinstance(el.tag, str) or _skip_between(el, parts) or _repeats(el, seen):
            continue
        # A second copy of the heading block (one per screen size).
        if any(_heading_text(h) == heading_text for h in el.iter("h1")):
            continue
        seen |= _text_units(el)
        middle.append(el)
    return [block, *middle, *parts]


# Set on the wrapper element when heading blocks were placed before the
# regions: the number of leading children that were added. Callers that
# judge the region by its size (``html_to_document``) must not count them.
ADDED_BLOCKS_ATTR = "data-kaos-added-blocks"


def region_word_count(root: HtmlElement) -> int:
    """Words in the chosen region, not counting added heading blocks."""
    children = list(root)
    try:
        added = int(root.get(ADDED_BLOCKS_ATTR) or 0)
    except ValueError:
        added = 0
    if added <= 0 or added >= len(children):
        return len(_text_content(root).split())
    return sum(len(_text_content(child).split()) for child in children[added:])


def _wrap_parts(parts: list[HtmlElement], *, added: int = 0) -> HtmlElement:
    """One element for the chosen regions: the region itself, or a new ``<div>``.

    ``added`` is the number of leading ``parts`` that are heading blocks.
    """
    if len(parts) == 1:
        return parts[0]
    wrapper = lxml_html.fragment_fromstring("<div></div>", create_parent=False)
    if added:
        wrapper.set(ADDED_BLOCKS_ATTR, str(added))
    for part in parts:
        parent = part.getparent()
        if parent is not None:
            parent.remove(part)
        wrapper.append(part)
    return wrapper
