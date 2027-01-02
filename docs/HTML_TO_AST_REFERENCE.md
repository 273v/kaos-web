# HTML to ContentDocument AST: Edge Cases and Reference Guide

Reference patterns for `kaos_web/extract/html_to_ast.py`. These patterns are derived from
analyzing turndown (JS), JohannesKaufmann/html-to-markdown (Go), Defuddle (JS),
readability-lxml (Python), htmd (Rust), alea-markdown-python, and markdownify (Python).

None of these libraries are dependencies — they produce markdown strings, not typed AST.
We produce `kaos-content` `ContentDocument` with `Block`/`Inline` nodes and provenance.
But the edge cases are the same.

---

## HTML Element to AST Node Mapping

### Block Elements

| HTML | AST Node | Notes |
|------|----------|-------|
| `<h1>`-`<h6>` | `Heading(depth=N)` | Depth from tag number |
| `<p>` | `Paragraph` | Collapse internal whitespace |
| `<ul>` | `BulletList` | |
| `<ol>` | `OrderedList(start=N)` | Preserve `start` attribute |
| `<li>` | `ListItem` | May contain nested lists |
| `<blockquote>` | `BlockQuote` | Recursive (may contain any blocks) |
| `<pre><code>` | `CodeBlock(language=...)` | Extract language from `class="language-*"` |
| `<pre>` (no code) | `CodeBlock` | Preserve whitespace verbatim |
| `<table>` | `Table` | Structured cells, not string formatting |
| `<hr>` | `ThematicBreak` | |
| `<figure>` | `Figure` | With optional `figcaption` |
| `<dl>` | `DefinitionList` | `<dt>` → term, `<dd>` → definition |
| `<div>` | Transparent or `Div` | See semantic handling below |
| `<section>` | Transparent | Process children |
| `<article>` | Transparent | Process children (after readability) |

### Inline Elements

| HTML | AST Node | Notes |
|------|----------|-------|
| `<strong>`, `<b>` | `Strong` | |
| `<em>`, `<i>` | `Emphasis` | |
| `<code>` | `Code` | Not inside `<pre>` |
| `<a href="...">` | `Link(target=url)` | Resolve relative URLs |
| `<img>` | `Image(target=src)` | Check data-src for lazy-load |
| `<br>` | `LineBreak` | |
| `<s>`, `<del>`, `<strike>` | `Strikethrough` | |
| `<sub>` | `RawInline(format="html")` | No markdown equivalent |
| `<sup>` | `RawInline(format="html")` | No markdown equivalent |
| `<span>` | Transparent | Process children |

### Elements to Strip (after readability pass)

| HTML | Action |
|------|--------|
| `<script>`, `<style>`, `<noscript>` | Remove entirely |
| `<nav>`, `<footer>`, `<header>` | Remove (handled by readability) |
| `<aside>` | Remove (handled by readability) |
| `<form>`, `<input>`, `<select>`, `<textarea>` | Remove |
| `<iframe>`, `<embed>`, `<object>` | Remove |
| `<svg>` | Remove (or extract alt text if available) |
| `<button>` | Remove |

---

## Edge Cases

### 1. Block Inside Inline (Invalid HTML, Common in the Wild)

```html
<a href="/page"><h2>Heading</h2></a>
<a href="/page"><div>Block content</div></a>
```

**Solution**: Invert the nesting. The block element becomes the outer node, the link
becomes an inline within it.

```
Heading(depth=2, content=[Link(target="/page", content=[Text("Heading")])])
```

**Reference**: JohannesKaufmann Go library explicitly handles this case.

### 2. Redundant Nesting

```html
<b><b><b>text</b></b></b>
<em><em>also text</em></em>
```

**Solution**: Collapse to single AST node. When entering a `Strong` and the current
context is already inside a `Strong`, don't create a new one.

### 3. Whitespace Inside Emphasis

```html
<em> text </em>
<strong> bold </strong>
```

**Solution**: Move leading/trailing whitespace outside the inline node.

```
[Text(" "), Emphasis([Text("text")]), Text(" ")]
```

Not:
```
[Emphasis([Text(" text ")])]
```

### 4. Empty Elements

```html
<p></p>
<strong></strong>
<a href="..."></a>
```

**Solution**: Drop empty elements. Don't produce empty AST nodes. An element is empty
if it contains no text content after whitespace collapsing.

Exception: `<br>`, `<hr>`, `<img>` are inherently empty and should be kept.

### 5. Table Structure

```html
<table>
  <thead><tr><th colspan="2">Header</th></tr></thead>
  <tbody><tr><td>A</td><td>B</td></tr></tbody>
</table>
```

**Solution**: Store colspan/rowspan in the `Table` AST node's cell metadata. The AST
can represent what markdown table syntax cannot. The `serialize_markdown()` serializer
decides how to render (e.g., duplicate cell content across spanned positions, or fall
back to HTML passthrough).

Missing `<thead>`: Infer header from first row if all cells are `<th>`.

### 6. Code Block Language Detection

```html
<pre><code class="language-python">...</code></pre>
<pre><code class="highlight-js">...</code></pre>
<pre><code class="lang-rust">...</code></pre>
<pre data-lang="go">...</pre>
```

**Solution**: Check class for patterns: `language-*`, `lang-*`, `highlight-*`.
Also check `data-lang` attribute. Strip `language-`/`lang-`/`highlight-` prefix.

### 7. Lazy-Loaded Images

```html
<img data-src="/real.jpg" src="/placeholder.gif">
<img data-lazy-src="/real.jpg" src="">
<img loading="lazy" src="/real.jpg">
```

**Solution**: Check attributes in priority order:
1. `data-src`
2. `data-lazy-src`
3. `data-original`
4. `src`

Skip if src is a data URI placeholder (`data:image/gif;base64,...` with tiny size).

### 8. Relative URL Resolution

```html
<a href="/page">Link</a>
<a href="../other">Other</a>
<img src="images/photo.jpg">
```

**Solution**: Resolve all relative URLs against the page's base URL (from `<base href>`
tag or the fetch URL). Store resolved absolute URLs in AST nodes. The base URL is
available in provenance.

Use `urllib.parse.urljoin(base_url, relative_url)`.

### 9. Dangerous URIs

```html
<a href="javascript:alert(1)">Click</a>
<a href="data:text/html,...">Data</a>
<img src="javascript:void(0)">
```

**Solution**: Strip links with `javascript:` scheme. Strip `data:` URIs for links
(but allow `data:image/*` for inline images if needed). Only allow `http:`, `https:`,
`mailto:`, `tel:` schemes in Link nodes.

### 10. Whitespace Handling

**Inside `<pre>`**: Preserve exactly as-is, including newlines and spaces.
Strip one leading newline (per HTML spec, browsers do this).

**Everywhere else**: Collapse runs of whitespace to single space. Trim leading/trailing
whitespace from paragraph content. Convert `&nbsp;` to regular space (unless preserving
layout matters).

**Between blocks**: Don't produce extra whitespace between block elements — the
serializer handles inter-block spacing.

### 11. HTML Entities

lxml handles entity decoding automatically (`&amp;` → `&`, `&#8220;` → `"`).
The AST stores Unicode text, not entities. No special handling needed.

### 12. Definition Lists

```html
<dl>
  <dt>Term</dt>
  <dd>Definition</dd>
  <dt>Another term</dt>
  <dd>First definition</dd>
  <dd>Second definition</dd>
</dl>
```

**Solution**: Map to kaos-content `DefinitionList` node. This is one of kaos-content's
advantages over plain markdown — the AST can represent definition lists natively, and
`serialize_markdown()` renders them in deflist syntax.

### 13. Math Content

```html
<span class="math" data-latex="E = mc^2">E = mc²</span>
<script type="math/tex">E = mc^2</script>
<math xmlns="http://www.w3.org/1998/Math/MathML">...</math>
```

**Solution**: Check for `data-latex` attribute first (MathJax/KaTeX pages often include
this). Store as `RawInline(format="latex", text="E = mc^2")` or
`RawBlock(format="latex", ...)` for display math.

If no `data-latex`, extract text content as fallback.

### 14. Linked Images

```html
<a href="/page"><img src="/photo.jpg" alt="Photo"></a>
```

**Solution**: `Link(target="/page", content=[Image(target="/photo.jpg", alt="Photo")])`.

If the link contains only an image (no other text), this is the standard pattern.
If the link contains an image plus text, both are children of the Link inline.

### 15. Content Split Across Cousin Block Wrappers (CMS Pages)

```html
<main>
  <div class="block"><div class="node__content">
    <div class="field--summary"><div class="field__item">Fast Facts ...</div></div>
    <div class="field--highlights"><div class="field__item">Highlights ...</div></div>
    <section class="view--recommendations">Recommendations ...</section>
  </div></div>
</main>
```

A CMS renders each content region into its own block wrapper. The regions are
therefore **cousins**, not siblings: the summary, the body and the
recommendations share a grandparent, and nothing shares a parent.

Readability scores the densest single region — here the highlights
`field__item` — and returns it. Peer merging that only considers literal
siblings finds nothing to add, at any `content_scope`, because the regions that
belong were never siblings to begin with.

**Solution**: `_select_peer_regions` walks up from the core region and gathers
the regions that are *children of* each ancestor in turn, stopping at `<main>`
or `[role=main]` and never climbing above `<body>`.
`_MAX_PEER_ANCESTOR_LEVELS = 2` bounds the walk: one level is the literal-sibling
predicate the function always used, two reaches cousins.

Two boundaries matter, and both were wrong in the first version of this fix:

- The walk gathers **at** `<body>` and `<main>` before stopping. Excluding them
  drops every peer of a core region whose parent they are — which is any page
  with no wrapper element, and any bare fragment, since lxml synthesises
  `<html>/<body>` around one.
- The `<main>` stop is tested on the **core region** as well as on each ancestor.
  Testing it only on the ancestor means a core region that *is* `<main>` starts
  the walk at main's parent and gathers from outside it — precisely where the
  markup is most explicit about the boundary.

Levels gather children of one ancestor rather than all its descendants, so level
1 is byte-identical to the pre-change behaviour: verified across the 35 corpus
pages below plus the 11 HTML fixtures in `tests/fixtures/`, at five
`content_scope` values — 230 comparisons, 0 differences.

The bound is measured. Against trafilatura (`include_tables=True`,
`include_comments=False`) as reference, over 20 government report pages and 15
news articles, at `content_scope=0.5`.

**Metric**: word-multiset overlap. Both texts are lowercased and split on `\w+`
into multisets; recall is the share of the reference's words recovered,
precision the share of extracted words that appear in the reference. This is
deliberately stated because the numbers are metric-dependent — a line-level
metric scores the same runs differently, chiefly because `text_content()` emits
long run-together lines that rarely match a reference line verbatim.

| levels | report recall | report precision | article recall | article precision |
|---|---|---|---|---|
| 1 (siblings only) | 71.9% | 100.0% | 96.9% | 82.4% |
| **2 (cousins)** | **98.4%** | 95.6% | 96.9% | 82.4% |
| 3 | 98.4% | 95.6% | 96.9% | 82.4% |
| 5 | 98.4% | 93.7% | 96.9% | 82.4% |

Two recovers essentially all of the reference content on report pages, against
roughly seven tenths at one level, and leaves article extraction byte-identical
at every scope. Three measures the same as two, because the walk usually halts
at `<main>` or `<body>` before it could spend a third level.

The bound still earns its place at the far end: by five levels the walk does
reach past the content and report precision falls from 95.6% to 93.7%. Two is
the smallest bound that buys the whole gain, and the ceiling is what stops the
walk on a page deep enough not to hit `<main>` or `<body>` first.

The page title sits further up still and below the peer floor, so the peer
merge does not reach it. It is added separately as the primary heading (edge
case 17).

**Fixture**: `tests/fixtures/readability/cms_block_layout.html`.

### 16. Overlays: Modal Dialogs, Consent Banners, Hidden Menus

```html
<body>
  <div id="content">... the page ...</div>
  <div class="modal" id="policy" aria-hidden="true">
    <div role="dialog" aria-modal="true">... a long policy text ...</div>
  </div>
</body>
```

A site-wide modal is markup on every page and is often the longest text on it,
so region scoring selects it. Overlays are excluded before a region is chosen
(`find_hidden_overlays` in `kaos_web/extract/readability.py`):

| Removed | Where |
|---|---|
| Cookie / consent containers (vendor and role names at the start of the id or a class token) | anywhere |
| Dialogs: `role="dialog"` / `"alertdialog"`, `aria-modal="true"`, `<dialog>` without `open` | outside `<main>`, `[role=main]`, `<article>` |
| Hidden **and** named like an overlay (modal, popup, lightbox, drawer, ...) | outside `<main>`, `[role=main]`, `<article>` |
| Hidden `<nav>` / `role="navigation"` / `role="menu"` | outside `<main>`, `[role=main]`, `<article>` |

"Hidden" means `aria-hidden="true"`, the `hidden` attribute (not
`hidden="until-found"`), or inline `display:none` / `visibility:hidden`.
Stylesheets are not consulted.

**Hidden alone is not a reason to remove.** Accordion and "read more" bodies,
inactive tab panels and server-streamed segments (`<div hidden id="S:0">`) are
hidden the same way and hold real content, so a hidden subtree needs a second
sign that it is an overlay. An element that holds the declared content is never
removed, and nothing is removed when that would leave under 200 characters.

The learned extractor scores every node with the overlays still in the tree and
removes them afterwards: several features depend on a node's position among all
candidates, and the other nodes must score as they did before.

**Option**: `remove_overlays=False` on `html_to_document`, `extract_content_l3`
and `extract_content`.

### 17. The Primary Heading Sits Outside the Chosen Region

```html
<div id="content">
  <div class="page-header"><h1>Title</h1><p>Sub-title</p></div>
  <div class="container"><div class="body">... long prose ...</div></div>
</div>
```

Region scoring rewards long prose, so the region is the body text and the
block holding the `<h1>` is left out. `with_primary_heading` widens the region
to the nearest ancestor `A` that holds both, along the path between them only:

- the **heading block**: the child of `A` that holds the `<h1>`, narrowed
  toward the `<h1>` while it overlaps the region, holds `<nav>` / `<footer>` /
  `<aside>` / `<form>`, exceeds 1,500 characters or 12 page links, or repeats
  the region's text;
- the children of `A` **between** the heading block and the region, except
  navigation, footers, asides, forms, blocks named like page chrome, link
  menus, large blocks with almost no running text (filter facets), and
  second copies of the heading or of text already chosen;
- the region.

The heading is the `<h1>` nearest the region. An `<h1>` inside `<nav>` /
`<footer>` / `<aside>`, or one that only links to the site root, is not a page
heading. Nothing is added when the region already holds an `<h1>`, when it is
made of table rows or list items, or when the heading follows the region.
A `<header>` on the path to the added heading is renamed `<div>` so the walker
does not drop it as page chrome.

`html_to_document` judges the region's size (the 50-word fallback guard)
without the added blocks.

**Option**: `include_heading=False`. Not applied at `content_scope <= 0.05`.

### 18. What `content_scope` Does

| `content_scope` | Region |
|---|---|
| `<= 0.05` | the core region alone |
| between | the core region, up to two peer regions, the heading block |
| `>= 0.95` | the core region's parent container, the heading block |

The value also sets the score thresholds used to find the core region, so two
values in the same band can still differ. It has no effect when the region
comes from a fallback: the declared `<main>`, heuristic readability, a semantic
container or the whole body. Pages with one dominant region give the same
output at every value in a band.

---

## Reference Libraries

These are NOT dependencies — they are references for how specific patterns are handled.

| Library | URL | License | Best reference for |
|---------|-----|---------|-------------------|
| **JohannesKaufmann/html-to-markdown** | [GitHub](https://github.com/JohannesKaufmann/html-to-markdown) | MIT | Smart escaping (`ESCAPING.md`), relative URL resolution, block-in-inline |
| **turndown** | [GitHub](https://github.com/mixmark-io/turndown) | MIT | Rule architecture, GFM plugin patterns |
| **Defuddle** | [GitHub](https://github.com/kepano/defuddle) | MIT | Content cleaning, math/code normalization, mobile CSS detection |
| **readability-lxml** | [GitHub](https://github.com/buriy/python-readability) | Apache 2.0 | Readability scoring algorithm (~300 lines) |
| **alea-markdown-python** | [GitHub](https://github.com/alea-institute/alea-markdown-python) | MIT | Normalizer patterns, size-aware parsing |
| **htmd** | [GitHub](https://github.com/letmutex/htmd) | Apache 2.0 | Rust HTML→markdown, tag handler patterns |
| **markdownify** | [GitHub](https://github.com/matthewwithanm/python-markdownify) | MIT | Table handling, heading styles, inline formatting |
| **html-to-markdown** (kreuzberg) | [GitHub](https://github.com/kreuzberg-dev/html-to-markdown) | MIT | Rust-powered, preprocessing options, visitor pattern |
| **Pandoc** | [pandoc.org](https://pandoc.org/) | GPL v2+ | Definition lists, math, footnotes, grid tables (reference only, not compatible license) |
