"""Main-content extraction: hidden overlays and the page's primary heading.

Two families of defects, each reproduced with small hand-written pages
(all names and text are fictional):

* A hidden modal dialog that every page of a site carries (a long policy
  text in a ``role="dialog"`` container, ``aria-hidden="true"``) out-scored
  the page's own content and was returned as the main region.
* The chosen region was the body text only: the sibling block holding the
  page's ``<h1>`` (name, job title, phone and e-mail links) was left out.
"""

from __future__ import annotations

import pytest
from lxml import html as lxml_html

from kaos_content import serialize_markdown, serialize_text
from kaos_web import html_to_document
from kaos_web.extract.readability import (
    _wrap_parts,
    extract_content,
    region_word_count,
    remove_hidden_overlays,
    with_primary_heading,
)
from kaos_web.extract.readability_l3 import extract_content_l3

# ---------------------------------------------------------------------------
# Building blocks
# ---------------------------------------------------------------------------

_POLICY = "".join(
    f"<p>Policy clause {i}: we collect, store, and process information you provide, "
    "including contact details, usage data, and device identifiers, as described here.</p>"
    for i in range(40)
)
_BIO = "".join(
    f"<p>Biography paragraph {i}: Jordan advises clients on commercial disputes, "
    "regulatory inquiries, and internal investigations across several industries.</p>"
    for i in range(5)
)
_NAV = (
    "<nav class='site-nav'><ul>"
    + "".join(f"<li><a href='/section/{i}'>Site section {i}</a></li>" for i in range(12))
    + "</ul></nav>"
)
_FOOTER = (
    "<footer class='site-footer'><p>Footer legal notice for the whole site.</p>"
    "<a href='/terms'>Terms of use</a></footer>"
)


def _page(*parts: str) -> str:
    return (
        "<html><head><title>Jordan Example</title></head><body>" + "".join(parts) + "</body></html>"
    )


def _modal(inner: str, attrs: str) -> str:
    return (
        f"<div {attrs}><div class='modal__overlay' tabindex='-1'>"
        f"<div class='modal__container'><h2>Privacy policy</h2>{inner}</div></div></div>"
    )


_ARTICLE = f"<div id='content'><div class='profile-body'>{_BIO}</div></div>"

# The traced shape: a micromodal-style popup, hidden, holding a dialog.
_HIDDEN_MODAL = (
    "<div class='modal micromodal-slide policy-popup' id='privacy-policy' aria-hidden='true'>"
    "<div class='modal__overlay' tabindex='-1'>"
    "<div class='modal__container' role='dialog' aria-modal='true'>"
    f"<h2>Privacy policy</h2><div class='the-content'>{_POLICY}</div></div></div></div>"
)

_OVERLAY_VARIANTS = {
    "aria-hidden modal with dialog": _HIDDEN_MODAL,
    "role=dialog only": f"<div role='dialog'><h2>Privacy policy</h2>{_POLICY}</div>",
    "aria-modal only": f"<div aria-modal='true'><h2>Privacy policy</h2>{_POLICY}</div>",
    "closed dialog element": f"<dialog id='policy'><h2>Privacy policy</h2>{_POLICY}</dialog>",
    "hidden attribute + modal class": _modal(_POLICY, "class='modal fade' hidden"),
    "display:none + popup class": _modal(_POLICY, "class='policy-popup' style='display: none;'"),
    "visibility:hidden + lightbox id": _modal(
        _POLICY, "id='policy-lightbox' style='color:red;visibility:hidden'"
    ),
    "consent container (visible)": (
        f"<div id='onetrust-consent-sdk'><h2>Privacy policy</h2>{_POLICY}</div>"
    ),
    "cookie banner (visible)": (
        f"<div class='cookie-consent-banner'><h2>Privacy policy</h2>{_POLICY}</div>"
    ),
}


# ---------------------------------------------------------------------------
# Defect 1: hidden overlays
# ---------------------------------------------------------------------------


class TestHiddenOverlayIsNotMainContent:
    @pytest.mark.parametrize("name", sorted(_OVERLAY_VARIANTS))
    def test_learned_extractor_skips_overlay(self, name: str) -> None:
        html = _page(_NAV, _ARTICLE, _OVERLAY_VARIANTS[name], _FOOTER)
        root = extract_content_l3(html)
        assert root is not None
        text = root.text_content()
        assert "Biography paragraph 0" in text
        assert "Policy clause" not in text

    @pytest.mark.parametrize("name", sorted(_OVERLAY_VARIANTS))
    def test_heuristic_extractor_skips_overlay(self, name: str) -> None:
        html = _page(_NAV, _ARTICLE, _OVERLAY_VARIANTS[name], _FOOTER)
        root = extract_content(html)
        assert root is not None
        text = root.text_content()
        assert "Biography paragraph 0" in text
        assert "Policy clause" not in text

    @pytest.mark.parametrize("name", sorted(_OVERLAY_VARIANTS))
    def test_document_has_the_article_not_the_overlay(self, name: str) -> None:
        html = _page(_NAV, _ARTICLE, _OVERLAY_VARIANTS[name], _FOOTER)
        text = serialize_text(html_to_document(html))
        assert "Biography paragraph 4" in text
        assert "Policy clause" not in text

    def test_overlay_is_dropped_from_the_body_fallback(self) -> None:
        # Too little content for any region: the whole body is used, and
        # the hidden dialog must not come back with it.
        small = "<div id='content'><p>Jordan Example, partner.</p><p>Short note.</p></div>"
        padding = "".join(f"<span>Label {i} </span>" for i in range(250))
        html = _page(small, f"<div>{padding}</div>", _HIDDEN_MODAL)
        text = serialize_text(html_to_document(html))
        assert "Jordan Example, partner." in text
        assert "Policy clause" not in text

    def test_option_off_keeps_the_old_behaviour(self) -> None:
        html = _page(_NAV, _ARTICLE, _HIDDEN_MODAL, _FOOTER)
        root = extract_content_l3(html, remove_overlays=False)
        assert root is not None
        assert "Policy clause" in root.text_content()
        root = extract_content(html, remove_overlays=False)
        assert root is not None
        assert "Policy clause" in root.text_content()
        text = serialize_text(html_to_document(html, remove_overlays=False))
        assert "Policy clause" in text


class TestHiddenContentIsKept:
    """Hidden is not the same as not content."""

    def _kept(self, html: str, needle: str) -> None:
        doc = lxml_html.document_fromstring(html)
        remove_hidden_overlays(doc.body)
        assert needle in doc.body.text_content()

    def test_hidden_tab_panel_inside_main(self) -> None:
        html = _page(
            "<main><h1>Jordan Example</h1>"
            f"<div role='tabpanel' id='tab-1'>{_BIO}</div>"
            "<div role='tabpanel' id='tab-2' aria-hidden='true' hidden>"
            "<p>Hidden panel: admitted in two jurisdictions.</p></div></main>"
        )
        self._kept(html, "Hidden panel: admitted")
        # ... and reaches the document when the declared main is the region.
        root = extract_content_l3(html, content_scope=1.0)
        assert root is not None
        assert "Hidden panel: admitted" in root.text_content()

    def test_dialog_inside_main_is_kept(self) -> None:
        html = _page(
            f"<main><h1>Team</h1>{_BIO}"
            "<div class='modal' role='dialog' aria-hidden='true'>"
            "<p>Modal biography of a team member.</p></div></main>"
        )
        self._kept(html, "Modal biography of a team member.")

    def test_dialog_inside_article_is_kept(self) -> None:
        html = _page(
            f"<article><h1>Team</h1>{_BIO}"
            "<div role='dialog'><p>Modal biography of a team member.</p></div></article>"
        )
        self._kept(html, "Modal biography of a team member.")

    def test_hidden_accordion_panel_without_main(self) -> None:
        # aria-hidden, no dialog, no overlay naming: an accordion body.
        html = _page(
            "<div class='profile'><h1>Jordan Example</h1>"
            "<div class='accordion'><p>Open panel.</p></div>"
            "<div class='accordion' aria-hidden='true'><p>Closed panel: education.</p></div>"
            "</div>"
        )
        self._kept(html, "Closed panel: education.")

    def test_read_more_body_hidden_by_inline_style(self) -> None:
        html = _page(
            f"<div class='bio'>{_BIO}<div class='read-more-content' style='display:none'>"
            "<p>Continuation of the biography.</p></div></div>"
        )
        self._kept(html, "Continuation of the biography.")

    def test_streamed_segment_with_hidden_attribute(self) -> None:
        # Server-streamed markup parks real content in <div hidden id="S:0">.
        html = _page(f"<div hidden id='S:0'><h1>Jordan Example</h1>{_BIO}</div>")
        self._kept(html, "Biography paragraph 0")

    def test_hidden_until_found_is_content(self) -> None:
        html = _page(
            f"<div>{_BIO}</div>"
            "<div class='drawer' hidden='until-found'><p>Searchable text.</p></div>"
        )
        self._kept(html, "Searchable text.")

    def test_open_dialog_element_is_kept(self) -> None:
        html = _page(f"<div>{_BIO}</div><dialog open><p>Notice shown to every reader.</p></dialog>")
        self._kept(html, "Notice shown to every reader.")

    def test_consent_words_in_ordinary_classes_are_kept(self) -> None:
        # A post tagged "gdpr" / "cookie-consent" is an article, not a banner.
        html = _page(
            "<div class='post tag-gdpr category-cookie-consent'>"
            f"<h1>What the regulation requires</h1>{_BIO}</div>"
        )
        self._kept(html, "Biography paragraph 0")

    def test_element_holding_the_main_region_is_never_removed(self) -> None:
        html = _page(
            "<div class='page-overlay' aria-hidden='true'>"
            f"<main><h1>Jordan Example</h1>{_BIO}</main></div>"
        )
        self._kept(html, "Biography paragraph 0")

    def test_page_that_is_only_a_dialog_keeps_its_text(self) -> None:
        html = _page(f"<div role='dialog'>{_BIO}</div>")
        self._kept(html, "Biography paragraph 0")
        assert "Biography paragraph 0" in serialize_text(html_to_document(html))

    def test_hidden_navigation_is_removed(self) -> None:
        html = _page(
            f"<div>{_BIO}</div>"
            "<nav class='menu--dropdown' aria-hidden='true'><a href='/a'>Mobile menu item</a></nav>"
        )
        doc = lxml_html.document_fromstring(html)
        removed = remove_hidden_overlays(doc.body)
        assert removed == 1
        assert "Mobile menu item" not in doc.body.text_content()

    def test_tail_text_survives_removal(self) -> None:
        html = _page(f"<div>{_BIO}<div role='dialog'><p>Gone.</p></div>Tail text stays.</div>")
        doc = lxml_html.document_fromstring(html)
        remove_hidden_overlays(doc.body)
        text = doc.body.text_content()
        assert "Gone." not in text
        assert "Tail text stays." in text


# ---------------------------------------------------------------------------
# Defect 2: the region leaves out the block holding the <h1>
# ---------------------------------------------------------------------------

_CONTACT = (
    "<p class='role'>Senior Associate</p>"
    "<a href='tel:+15555550100'>+1 555 555 0100</a> "
    "<a href='mailto:jordan@example.com'>jordan@example.com</a>"
)

# (a) The heading block and the body text are cousins: each sits in its own
# container under the page's content wrapper.
_SIBLING_HEADER = _page(
    _NAV,
    "<div id='app'><div id='content'>"
    "<div class='fluid-container'><div class='row layout--profile'>"
    "<div class='page-header page-header--profile'><div class='page-header-content'>"
    f"<h1 class='page-header--title'>Jordan Example</h1>{_CONTACT}"
    "</div></div></div></div>"
    "<div class='container'><div class='row layout--profile'>"
    "<div class='column column-left'><div class='content-modules'>"
    f"<div class='content-module'><div class='wysiwyg'>{_BIO}</div></div>"
    "</div></div></div></div>"
    "</div></div>",
    _FOOTER,
)

# (b) The heading and a contact list sit just above the chosen region.
_HEADING_ABOVE = _page(
    _NAV,
    "<div class='page'><div class='profile'>"
    "<h1 class='name'>Jordan Example</h1>"
    "<ul class='contact-list'><li>Senior Associate</li>"
    "<li><a href='tel:+15555550100'>+1 555 555 0100</a></li>"
    "<li><a href='mailto:jordan@example.com'>jordan@example.com</a></li></ul>"
    f"<div class='tabs'><div class='tab-body'><p>OVERVIEW</p>{_BIO}</div></div>"
    "</div></div>",
    _FOOTER,
)

# (c) A page-builder layout: one section per block, each wrapped three deep.
_TRAILING_LIST = "".join(
    f"<li>Representative matter {i}: advised a manufacturer on a cross-border supply "
    "agreement, including negotiation, drafting, and closing.</li>"
    for i in range(14)
)


def _builder_section(inner: str) -> str:
    return (
        "<section class='builder-section'><div class='builder-container'>"
        f"<div class='builder-column'><div class='builder-widget'>{inner}</div></div>"
        "</div></section>"
    )


_PAGE_BUILDER = _page(
    _NAV,
    "<div class='builder-page'>"
    + _builder_section(f"<h1>Jordan Example</h1>{_CONTACT}")
    + _builder_section(_BIO)
    + _builder_section(f"<ul>{_TRAILING_LIST}</ul>")
    + "</div>",
    _FOOTER,
)

_HEADING_SHAPES = {
    "sibling header block": _SIBLING_HEADER,
    "heading above region": _HEADING_ABOVE,
    "page builder sections": _PAGE_BUILDER,
}


class TestPrimaryHeadingIsInTheRegion:
    @pytest.mark.parametrize("name", sorted(_HEADING_SHAPES))
    def test_heading_and_contact_block_are_extracted(self, name: str) -> None:
        md = serialize_markdown(
            html_to_document(_HEADING_SHAPES[name], url="https://example.com/p")
        )
        assert "# Jordan Example" in md
        assert "Senior Associate" in md
        assert "tel:+15555550100" in md
        assert "mailto:jordan@example.com" in md
        assert "Biography paragraph 0" in md
        assert "Biography paragraph 4" in md
        assert md.index("# Jordan Example") < md.index("Biography paragraph 0")

    @pytest.mark.parametrize("name", sorted(_HEADING_SHAPES))
    def test_site_navigation_and_footer_stay_out(self, name: str) -> None:
        text = serialize_text(html_to_document(_HEADING_SHAPES[name]))
        assert "Site section" not in text
        assert "Footer legal notice" not in text
        assert "Terms of use" not in text

    @pytest.mark.parametrize("name", sorted(_HEADING_SHAPES))
    def test_learned_extractor_includes_the_heading(self, name: str) -> None:
        root = extract_content_l3(_HEADING_SHAPES[name])
        assert root is not None
        assert "Jordan Example" in root.text_content()
        assert root.text_content().count("Jordan Example") == 1

    def test_option_off_returns_the_bare_region(self) -> None:
        on = serialize_text(html_to_document(_SIBLING_HEADER))
        off = serialize_text(html_to_document(_SIBLING_HEADER, include_heading=False))
        assert "Jordan Example" in on
        assert "Jordan Example" not in off
        assert "Biography paragraph 0" in off
        root = extract_content_l3(_SIBLING_HEADER, include_heading=False)
        assert root is not None
        assert "Jordan Example" not in root.text_content()

    def test_heuristic_extractor_includes_the_heading(self) -> None:
        root = extract_content(_SIBLING_HEADER)
        assert root is not None
        assert "Jordan Example" in root.text_content()
        assert "Site section" not in root.text_content()
        bare = extract_content(_SIBLING_HEADER, include_heading=False)
        assert bare is not None
        assert "Jordan Example" not in bare.text_content()

    def test_region_that_already_has_the_heading_is_unchanged(self) -> None:
        html = _page(_NAV, f"<div id='content'><h1>Jordan Example</h1>{_BIO}</div>", _FOOTER)
        on = serialize_markdown(html_to_document(html))
        off = serialize_markdown(html_to_document(html, include_heading=False))
        assert on == off
        assert on.count("# Jordan Example") == 1

    def test_heading_in_site_header_brings_no_navigation(self) -> None:
        # The <h1> shares a <header> with the site menu: only the heading
        # block is taken, not the menu beside it.
        html = _page(
            f"<header class='top'>{_NAV}<div class='title-bar'><h1>Jordan Example</h1>"
            "<p class='role'>Senior Associate</p></div></header>"
            f"<div id='content'><div class='wysiwyg'>{_BIO}</div></div>",
            _FOOTER,
        )
        md = serialize_markdown(html_to_document(html))
        assert "# Jordan Example" in md
        assert "Senior Associate" in md
        assert "Site section" not in md

    def test_header_element_holding_the_heading_is_kept(self) -> None:
        # The heading block is a <header>, which the AST walker drops as
        # page chrome; a header that holds the primary heading is content.
        html = _page(
            _NAV,
            "<div id='content'><header class='profile-header'><h1>Jordan Example</h1>"
            f"{_CONTACT}</header><div class='wysiwyg'>{_BIO}</div></div>",
            _FOOTER,
        )
        md = serialize_markdown(html_to_document(html))
        assert "# Jordan Example" in md
        assert "mailto:jordan@example.com" in md

    def test_site_name_heading_linking_home_is_not_a_page_heading(self) -> None:
        html = _page(
            "<div class='branding'><h1><a href='/'>Example Firm LLP</a></h1></div>",
            _NAV,
            f"<div id='content'><div class='wysiwyg'><h2>Jordan Example</h2>{_BIO}</div></div>",
            _FOOTER,
        )
        text = serialize_text(html_to_document(html))
        assert "Example Firm LLP" not in text
        assert "Biography paragraph 0" in text

    def test_heading_inside_navigation_or_footer_is_ignored(self) -> None:
        html = _page(
            "<nav><h1>Browse the site</h1></nav>",
            f"<div id='content'><div class='wysiwyg'>{_BIO}</div></div>",
            "<footer><h1>Contact the firm</h1></footer>",
        )
        text = serialize_text(html_to_document(html))
        assert "Browse the site" not in text
        assert "Contact the firm" not in text

    def test_nearest_of_two_headings_is_used_once(self) -> None:
        # Mobile and desktop copies of the heading block.
        html = _page(
            "<div class='mobile-only'><h1>Jordan Example</h1><p>Mobile copy.</p></div>",
            "<div id='content'><div class='desktop-header'><h1>Jordan Example</h1>"
            f"<p>Desktop copy.</p></div><div class='wysiwyg'>{_BIO}</div></div>",
        )
        root = extract_content_l3(html)
        assert root is not None
        text = root.text_content()
        assert text.count("Jordan Example") == 1
        assert "Desktop copy." in text
        assert "Mobile copy." not in text

    def test_chrome_between_heading_and_region_is_skipped(self) -> None:
        html = _page(
            "<div id='content'><div class='page-header'><h1>Jordan Example</h1></div>"
            "<nav class='breadcrumb'><a href='/'>Home</a> <a href='/people'>People</a></nav>"
            "<div class='share-widget'><a href='/share'>Share this page</a></div>"
            "<div class='summary'><p>Senior Associate, Disputes.</p></div>"
            f"<div class='body-wrap'><div class='wysiwyg'>{_BIO}</div></div></div>"
        )
        text = serialize_text(html_to_document(html))
        assert "Jordan Example" in text
        assert "Senior Associate, Disputes." in text
        assert "People" not in text
        assert "Share this page" not in text

    def test_filter_facets_between_heading_and_results_are_skipped(self) -> None:
        facets = "".join(f"<div class='option'>Filter option {i}</div>" for i in range(150))
        doc = lxml_html.document_fromstring(
            _page(
                "<div id='content'><div class='intro'><h1>Our team</h1></div>"
                f"<div class='filters'>{facets}</div>"
                f"<div class='results'><div class='cards'>{_BIO}</div></div></div>"
            )
        )
        region = doc.body.find_class("cards")[0]
        parts = with_primary_heading([region], doc.body)
        assert [p.get("class") for p in parts] == ["intro", "cards"]

    def test_second_copy_of_the_content_is_not_added(self) -> None:
        # One copy of the heading block and of the text per screen size.
        doc = lxml_html.document_fromstring(
            _page(
                "<div id='content'>"
                "<div class='hero'><h1>Jordan Example</h1><p>Senior Associate</p></div>"
                "<div class='hero-narrow'><h1>Jordan Example</h1><p>Senior Associate</p></div>"
                f"<div class='accordion-narrow'>{_BIO}</div>"
                "<div class='summary'><p>A summary that appears once on the page.</p></div>"
                f"<div class='tabs-wide'><div class='wysiwyg'>{_BIO}</div></div>"
                "</div>"
            )
        )
        region = doc.body.find_class("wysiwyg")[0]
        parts = with_primary_heading([region], doc.body)
        assert [p.get("class") for p in parts] == ["hero", "summary", "wysiwyg"]

    def test_added_blocks_do_not_count_toward_the_region_size(self) -> None:
        # html_to_document falls back to a wider region when the chosen one
        # is a fragment; a heading block must not hide that.
        doc = lxml_html.document_fromstring(
            _page(
                "<div id='content'><div class='hero'><h1>Jordan Example</h1>"
                "<p>Senior Associate in the disputes group</p></div>"
                "<div class='wrap'><div class='wysiwyg'><p>Four words of text.</p></div></div>"
                "</div>"
            )
        )
        region = doc.body.find_class("wysiwyg")[0]
        parts = with_primary_heading([region], doc.body)
        root = _wrap_parts(parts, added=len(parts) - 1)
        assert "Jordan Example" in root.text_content()
        assert region_word_count(root) == 4
        assert region_word_count(region) == 4

    def test_table_row_regions_are_left_alone(self) -> None:
        doc = lxml_html.document_fromstring(
            _page(
                "<h1>Docket</h1><table><tbody>"
                "<tr><td>1</td><td>Complaint</td></tr><tr><td>2</td><td>Answer</td></tr>"
                "</tbody></table>"
            )
        )
        rows = doc.body.findall(".//tr")
        assert with_primary_heading(rows, doc.body) == rows


class TestContentScopeHasAnEffect:
    """``content_scope`` selects one of three behaviours; see the docstring."""

    def test_strict_middle_and_permissive_differ(self) -> None:
        html = _page(
            _NAV,
            "<div id='content'><div class='wrap'>"
            f"<div class='lead'><p>{'Lead summary sentence, with detail. ' * 6}</p></div>"
            f"<div class='wysiwyg'>{_BIO}</div>"
            "</div><div class='aside-note'><p>Unrelated short note.</p></div></div>",
            _FOOTER,
        )
        strict = extract_content_l3(html, content_scope=0.0, include_heading=False)
        wide = extract_content_l3(html, content_scope=1.0, include_heading=False)
        assert strict is not None
        assert wide is not None
        assert len(wide.text_content()) > len(strict.text_content())
        assert "Biography paragraph 0" in strict.text_content()
