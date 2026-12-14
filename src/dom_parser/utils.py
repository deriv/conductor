"""Content extraction, Markdown conversion, and safety guards.

Implements the happy-path Readability extraction plus a regex-based
HTML-to-Markdown fallback, with lightweight size / nesting-depth
checks to avoid stack-overflow on pathological HTML.
"""

import html as _html_mod
import re
from typing import Any, Literal

from src.logging import get_logger

from .visibility import sanitize_html, strip_invisible_unicode

logger = get_logger(__name__)

MAX_HTML_SIZE = 1_000_000
MAX_NESTING_DEPTH = 3_000

_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
        # Obsolete/removed void elements — included so the nesting-depth
        # guard does not inflate depth counts when parsing legacy HTML.
        "basefont",
        "bgsound",
        "command",
        "isindex",
        "keygen",
        "nextid",
        "spacer",
    }
)

ExtractMode = Literal["text", "markdown"]

_readability_cls: type | None = None

# Matches any opening (non-void) tag that carries a data-adk-id attribute.
# Group 1 = full opening tag, Group 2 = ref value (e.g. "e5").
_ADK_ID_RE = re.compile(
    r'(<[^/!>][^>]*\bdata-adk-id=["\']([^"\']+)["\'][^>]*>)',
    re.IGNORECASE,
)

# Detects CSS heading-size classes used in OutSystems / web-app frameworks
# (e.g. class="font-size-h2" instead of an actual <h2> element).
_HEADING_CLS_RE = re.compile(r"\bfont-size-h([1-6])\b", re.IGNORECASE)

# ARIA roles the agent can *interact* with (click, type, select, etc.).
# Covers both native-element roles and virtual widget roles so that
# div/span surrogates are captured alongside <button>, <a>, etc.
_INTERACTIVE_ROLES = frozenset(
    {
        # Actions
        "button",
        "link",
        # Toggle / selection
        "checkbox",
        "radio",
        "switch",
        "menuitemcheckbox",
        "menuitemradio",
        # Navigation / menus
        "tab",
        "menuitem",
        "option",
        "treeitem",
        # Value inputs
        "combobox",
        "listbox",
        "slider",
        "spinbutton",
        "scrollbar",
        "searchbox",
        # Container widgets (emit label/state, recurse into children)
        "tree",
        "tablist",
        "toolbar",
        "menu",
        "menubar",
        "radiogroup",
        "grid",
        "treegrid",
        # Grid / table clickable cells and rows
        "gridcell",
        "row",
        "rowheader",
        "columnheader",
        "cell",
        # Clickable list items (e.g. card lists, result items)
        "listitem",
        # Infinite-scroll feed (more items can be loaded)
        "feed",
    }
)

# ARIA roles that carry *informational* UI state worth including in the
# snapshot (dialogs, alerts, live regions, landmarks …).
_INFORMATIONAL_ROLES = frozenset(
    {
        "dialog",
        "alertdialog",
        "alert",
        "status",
        "log",
        "timer",
        "tooltip",
        "note",
        "progressbar",
        "meter",
        "banner",
        "navigation",
        "main",
        "complementary",
        "contentinfo",
        "region",
        "search",
        # Tab content panel
        "tabpanel",
        # Labelled group of controls (ARIA equivalent of <fieldset>)
        "group",
        # ARIA list / item
        "list",
        "listitem",
        # ARIA image / math / figure
        "img",
        "math",
        "figure",
        # Scrolling live region
        "marquee",
    }
)

# ARIA roles that are purely decorative — skip them entirely.
_PRESENTATION_ROLES = frozenset({"none", "presentation"})

# Container tags that are structural and should not be emitted standalone
# in the final ref sweep unless they carry an aria-label.
_CONTAINER_TAGS = frozenset(
    {
        "div",
        "span",
        "section",
        "article",
        "main",
        "aside",
        "nav",
        "header",
        "footer",
        "form",
        "ul",
        "ol",
        "li",
        "fieldset",
        "details",
        "dialog",
        "hgroup",
        "picture",
        "map",
        "menu",
        "figure",
        "dl",
        # Deprecated block containers — treated as structural when hidden/inert
        "center",
        "dir",
        "marquee",
    }
)


def _table_to_markdown(table_el: "Any") -> str:
    """Convert a ``<table>`` element to a Markdown table string.

    Extracts ``<tr>`` rows containing ``<th>`` / ``<td>`` cells and renders
    them as a GitHub-Flavoured Markdown table.  Returns an empty string when
    no rows are found.
    """
    rows: list[list[str]] = []
    for tr in table_el.find_all("tr"):
        cells: list[str] = []
        for cell in tr.find_all(["th", "td"]):
            text = cell.get_text(separator=" ", strip=True)
            # Collapse internal whitespace; escape pipe chars.
            text = re.sub(r"\s+", " ", text).replace("|", "\\|")
            cells.append(text)
        if any(c.strip() for c in cells):
            rows.append(cells)

    if not rows:
        return ""

    col_count = max(len(r) for r in rows)
    padded = [r + [""] * (col_count - len(r)) for r in rows]

    header = padded[0]
    separator = ["---"] * col_count
    body = padded[1:]

    md_rows = (
        ["| " + " | ".join(header) + " |"]
        + ["| " + " | ".join(separator) + " |"]
        + ["| " + " | ".join(row) + " |" for row in body]
    )
    return "\n".join(md_rows)


def _inject_ref_text_markers(html_str: str) -> str:
    """Insert ``[eN]`` text immediately after every opening tag that has a
    ``data-adk-id`` attribute so the ref survives both the Readability pass
    (which strips attributes) and the final tag-stripping step.

    Example::

        <button data-adk-id="e5">Submit</button>
        →
        <button data-adk-id="e5">[e5] Submit</button>
    """
    return _ADK_ID_RE.sub(lambda m: f"{m.group(1)}[{m.group(2)}] ", html_str)


# ------------------------------------------------------------------
# Mapping from HTML tag name → descriptive component name for the
# accessibility-tree output.  Elements missing from this map fall back
# to their ARIA role or to the tag name itself.
# ------------------------------------------------------------------
_TAG_TO_COMPONENT: dict[str, str] = {
    # ── Document root / metadata (rarely seen in <body>, but complete) ────
    "html": "document",
    "body": "document",
    # ── Sectioning / landmarks ────────────────────────────────────────────
    "nav": "navigation",
    "main": "main",
    "aside": "complementary",
    "header": "banner",
    "footer": "contentinfo",
    "section": "region",
    "article": "article",
    "search": "search",
    "form": "form",
    "hgroup": "heading-group",
    # ── Headings ──────────────────────────────────────────────────────────
    "h1": "heading",
    "h2": "heading",
    "h3": "heading",
    "h4": "heading",
    "h5": "heading",
    "h6": "heading",
    # ── Text / content blocks ─────────────────────────────────────────────
    "p": "paragraph",
    "blockquote": "blockquote",
    "pre": "code",
    "address": "address",
    "figcaption": "figcaption",
    "div": "section",
    "span": "text",
    # ── Lists ─────────────────────────────────────────────────────────────
    "ul": "list",
    "ol": "list",
    "li": "listitem",
    "dl": "definition-list",
    "dt": "term",
    "dd": "definition",
    "menu": "menu",
    "menuitem": "menuitem",
    # ── Tables ────────────────────────────────────────────────────────────
    "table": "table",
    "thead": "rowgroup",
    "tbody": "rowgroup",
    "tfoot": "rowgroup",
    "tr": "row",
    "th": "columnheader",
    "td": "cell",
    "caption": "caption",
    # ── Forms ─────────────────────────────────────────────────────────────
    "input": "input",
    "textarea": "textarea",
    "select": "combobox",
    "option": "option",
    "optgroup": "group",
    "fieldset": "group",
    "legend": "legend",
    "label": "label",
    "output": "output",
    "datalist": "listbox",
    "progress": "progressbar",
    "meter": "meter",
    # ── Buttons / links ───────────────────────────────────────────────────
    "button": "button",
    "a": "link",
    # ── Media / embedded ──────────────────────────────────────────────────
    "img": "img",
    "picture": "img",
    "figure": "figure",
    "video": "video",
    "audio": "audio",
    "canvas": "canvas",
    "svg": "img",
    "iframe": "iframe",
    "object": "object",
    "embed": "embed",
    "map": "img-map",
    "area": "link",
    # ── Inline semantics ──────────────────────────────────────────────────
    "strong": "strong",
    "b": "strong",
    "em": "emphasis",
    "i": "emphasis",
    "u": "underline",
    "s": "deletion",
    "del": "deletion",
    "ins": "insertion",
    "mark": "mark",
    "code": "code",
    "kbd": "keyboard",
    "samp": "samp",
    "var": "variable",
    "abbr": "abbreviation",
    "dfn": "term",
    "q": "quotation",
    "cite": "citation",
    "time": "time",
    "small": "note",
    "sub": "subscript",
    "sup": "superscript",
    "ruby": "ruby",
    "rt": "annotation",
    "rp": "annotation",
    "rb": "ruby-base",
    "data": "data",
    "bdi": "text-isolated",
    "bdo": "text-override",
    # ── Disclosure / dialog ───────────────────────────────────────────────
    "details": "group",
    "summary": "button",
    "dialog": "dialog",
    # ── Thematic / line breaks ────────────────────────────────────────────
    "hr": "separator",
    "br": "line-break",
    # ── MathML ────────────────────────────────────────────────────────────
    "math": "math",
    # ── Deprecated / legacy (still rendered by browsers) ──────────────────
    # Inline semantics
    "acronym": "abbreviation",  # deprecated alias for <abbr>
    "big": "text",  # deprecated inline size increase
    "nobr": "text",  # non-standard no-break wrapper
    "strike": "deletion",  # deprecated strikethrough (like <s>/<del>)
    "tt": "code",  # deprecated teletype/monospace
    # Block / flow
    "center": "section",  # deprecated block-centering container
    "dir": "list",  # deprecated directory list (like <ul>)
    "marquee": "marquee",  # scrolling-text container
    "font": "text",  # deprecated font-styling element
    # Preformatted text (both predate or alias <pre>)
    "listing": "code",
    "xmp": "code",
    "plaintext": "code",
    # Fallback content sections
    "noframes": "section",  # fallback for frameset pages
    "noembed": "section",  # fallback for non-embed browsers
    # Ancient image / form aliases
    "image": "img",  # ancient alias for <img>
    "command": "button",  # deprecated menu command element
    # Ruby annotation container
    "rtc": "annotation",  # ruby text container (<rt>/<rp> already mapped)
    # ── Experimental / cutting-edge ───────────────────────────────────────
    "portal": "iframe",  # experimental embedded browsing context
    "fencedframe": "iframe",  # Chromium privacy-preserving nested context
    "geolocation": "input",  # new interactive geolocation element
    "selectedcontent": "option",  # mirrors selected <option> in styled <select>
}

# Tags whose subtree contains no useful content and should be skipped
_SKIP_TAGS = frozenset(
    {
        "script",
        "style",
        "noscript",
        "head",
        "meta",
        "link",
        "title",
        "template",
        "source",
        "track",
        "col",
        "colgroup",
        "param",
        "wbr",
        "slot",
        # Metadata / navigation — void, no visible content
        "base",
        # Legacy frameset — content lives in external documents
        "frame",
        "frameset",
        # Obsolete shadow DOM v0 insertion points (superseded by <slot>)
        "content",
        "shadow",
        # Removed/obsolete void elements with no visible output
        "keygen",
        "isindex",
        "spacer",
        "basefont",
        "nextid",
        "bgsound",
    }
)


def _extract_accessibility_tree(
    html_str: str,
    frames: list[dict[str, Any]] | None = None,
) -> str:  # noqa: C901
    """Extract an indented accessibility-tree representation of the page.

    Every emitted node has the format::

        componentName "visible text" [ref=eN] [state=…]

    Indentation (2 spaces per level) conveys parent-child relationships.
    Component names are *never* ``generic`` — they resolve to a semantic
    name from the ARIA role, the HTML tag name, or a derived description.

    When *frames* is provided it must be a list of child-frame snapshots as
    returned by the browser server (each entry has ``iframeRef``, ``url``,
    and ``html``).  Whenever an ``<iframe>`` element is encountered and its
    ``data-adk-id`` matches a frame entry, the frame's accessibility tree is
    inlined one indentation level deeper.
    """
    try:
        from bs4 import BeautifulSoup, NavigableString, Tag  # type: ignore[import]
    except ImportError:
        return ""

    soup = BeautifulSoup(html_str, "html.parser")

    # Build a lookup dict from iframe ref → frame entry so the _walk closure
    # can resolve child frame content in O(1).  Keys are raw data-adk-id values
    # (e.g. "e5"), matching what the browser server stores in iframeRef.
    frames_by_ref: dict[str, dict[str, Any]] = {
        entry["iframeRef"]: entry for entry in (frames or []) if entry.get("iframeRef")
    }

    for noise in soup.find_all(_SKIP_TAGS):
        noise.decompose()

    # Build label_map: input-id → human label text.
    label_map: dict[str, str] = {}
    for lbl in soup.find_all("label"):
        for_id = lbl.get("for", "")
        if not for_id:
            continue
        parts: list[str] = []
        for child in lbl.descendants:
            if isinstance(child, NavigableString):
                t = str(child).strip()
                if t:
                    parts.append(t)
            elif isinstance(child, Tag) and child.name in (
                "input",
                "button",
                "select",
                "textarea",
            ):
                break
        if parts:
            label_map[for_id] = " ".join(parts)

    lines: list[str] = []

    def _component_name(el: Tag) -> str:
        """Resolve a descriptive component name — never 'generic'.

        Resolution order:
        1. Explicit ARIA ``role`` attribute (if not presentational).
        2. CSS-class heading (``font-size-h2`` etc. on span/div/p).
        3. ``_TAG_TO_COMPONENT`` map (covers every standard HTML5 element).
        4. ``<input>`` type-specific logic (hidden → skip, submit → button, …).
        5. Custom elements (hyphenated tag names) → use the tag name itself.
        6. **Fallback** → the raw tag name (ensures no element ever becomes
           "generic" or empty-string for visible content).
        """
        role = el.get("role", "")
        if role and role not in _PRESENTATION_ROLES:
            return role
        name = (el.name or "").lower()
        # CSS-class headings (e.g. font-size-h2 on span/div)
        if name in ("span", "div", "p"):
            cls_list = el.get("class", [])
            if isinstance(cls_list, list):
                for cls in cls_list:
                    if _HEADING_CLS_RE.search(cls):
                        return "heading"
        mapped = _TAG_TO_COMPONENT.get(name)
        if mapped is not None:
            return mapped
        # Input types → specific name
        if name == "input":
            itype = (el.get("type") or "text").lower()
            if itype == "hidden":
                return ""  # hidden inputs are invisible
            if itype in ("submit", "reset", "button", "image"):
                return "button"
            return "input"
        # Custom elements (hyphenated tag names like <my-component>)
        if "-" in name:
            return name
        # Fallback: use the raw tag name so nothing ever becomes "generic".
        return name

    def _visible_text(el: Tag) -> str:
        """Direct (non-descendant) text content, collapsed."""
        chunks: list[str] = []
        for child in el.children:
            if isinstance(child, NavigableString):
                t = str(child).strip()
                if t:
                    chunks.append(t)
        return " ".join(chunks)

    def _attrs(el: Tag, comp: str) -> list[str]:
        """Collect ref + state attributes for the node."""
        parts: list[str] = []
        ref = el.get("data-adk-id", "")
        if ref:
            parts.append(f"ref={ref}")
        # Heading level
        name = (el.name or "").lower()
        if comp == "heading":
            if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                parts.append(f"level={name[1]}")
            else:
                # Check CSS-class heading level (e.g. font-size-h2)
                css_level = el.get("aria-level", "")
                if not css_level:
                    cls_list = el.get("class", [])
                    if isinstance(cls_list, list):
                        for cls in cls_list:
                            m = _HEADING_CLS_RE.search(cls)
                            if m:
                                css_level = m.group(1)
                                break
                parts.append(f"level={css_level or '2'}")
        # Input specifics
        if name == "input":
            itype = (el.get("type") or "text").lower()
            if itype != "text":
                parts.append(f"type={itype}")
        # Required / disabled
        if el.has_attr("required") or el.get("aria-required") == "true":
            parts.append("required")
        if el.has_attr("disabled") or el.get("aria-disabled") == "true":
            parts.append("disabled")
        if el.get("aria-hidden") == "true" or el.has_attr("inert"):
            parts.append("hidden")
        # Boolean ARIA states
        if el.get("aria-expanded") == "true":
            parts.append("expanded")
        elif el.get("aria-expanded") == "false":
            parts.append("collapsed")
        if el.get("aria-checked") == "true":
            parts.append("checked")
        elif el.get("aria-checked") == "false":
            parts.append("unchecked")
        elif el.get("aria-checked") == "mixed":
            parts.append("indeterminate")
        if el.get("aria-pressed") == "true":
            parts.append("pressed")
        if el.get("aria-selected") == "true":
            parts.append("selected")
        curr = el.get("aria-current", "")
        if curr and curr not in ("false", ""):
            parts.append(f"current={curr}")
        invalid = el.get("aria-invalid", "")
        if invalid and invalid not in ("false", ""):
            parts.append("invalid")
        if el.get("aria-busy") == "true":
            parts.append("busy")
        if el.has_attr("open"):
            parts.append("open")
        # Cursor / pointer for clickable elements
        style = el.get("style", "")
        if "cursor" in style:
            import re as _re

            cursor_m = _re.search(r"cursor:\s*(\w+)", style)
            if cursor_m and cursor_m.group(1) != "auto":
                parts.append(f"cursor={cursor_m.group(1)}")
        # Value info for form inputs
        if name in ("input", "textarea", "select", "progress", "meter"):
            val = el.get("value", "") if name != "textarea" else el.get_text(strip=True)
            if name == "progress":
                now = el.get("value", "")
                max_v = el.get("max", "100") or "100"
                if now:
                    try:
                        pct = round(float(now) / float(max_v) * 100)
                        parts.append(f"value={pct}%")
                    except (ValueError, ZeroDivisionError):
                        parts.append(f"value={now}")
            elif name == "meter":
                parts.append(f"value={el.get('value', '')}")
            elif val:
                if (el.get("type") or "").lower() == "password":
                    parts.append("value=***")
                else:
                    parts.append(f'value="{val}"')
            else:
                ph = el.get("placeholder", "")
                if ph:
                    parts.append(f'placeholder="{ph}"')
        # ARIA value for sliders / spinbuttons / progressbars
        role = el.get("role", "")
        if role in ("slider", "spinbutton", "scrollbar", "progressbar"):
            now = el.get("aria-valuenow", "")
            if now:
                parts.append(f"value={now}")
                vmin = el.get("aria-valuemin", "")
                vmax = el.get("aria-valuemax", "")
                if vmin or vmax:
                    parts.append(f"min={vmin}")
                    parts.append(f"max={vmax}")
        valuetext = el.get("aria-valuetext", "")
        has_value = any(
            p.startswith("value=") or p.startswith('value="') for p in parts
        )
        if valuetext and not has_value:
            parts.append(f'value="{valuetext}"')
        return parts

    # Tags that are purely structural containers — emit only when they carry
    # a ref, an aria-label, or a meaningful role.
    _STRUCTURAL_COMPS = frozenset(
        {
            "section",
            "text",
            "document",
            "heading-group",
            "rowgroup",
            "img-map",
            "line-break",
            "text-isolated",
            "text-override",
            "ruby-base",
        }
    )
    _FLUTTER_CHROME = frozenset(
        {
            "flt-semantics",
            "flt-semantics-host",
            "flt-glass-pane",
            "flutter-view",
        }
    )

    def _should_emit(el: Tag, comp: str) -> bool:
        """Decide if this node deserves its own line in the tree."""
        if not comp:
            return False
        if comp in _FLUTTER_CHROME:
            # Role-bearing nodes resolve to button/textbox/… not these tags.
            # Unlabelled chrome is noise; keep walking children.
            return bool(el.get("aria-label") or el.get("aria-valuetext"))
        # Structural containers are only emitted when they carry a ref or label.
        if comp in _STRUCTURAL_COMPS:
            if el.get("data-adk-id") or el.get("aria-label"):
                return True
            return False
        return True

    def _walk(el: Tag, depth: int) -> None:
        if not isinstance(el, Tag):
            return

        name = (el.name or "").lower()

        # Skip hidden / inert elements (but keep ref-tagged ones, marked as hidden)
        if el.get("aria-hidden") == "true" and not el.get("data-adk-id"):
            return
        if el.has_attr("inert") and not el.get("data-adk-id"):
            return
        if el.has_attr("hidden") and not el.get("data-adk-id"):
            return
        if el.get("role") in _PRESENTATION_ROLES:
            for child in el.children:
                _walk(child, depth)
            return

        comp = _component_name(el)

        # Skip hidden inputs entirely — invisible to the user.
        if name == "input" and (el.get("type") or "text").lower() == "hidden":
            return

        # Labels with a `for` attribute are consumed by label_map and their
        # text is shown on the associated input node.  Don't emit them as
        # separate tree nodes; still recurse for any nested interactive children.
        if name == "label" and el.get("for"):
            for child in el.children:
                _walk(child, depth)
            return

        # Determine the display text for this node.
        # For leaf-ish nodes, show direct visible text.
        # For headings, buttons, links, labels — show full inner text.
        text_display = ""
        if comp in (
            "heading",
            "button",
            "link",
            "label",
            "tab",
            "menuitem",
            "option",
            "caption",
            "legend",
            "summary",
            "listitem",
            "term",
            "definition",
            "paragraph",
            "blockquote",
            "address",
            "note",
            "strong",
            "emphasis",
            "mark",
            "deletion",
            "insertion",
            "code",
            "keyboard",
            "samp",
            "variable",
            "abbreviation",
            "quotation",
            "citation",
            "time",
            "data",
            "subscript",
            "superscript",
            "ruby",
            "annotation",
            "marquee",
        ):
            text_display = el.get_text(strip=True)
        else:
            # Label from aria-label or associated <label>
            aria_label = el.get("aria-label", "")
            el_id = el.get("id", "")
            text_display = aria_label or label_map.get(el_id, "") or _visible_text(el)

        # For img-like elements, use alt text
        if comp in ("img", "figure"):
            alt = el.get("alt", "")
            aria_label = el.get("aria-label", "")
            text_display = aria_label or alt or text_display

        # SVG — suppress subtree noise
        if name == "svg":
            for desc in el.find_all(True):
                pass  # children handled by not recursing
            comp = comp or "img"
            aria_label = el.get("aria-label", "")
            title_el = el.find("title")
            text_display = aria_label or (
                title_el.get_text(strip=True) if title_el else ""
            )
            if _should_emit(el, comp):
                attr_list = _attrs(el, comp)
                attr_str = " ".join(f"[{a}]" for a in attr_list) if attr_list else ""
                text_part = f' "{text_display}"' if text_display else ""
                indent = "  " * depth
                lines.append(
                    f"{indent}{comp}{text_part}{' ' + attr_str if attr_str else ''}"
                )
            return

        # MathML — suppress sub-element noise (mi, mn, mo, mrow, etc.)
        # Emit a single "math" node using aria-label or the plain text content.
        if name == "math":
            aria_label = el.get("aria-label", "")
            annotation_el = el.find("annotation")
            text_display = (
                aria_label
                or (annotation_el.get_text(strip=True) if annotation_el else "")
                or el.get_text(strip=True)
            )
            if _should_emit(el, comp):
                attr_list = _attrs(el, comp)
                attr_str = " ".join(f"[{a}]" for a in attr_list) if attr_list else ""
                text_part = f' "{text_display}"' if text_display else ""
                indent = "  " * depth
                lines.append(
                    f"{indent}{comp}{text_part}{' ' + attr_str if attr_str else ''}"
                )
            return

        # Iframe — emit a placeholder line then recurse into the child frame's
        # content when a matching snapshot is available in frames_by_ref.
        if name == "iframe":
            attr_list = _attrs(el, comp)
            attr_str = " ".join(f"[{a}]" for a in attr_list) if attr_list else ""
            indent = "  " * depth
            lines.append(f"{indent}{comp}{' ' + attr_str if attr_str else ''}")

            raw_ref = el.get("data-adk-id", "")
            if raw_ref and frames_by_ref:
                frame_entry = frames_by_ref.get(raw_ref)
                if frame_entry:
                    try:
                        frame_html = frame_entry["html"]
                        try:
                            frame_html = sanitize_html(frame_html)
                        except Exception as e:
                            logger.debug("failed_to_sanitize_frame_html", error=e)
                        frame_soup = BeautifulSoup(frame_html, "html.parser")
                        for noise in frame_soup.find_all(_SKIP_TAGS):
                            noise.decompose()
                        frame_root = frame_soup.find("body") or frame_soup
                        for child in frame_root.children:
                            _walk(child, depth + 1)
                    except Exception as exc:
                        logger.debug("frame_parsing_failed", error=exc)
            return

        emit = _should_emit(el, comp)

        if emit:
            # Flutter CanvasKit semantics nodes (and icon-only controls) carry no
            # text of their own, so fall back to the ARIA name. Visible text still
            # wins when present — a lazy aria-label ("button") must not replace it.
            if not text_display:
                text_display = el.get("aria-label", "")
            attr_list = _attrs(el, comp)
            attr_str = " ".join(f"[{a}]" for a in attr_list) if attr_list else ""
            # Truncate very long text
            truncated = (
                text_display[:120] + "…" if len(text_display) > 120 else text_display
            )
            text_part = f' "{truncated}"' if truncated else ""
            indent = "  " * depth
            line = f"{indent}{comp}{text_part}"
            if attr_str:
                line += f" {attr_str}"
            lines.append(line)

        # Determine whether to recurse.
        # Leaf components that show their full text don't need recursion.
        leaf_comps = {
            "heading",
            "button",
            "link",
            "option",
            "caption",
            "legend",
            "paragraph",
            "blockquote",
            "address",
            "note",
            "strong",
            "emphasis",
            "mark",
            "deletion",
            "insertion",
            "code",
            "keyboard",
            "samp",
            "variable",
            "abbreviation",
            "quotation",
            "citation",
            "time",
            "data",
            "subscript",
            "superscript",
            "ruby",
            "annotation",
            "img",
            "separator",
            "progressbar",
            "meter",
            # Deprecated scrolling/preformatted elements — show text, stop recursing
            "marquee",
            "listing",
        }
        if comp in leaf_comps:
            return

        child_depth = depth + 1 if emit else depth
        for child in el.children:
            _walk(child, child_depth)

    root = soup.find("body") or soup
    for child in root.children:
        _walk(child, 0)

    # Ensure we never return a completely empty tree (e.g. SPA shell with
    # only an empty container div), so the snapshot tool always has content.
    if not lines:
        lines.append('region "(empty or loading)"')

    return "\n".join(lines)


def _extract_with_refs(html_str: str, extract_mode: ExtractMode = "markdown") -> str:
    """Extract structured page content using BeautifulSoup (document-order DFS).

    Designed for web-app / form pages where Readability (built for articles)
    fails — it strips form fields, labels, and interactive widgets.

    Supported components
    --------------------
    *Headings*: ``<h1>``–``<h6>`` and CSS-class headings (e.g. ``font-size-h2``)
    *Text*: ``<p>``, ``<blockquote>``, ``<pre>``/``<code>`` (block), ``<code>``
      (inline), ``<address>``, ``<abbr>`` (with title), ``<kbd>``,
      ``<mark>``, ``<del>``, ``<ins>``
    *Form fields*: ``<input>`` (all types: text, email, password, search,
      number, tel, url, date, time, datetime-local, month, week, color,
      range, checkbox, radio, file), ``<textarea>``, ``<select>``,
      ``<datalist>`` (autocomplete options), ``<output>``
    *Form structure*: ``<fieldset>``/``<legend>``
    *Buttons & links*: ``<button>`` (button / submit / reset), ``<a>``
    *Media*: ``<img>``, ``<figure>``/``<figcaption>``, ``<video>``,
      ``<audio>``, ``<canvas>``, ``<svg>``, ``<iframe>``
    *Data*: ``<table>`` → Markdown table, ``<dl>``/``<dt>``/``<dd>``
      (definition / key-value lists)
    *Lists*: ``<ul>``/``<ol>``/``<li>``
    *Disclosure*: ``<details>``/``<summary>``
    *Dialogs*: ``<dialog>``
    *Landmarks*: ``<nav>``, ``<main>``, ``<aside>``, ``<section>``,
      ``<article>``, ``<header>``, ``<footer>``, ``<search>``
    *Progress / gauges*: ARIA ``progressbar``, native ``<progress>``, ``<meter>``
    *Time*: ``<time>`` (datetime attribute)
    *ARIA interactive widgets*: combobox, listbox, slider, spinbutton,
      checkbox, radio, switch, tab, menuitem, treeitem, gridcell, toolbar …
    *ARIA informational regions*: dialog, alertdialog, alert, status, log,
      timer, tooltip, navigation, banner, main, region …
    *Fallback sweep*: any remaining ``data-adk-id`` element not matched above

    Every emitted line includes the component type in ``[brackets]`` and its
    ref (``[eN]``) so the agent can interact without a separate snapshot.

    Returns empty string when BeautifulSoup is unavailable.
    """
    try:
        from bs4 import BeautifulSoup, NavigableString, Tag  # type: ignore[import]
    except ImportError:
        return ""

    soup = BeautifulSoup(html_str, "html.parser")

    # Strip pure-noise tags before walking.
    for noise in soup.find_all(["script", "style", "noscript"]):
        noise.decompose()

    # Build label_map: input-id → human label text.
    # We collect NavigableString descendants of <label for="..."> while stopping
    # at any nested interactive child to avoid including its text.
    label_map: dict[str, str] = {}
    for lbl in soup.find_all("label"):
        for_id = lbl.get("for", "")
        if not for_id:
            continue
        parts: list[str] = []
        for child in lbl.descendants:
            if isinstance(child, NavigableString):
                t = str(child).strip()
                if t:
                    parts.append(t)
            elif isinstance(child, Tag) and child.name in (
                "input",
                "button",
                "select",
                "textarea",
            ):
                break
        combined = " ".join(p for p in parts if p)
        if combined:
            label_map[for_id] = combined

    lines: list[str] = []
    processed: set[int] = set()

    # Page title from <head> (shown at the top).
    title_el = soup.find("title")
    if title_el:
        t = title_el.get_text(strip=True)
        if t:
            lines.append(f"# {t}")
            processed.add(id(title_el))

    def _ref(el: "Tag") -> str:
        r = el.get("data-adk-id", "")
        return f"[{r}]" if r else ""

    def _prose_text(el: "Tag") -> str:
        """Extract visible text with proper word spacing between inline elements."""
        return " ".join(s for s in (t.strip() for t in el.strings) if s)

    def _input_line(el: "Tag") -> str:  # noqa: C901  (complexity ok for exhaustive type coverage)
        el_type = (el.get("type", "text") or "text").lower()
        if el_type == "hidden":
            return ""

        el_id = el.get("id", "")
        ref_str = _ref(el)
        label_text = label_map.get(el_id, "")
        required = el.has_attr("required")
        disabled = el.has_attr("disabled")
        ref_part = f" {ref_str}" if ref_str else ""
        req = "required" if required else "optional"

        def _line(detail: str) -> str:
            if label_text:
                return f"- **{label_text}**:{ref_part} ({detail})"
            if ref_str:
                return f"- [{el_type}]{ref_part}: ({detail})"
            return ""

        # ── button-like inputs (submit / reset / button) ───────────────────
        if el_type in ("submit", "reset", "button"):
            value = el.get("value", "")
            btn_label = label_text or value or el_type
            detail_parts = [f"input[{el_type}]"]
            if disabled:
                detail_parts.append("disabled")
            if btn_label or ref_str:
                return (
                    f"- [button]{ref_part}: **{btn_label}** ({', '.join(detail_parts)})"
                )
            return ""

        # ── image button ────────────────────────────────────────────────────
        if el_type == "image":
            alt = el.get("alt", "")
            src = el.get("src", "").split("/")[-1][:40]
            btn_label = label_text or alt or src or "image button"
            detail_parts = ["input[image]"]
            if disabled:
                detail_parts.append("disabled")
            return f"- [button]{ref_part}: {btn_label} ({', '.join(detail_parts)})"

        # ── checkbox ──────────────────────────────────────────────────────
        if el_type == "checkbox":
            state = "checked" if el.has_attr("checked") else "unchecked"
            parts = ["checkbox", state]
            if disabled:
                parts.append("disabled")
            return _line(", ".join(parts))

        # ── radio ─────────────────────────────────────────────────────────
        if el_type == "radio":
            state = "selected" if el.has_attr("checked") else "unselected"
            group = el.get("name", "")
            parts = ["radio", state]
            if group:
                parts.append(f"group: {group}")
            if disabled:
                parts.append("disabled")
            return _line(", ".join(parts))

        # ── range / slider ────────────────────────────────────────────────
        if el_type == "range":
            min_v = el.get("min", "0")
            max_v = el.get("max", "100")
            val = el.get("value", "")
            parts = [f"input[range], range: {min_v}–{max_v}"]
            if val:
                parts.append(f"value: {val}")
            if disabled:
                parts.append("disabled")
            return _line(", ".join(parts))

        # ── file upload ───────────────────────────────────────────────────
        if el_type == "file":
            accepts = el.get("accept", "")
            parts = ["input[file]", req]
            if accepts:
                parts.append(f"accepts: {accepts}")
            if el.has_attr("multiple"):
                parts.append("multiple")
            if disabled:
                parts.append("disabled")
            return _line(", ".join(parts))

        # ── color picker ──────────────────────────────────────────────────
        if el_type == "color":
            val = el.get("value", "")
            parts = ["input[color]"]
            if val:
                parts.append(f"value: {val}")
            if disabled:
                parts.append("disabled")
            return _line(", ".join(parts))

        # ── all other text-like inputs (text, email, password, search, …) ─
        comp_type = "input" if el_type == "text" else f"input[{el_type}]"
        value = el.get("value", "")
        placeholder = el.get("placeholder", "")
        # Never expose password values.
        if el_type == "password" and value:
            value = "***"
        parts = [comp_type]
        if disabled and value:
            parts.append(f"pre-filled: {value}")
        elif value:
            parts += [req, f"value: {value}"]
        elif placeholder:
            parts += [req, f"placeholder: {placeholder}"]
        else:
            parts.append(req)
        if disabled and not (disabled and value):
            parts.append("disabled")
        # ── ARIA validation state ─────────────────────────────────────────
        invalid = el.get("aria-invalid", "")
        if invalid and invalid not in ("false", ""):
            err_detail = invalid if invalid != "true" else "invalid"
            parts.append(f"error: {err_detail}")
        # ── autocomplete datalist association ─────────────────────────────
        list_id = el.get("list", "")
        if list_id:
            parts.append(f"list: #{list_id}")
        return _line(", ".join(parts))

    def _walk(node: "Tag") -> None:
        if not isinstance(node, Tag):
            return
        if id(node) in processed:
            return

        name = (node.name or "").lower()

        # ── skip structural noise ──────────────────────────────────────────
        if name in ("script", "style", "noscript", "head", "meta", "link", "title"):
            processed.add(id(node))
            return

        # ── decorative / presentational elements ──────────────────────────
        # role="none"/"presentation" means the *wrapper* carries no semantics,
        # but its children may be fully interactive — recurse, don't emit wrapper.
        # Must run before span/div text-carrier and heading checks.
        if node.get("role") in _PRESENTATION_ROLES:
            processed.add(id(node))
            for child in node.children:
                _walk(child)
            return

        # ── real heading elements ──────────────────────────────────────────
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            processed.add(id(node))
            text = node.get_text(strip=True)
            if text:
                level = int(name[1])
                r = _ref(node)
                lines.append(f"{'#' * level} {text}" + (f" {r}" if r else ""))
            return

        # ── CSS-class headings (e.g. OutSystems font-size-h2 on a <span>) ──
        if name in ("span", "div", "p"):
            cls_list = node.get("class", [])
            if isinstance(cls_list, list):
                for cls in cls_list:
                    m = _HEADING_CLS_RE.search(cls)
                    if m:
                        processed.add(id(node))
                        level = int(m.group(1))
                        text = node.get_text(strip=True)
                        if text:
                            r = _ref(node)
                            lines.append(
                                f"{'#' * level} {text}" + (f" {r}" if r else "")
                            )
                        return

        # ── <span> as text carrier (non-heading spans) ──────────────────────
        # Emit standalone meaningful text carried in <span> elements, including
        # mixed-content spans whose children are purely formatting tags
        # (strong, em, b, i, u, s, mark) with no ref-tagged descendants.
        # Spans inside buttons/links are never visited (those handlers return
        # without recursing), so double-emission is not a concern.
        if name == "span":
            r = _ref(node)
            has_child_tags = any(isinstance(c, Tag) for c in node.children)
            if not has_child_tags:
                # Leaf span: pure text node.
                text = node.get_text(strip=True)
                if r or len(text) > 5:
                    processed.add(id(node))
                    ref_part = f" {r}" if r else ""
                    lines.append(f"{text}{ref_part}")
                    return
            else:
                # Mixed span: emit if child tags are purely formatting
                # (no ref-tagged interactive descendants).
                has_interactive_desc = bool(node.find(attrs={"data-adk-id": True}))
                if not has_interactive_desc:
                    text = _prose_text(node)
                    if r or len(text) > 5:
                        processed.add(id(node))
                        for desc in node.find_all(True):
                            processed.add(id(desc))
                        ref_part = f" {r}" if r else ""
                        lines.append(f"{text}{ref_part}")
                        return
            # Has ref-tagged descendants → fall through to recurse below.

        # ── role="heading" / ARIA heading ─────────────────────────────────
        # Some frameworks render headings as <div role="heading" aria-level="2">.
        if node.get("role") == "heading":
            processed.add(id(node))
            level = int(node.get("aria-level", "2") or "2")
            level = max(1, min(level, 6))
            text = node.get_text(strip=True)
            if text:
                r = _ref(node)
                lines.append(f"{'#' * level} {text}" + (f" {r}" if r else ""))
            return

        # ── role="separator" / ARIA divider ───────────────────────────────
        if node.get("role") == "separator":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            if aria_label:
                lines.append(f"--- {aria_label} ---")
            else:
                lines.append("---")
            return

        # ── role="group" / labelled group of controls ─────────────────────
        # ARIA equivalent of <fieldset> used in custom component libraries.
        if node.get("role") == "group":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "") or node.get("aria-labelledby", "")
            ref_part = f" {r}" if r else ""
            if aria_label:
                lines.append(f"\n**{aria_label}**{ref_part} (group)")
            for child in node.children:
                _walk(child)
            return

        # ── role="tabpanel" / tab content panel ───────────────────────────
        if node.get("role") == "tabpanel":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            hidden = node.get("aria-hidden") == "true" or node.has_attr("inert")
            ref_part = f" {r}" if r else ""
            label_str = f": {aria_label}" if aria_label else ""
            state = " (hidden)" if hidden else ""
            lines.append(f"\n**tabpanel**{ref_part}{label_str}{state}")
            if not hidden:
                for child in node.children:
                    _walk(child)
            return

        # ── role="list" / ARIA list ────────────────────────────────────────
        if node.get("role") == "list":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            if aria_label:
                ref_part = f" {r}" if r else ""
                lines.append(f"\n**{aria_label}**{ref_part} (list)")
            for child in node.children:
                _walk(child)
            return

        # ── role="listitem" / ARIA list item ──────────────────────────────
        if node.get("role") == "listitem":
            r = _ref(node)
            has_interactive = bool(node.find(attrs={"data-adk-id": True}))
            if has_interactive:
                processed.add(id(node))
                for child in node.children:
                    _walk(child)
                return
            text = _prose_text(node)
            if text:
                ref_part = f" {r}" if r else ""
                lines.append(f"- {text}{ref_part}")
                processed.add(id(node))
            return

        # ── role="img" / ARIA image ────────────────────────────────────────
        if node.get("role") == "img":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "") or node.get("title", "")
            text = aria_label or node.get_text(strip=True)[:60]
            ref_part = f" {r}" if r else ""
            if text or r:
                lines.append(f"- [img]{ref_part}: {text or 'image'} (img)")
            return

        # ── role="math" / ARIA math expression ────────────────────────────
        if node.get("role") == "math":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            text = aria_label or node.get_text(strip=True)[:80]
            ref_part = f" {r}" if r else ""
            if text:
                lines.append(f"- [math]{ref_part}: {text}")
            return

        # ── role="feed" / infinite-scroll feed ────────────────────────────
        if node.get("role") == "feed":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            ref_part = f" {r}" if r else ""
            label_str = f": {aria_label}" if aria_label else ""
            busy = node.get("aria-busy") == "true"
            state = " (loading)" if busy else ""
            lines.append(f"\n**feed**{ref_part}{label_str}{state}")
            for child in node.children:
                _walk(child)
            return

        # ── role="row" / role="gridcell" — interactive grid cells ─────────
        if node.get("role") in ("row", "gridcell", "rowheader", "columnheader", "cell"):
            r = _ref(node)
            text = node.get("aria-label", "") or _prose_text(node)
            if r:
                processed.add(id(node))
                ref_part = f" {r}" if r else ""
                role_val = node.get("role", "cell")
                selected = node.get("aria-selected") == "true"
                expanded = node.get("aria-expanded") == "true"
                detail_parts = [role_val]
                if selected:
                    detail_parts.append("selected")
                if expanded:
                    detail_parts.append("expanded")
                if text:
                    lines.append(
                        f"- [{role_val}]{ref_part}: {text} ({', '.join(detail_parts)})"
                    )
                else:
                    for child in node.children:
                        _walk(child)
            else:
                for child in node.children:
                    _walk(child)
            return

        # ── progress bar (ARIA) ────────────────────────────────────────────
        if node.get("role") == "progressbar":
            processed.add(id(node))
            aria_now = node.get("aria-valuenow", "")
            aria_label = node.get("aria-label", "Progress")
            if aria_now:
                lines.append(f"Progress ({aria_label}): {aria_now}%")
            return

        # ── <input> ────────────────────────────────────────────────────────
        if name == "input":
            processed.add(id(node))
            line = _input_line(node)
            if line:
                lines.append(line)
            return

        # ── <textarea> ────────────────────────────────────────────────────
        if name == "textarea":
            processed.add(id(node))
            el_id = node.get("id", "")
            ref_str = _ref(node)
            label_text = label_map.get(el_id, "")
            value = node.get_text(strip=True)
            required = node.has_attr("required") or node.get("aria-required") == "true"
            disabled = node.has_attr("disabled")
            req = "required" if required else "optional"
            ref_part = f" {ref_str}" if ref_str else ""
            detail_parts = ["textarea", req]
            if value:
                detail_parts.append(f"value: {value}")
            if disabled:
                detail_parts.append("disabled")
            invalid = node.get("aria-invalid", "")
            if invalid and invalid not in ("false", ""):
                detail_parts.append(
                    f"error: {invalid if invalid != 'true' else 'invalid'}"
                )
            detail = ", ".join(detail_parts)
            if label_text:
                lines.append(f"- **{label_text}**:{ref_part} ({detail})")
            elif ref_str:
                lines.append(f"- [textarea]{ref_part}: ({detail})")
            return

        # ── <select> ──────────────────────────────────────────────────────
        if name == "select":
            processed.add(id(node))
            el_id = node.get("id", "")
            ref_str = _ref(node)
            label_text = label_map.get(el_id, "")
            sel_opt = node.find("option", selected=True)
            sel_text = sel_opt.get_text(strip=True) if sel_opt else ""
            ref_part = f" {ref_str}" if ref_str else ""
            val_str = f", selected: {sel_text}" if sel_text else ""
            # Build options preview (respects optgroup labels).
            all_opts: list[str] = []
            seen_opt_vals: set[str] = set()
            for optgroup in node.find_all("optgroup"):
                grp = optgroup.get("label", "")
                for opt in optgroup.find_all("option", recursive=False):
                    ov = opt.get_text(strip=True) or opt.get("value", "")
                    if ov and ov not in seen_opt_vals:
                        seen_opt_vals.add(ov)
                        all_opts.append(f"{grp}/{ov}" if grp else ov)
            for opt in node.find_all("option", recursive=False):
                ov = opt.get_text(strip=True) or opt.get("value", "")
                if ov and ov not in seen_opt_vals:
                    seen_opt_vals.add(ov)
                    all_opts.append(ov)
            if all_opts:
                preview = all_opts[:5]
                opts_str = ", options: [" + ", ".join(preview)
                opts_str += " …]" if len(all_opts) > 5 else "]"
                opts_str += f" ({len(all_opts)} total)" if len(all_opts) > 5 else ""
            else:
                opts_str = ""
            detail = f"select{val_str}{opts_str}"
            if label_text:
                lines.append(f"- **{label_text}**:{ref_part} ({detail})")
            elif ref_str:
                lines.append(f"- [select]{ref_part}: ({detail})")
            return

        # ── custom ARIA interactive widgets (virtual dropdowns, etc.) ─────
        role = node.get("role", "")
        if role in _INTERACTIVE_ROLES and node.get("data-adk-id"):
            processed.add(id(node))
            ref_str = _ref(node)
            aria_label = node.get("aria-label", "")
            text = aria_label or node.get_text(strip=True)[:80]
            detail_parts: list[str] = [role]
            # ── collect all relevant ARIA states ──────────────────────────
            if node.has_attr("disabled") or node.get("aria-disabled") == "true":
                detail_parts.append("disabled")
            if node.get("aria-expanded") == "true":
                detail_parts.append("expanded")
            if node.get("aria-expanded") == "false":
                detail_parts.append("collapsed")
            if node.get("aria-checked") == "true":
                detail_parts.append("checked")
            elif node.get("aria-checked") == "false":
                detail_parts.append("unchecked")
            elif node.get("aria-checked") == "mixed":
                detail_parts.append("indeterminate")
            if node.get("aria-pressed") == "true":
                detail_parts.append("pressed")
            elif node.get("aria-pressed") == "false":
                detail_parts.append("unpressed")
            if node.get("aria-selected") == "true":
                detail_parts.append("selected")
            if node.get("aria-current") not in (None, "false", ""):
                detail_parts.append(f"current:{node.get('aria-current')}")
            if node.get("aria-invalid") not in (None, "false", ""):
                detail_parts.append(f"invalid:{node.get('aria-invalid')}")
            if node.get("aria-busy") == "true":
                detail_parts.append("busy")
            # ── slider / spinbutton / scrollbar value range ───────────────
            if role in ("slider", "spinbutton", "scrollbar"):
                now = node.get("aria-valuenow", "")
                vmin = node.get("aria-valuemin", "")
                vmax = node.get("aria-valuemax", "")
                if now:
                    range_str = f"{now}"
                    if vmin or vmax:
                        range_str += f" (range: {vmin}–{vmax})"
                    detail_parts.append(f"value: {range_str}")
            if text:
                lines.append(
                    f"- [{role}] {ref_str}: {text} ({', '.join(detail_parts)})"
                )
            return

        # ── <button> ──────────────────────────────────────────────────────
        if name == "button":
            processed.add(id(node))
            text = node.get_text(strip=True)
            ref_str = _ref(node)
            btn_type = (node.get("type") or "button").lower()
            comp = f"button[{btn_type}]" if btn_type != "button" else "button"
            detail_parts: list[str] = [comp]
            if node.has_attr("disabled") or node.get("aria-disabled") == "true":
                detail_parts.append("disabled")
            if node.get("aria-expanded") == "true":
                detail_parts.append("expanded")
            elif node.get("aria-expanded") == "false":
                detail_parts.append("collapsed")
            if node.get("aria-pressed") == "true":
                detail_parts.append("pressed")
            elif node.get("aria-pressed") == "false":
                detail_parts.append("unpressed")
            if node.get("aria-current") not in (None, "false", ""):
                detail_parts.append(f"current:{node.get('aria-current')}")
            if node.get("aria-busy") == "true":
                detail_parts.append("busy")
            if text or ref_str:
                ref_part = f" {ref_str}" if ref_str else ""
                label = f"**{text}**" if text else "(no label)"
                lines.append(
                    f"- [button]{ref_part}: {label} ({', '.join(detail_parts)})"
                )
            return

        # ── <a> links ─────────────────────────────────────────────────────
        if name == "a":
            processed.add(id(node))
            ref_str = _ref(node)
            text = node.get_text(strip=True)
            href = node.get("href", "")
            # Only emit links that are ref'd (navigation controls) or have a real href
            if (ref_str or (href and href not in ("#", ""))) and text:
                ref_part = f" {ref_str}" if ref_str else ""
                detail_parts: list[str] = ["link"]
                curr = node.get("aria-current", "")
                if curr and curr not in ("false", ""):
                    detail_parts.append(f"current:{curr}")
                if node.get("aria-disabled") == "true":
                    detail_parts.append("disabled")
                detail = ", ".join(detail_parts)
                if href and href not in ("#", ""):
                    lines.append(f"- [link]{ref_part}: [{text}]({href}) ({detail})")
                else:
                    lines.append(f"- [link]{ref_part}: {text} ({detail})")
            return

        # ── <label> — handled via label_map; recurse to catch nested inputs ─
        if name == "label":
            processed.add(id(node))
            # Mark all text-only children as processed (they're already
            # captured in label_map) so they don't emit as loose noise.
            for desc in node.find_all(True):
                if not desc.get("data-adk-id"):
                    processed.add(id(desc))
            for child in node.children:
                _walk(child)
            return

        # ── <fieldset> / form section ─────────────────────────────────────
        if name == "fieldset":
            processed.add(id(node))
            legend = node.find("legend", recursive=False)
            if legend:
                processed.add(id(legend))
                legend_text = legend.get_text(strip=True)
                r = _ref(node)
                ref_part = f" {r}" if r else ""
                if legend_text:
                    lines.append(f"\n**{legend_text}**{ref_part} (fieldset)")
            for child in node.children:
                _walk(child)
            return

        if name == "legend":
            processed.add(id(node))
            return

        # ── <details> / expandable section ────────────────────────────────
        if name == "details":
            processed.add(id(node))
            r = _ref(node)
            is_open = node.has_attr("open")
            state = "expanded" if is_open else "collapsed"
            summary_el = node.find("summary", recursive=False)
            if summary_el:
                processed.add(id(summary_el))
                summary_text = summary_el.get_text(strip=True)
            else:
                summary_text = ""
            ref_part = f" {r}" if r else ""
            label = summary_text or "details"
            lines.append(f"- [details]{ref_part}: {label} ({state})")
            if is_open:
                for child in node.children:
                    if not (hasattr(child, "name") and child.name == "summary"):
                        _walk(child)
            return

        if name == "summary":
            processed.add(id(node))
            return

        # ── <dialog> / modal ──────────────────────────────────────────────
        if name == "dialog":
            processed.add(id(node))
            r = _ref(node)
            is_open = node.has_attr("open")
            aria_label = node.get("aria-label", "")
            state = "open" if is_open else "closed"
            ref_part = f" {r}" if r else ""
            label_str = f": {aria_label}" if aria_label else ""
            lines.append(f"- [dialog]{ref_part}{label_str} ({state})")
            if is_open:
                for child in node.children:
                    _walk(child)
            return

        # ── <img> ─────────────────────────────────────────────────────────
        if name == "img":
            processed.add(id(node))
            r = _ref(node)
            alt = node.get("alt", "").strip()
            if alt or r:
                ref_part = f" {r}" if r else ""
                display = alt or (node.get("src", "").split("/")[-1][:40])
                lines.append(f"- [img]{ref_part}: {display} (image)")
            return

        # ── <progress> (native element) ───────────────────────────────────
        if name == "progress":
            processed.add(id(node))
            r = _ref(node)
            value = node.get("value", "")
            max_val = node.get("max", "100") or "100"
            ref_part = f" {r}" if r else ""
            if value:
                try:
                    pct = round(float(value) / float(max_val) * 100)
                    lines.append(f"- [progress]{ref_part}: {value}/{max_val} ({pct}%)")
                except (ValueError, ZeroDivisionError):
                    lines.append(f"- [progress]{ref_part}: {value}")
            else:
                lines.append(f"- [progress]{ref_part}: indeterminate")
            return

        # ── <meter> / gauge ───────────────────────────────────────────────
        if name == "meter":
            processed.add(id(node))
            r = _ref(node)
            value = node.get("value", "")
            min_v = node.get("min", "0")
            max_v = node.get("max", "1")
            ref_part = f" {r}" if r else ""
            parts = []
            if value:
                parts.append(f"value: {value}")
            parts.append(f"range: {min_v}–{max_v}")
            lines.append(f"- [meter]{ref_part}: ({', '.join(parts)})")
            return

        # ── <table> ───────────────────────────────────────────────────────
        if name == "table":
            processed.add(id(node))
            for desc in node.find_all(True):
                processed.add(id(desc))
            r = _ref(node)
            caption_el = node.find("caption")
            caption = caption_el.get_text(strip=True) if caption_el else ""
            if caption:
                lines.append(f"\n**{caption}** (table)")
            elif r:
                lines.append(f"\n[table] {r}")
            table_md = _table_to_markdown(node)
            if table_md:
                lines.append(table_md)
            return

        # ── <ul> / <ol> with aria-label ───────────────────────────────────
        if name in ("ul", "ol"):
            processed.add(id(node))
            aria_label = node.get("aria-label", "")
            r = _ref(node)
            if aria_label:
                ref_part = f" {r}" if r else ""
                lines.append(f"\n**{aria_label}**{ref_part} ({name})")
            for child in node.children:
                _walk(child)
            return

        # ── <li> (list item) ──────────────────────────────────────────────
        if name == "li":
            processed.add(id(node))
            r = _ref(node)
            # If the item wraps interactive children, let them emit themselves.
            has_interactive = bool(
                node.find(
                    lambda t: (
                        (
                            hasattr(t, "name")
                            and t.name in ("a", "button", "input", "select", "textarea")
                        )
                        or t.get("data-adk-id")
                        or (
                            t.get("role") in _INTERACTIVE_ROLES and t.get("data-adk-id")
                        )
                    )
                )
            )
            if has_interactive:
                for child in node.children:
                    _walk(child)
                return
            text = _prose_text(node)
            if text:
                ref_part = f" {r}" if r else ""
                lines.append(f"- {text}{ref_part}")
            return

        # ── <blockquote> ──────────────────────────────────────────────────
        if name == "blockquote":
            processed.add(id(node))
            cite_attr = node.get("cite", "")
            text = _prose_text(node)
            if text:
                suffix = f"\n> — {cite_attr}" if cite_attr else ""
                lines.append(
                    "\n".join(f"> {ln}" for ln in text.splitlines() if ln.strip())
                    + suffix
                )
            return

        # ── <pre> / code block ────────────────────────────────────────────
        if name == "pre":
            processed.add(id(node))
            code_el = node.find("code")
            lang = ""
            if code_el:
                for cls in code_el.get("class") or []:
                    if cls.startswith("language-"):
                        lang = cls[9:]
                        break
            text = node.get_text()
            if text.strip():
                lines.append(f"```{lang}\n{text.strip()}\n```")
            return

        # ── <output> / form computed value ────────────────────────────────
        if name == "output":
            processed.add(id(node))
            r = _ref(node)
            text = node.get_text(strip=True)
            ref_part = f" {r}" if r else ""
            if text:
                lines.append(f"- [output]{ref_part}: {text}")
            return

        # ── <time> ────────────────────────────────────────────────────────
        if name == "time":
            r = _ref(node)
            dt = node.get("datetime", "")
            text = node.get_text(strip=True)
            if r or dt:
                ref_part = f" {r}" if r else ""
                display = text or dt
                lines.append(f"- [time]{ref_part}: {display}")
                processed.add(id(node))
                return
            # No ref / datetime — let text bubble up through parent.

        # ── informational ARIA roles (dialog, alert, status, landmarks …) ─
        role = node.get("role", "")
        if role in _INFORMATIONAL_ROLES and node.get("data-adk-id"):
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            ref_part = f" {r}" if r else ""
            label_str = f": {aria_label}" if aria_label else ""
            lines.append(f"- [{role}]{ref_part}{label_str} ({role})")
            # Still recurse — children may hold the actual content.
            for child in node.children:
                _walk(child)
            return

        # ── landmark sections (nav, main, aside, section, article, …) ──────
        # Emit a labelled header if the landmark is named; always recurse.
        if name in (
            "nav",
            "main",
            "aside",
            "section",
            "article",
            "header",
            "footer",
            "search",
        ):
            processed.add(id(node))
            aria_label = node.get("aria-label", "")
            r = _ref(node)
            # Only surface a header for named landmarks or important ones (nav/main).
            if aria_label or name in ("nav", "main"):
                ref_part = f" {r}" if r else ""
                lines.append(f"\n**{aria_label or name}**{ref_part} ({name})")
            for child in node.children:
                _walk(child)
            return

        # ── <figure> / image with optional caption ────────────────────────
        if name == "figure":
            processed.add(id(node))
            r = _ref(node)
            figcaption = node.find("figcaption", recursive=False)
            caption = ""
            if figcaption:
                processed.add(id(figcaption))
                caption = figcaption.get_text(strip=True)
            # Pull alt text from the first img inside if no caption.
            img = node.find("img")
            alt = img.get("alt", "").strip() if img else ""
            ref_part = f" {r}" if r else ""
            display = caption or alt
            if display or r:
                lines.append(f"- [figure]{ref_part}: {display} (figure)")
            for child in node.children:
                _walk(child)
            return

        if name == "figcaption":
            # Standalone figcaption not already consumed by a <figure>.
            processed.add(id(node))
            return

        # ── <dl> / definition / key-value list ───────────────────────────
        if name == "dl":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            if aria_label:
                ref_part = f" {r}" if r else ""
                lines.append(f"\n**{aria_label}**{ref_part} (dl)")
            current_term = ""
            for child in node.children:
                if not hasattr(child, "name"):
                    continue
                if child.name == "dt":
                    processed.add(id(child))
                    current_term = child.get_text(strip=True)
                elif child.name == "dd":
                    processed.add(id(child))
                    definition = child.get_text(strip=True)
                    dd_r = _ref(child)
                    ref_part = f" {dd_r}" if dd_r else ""
                    if current_term:
                        lines.append(f"- **{current_term}**:{ref_part} {definition}")
                    elif definition:
                        lines.append(f"- {definition}{ref_part}")
            return

        if name in ("dt", "dd"):
            processed.add(id(node))
            return

        # ── <video> / <audio> ─────────────────────────────────────────────
        if name in ("video", "audio"):
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            src = node.get("src", "")
            title = aria_label or (src.split("/")[-1][:40] if src else name)
            ref_part = f" {r}" if r else ""
            attrs: list[str] = [name]
            if node.has_attr("controls"):
                attrs.append("controls")
            if node.has_attr("autoplay"):
                attrs.append("autoplay")
            if node.has_attr("muted"):
                attrs.append("muted")
            if node.has_attr("loop"):
                attrs.append("loop")
            lines.append(f"- [{name}]{ref_part}: {title} ({', '.join(attrs)})")
            return

        # ── <canvas> ──────────────────────────────────────────────────────
        if name == "canvas":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            if r or aria_label:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [canvas]{ref_part}: {aria_label or 'canvas'} (canvas)")
            return

        # ── <svg> ─────────────────────────────────────────────────────────
        # Mark all SVG internals as processed to suppress path/shape noise;
        # only emit if the element is labelled or ref-tagged.
        if name == "svg":
            processed.add(id(node))
            for desc in node.find_all(True):
                processed.add(id(desc))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            title_el = node.find("title")
            title_text = title_el.get_text(strip=True) if title_el else ""
            display = aria_label or title_text
            if r or display:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [svg]{ref_part}: {display or 'icon'} (svg)")
            return

        # ── <iframe> ──────────────────────────────────────────────────────
        if name == "iframe":
            processed.add(id(node))
            r = _ref(node)
            src = node.get("src", "")
            title = node.get("title", "") or node.get("aria-label", "")
            if r or title:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [iframe]{ref_part}: {title or src[:60]} (iframe)")

            # _extract_with_refs currently operates on a single HTML document.
            # Cross-document iframe inlining is handled by parsed snapshot mode
            # in _extract_accessibility_tree where frame payloads are available.
            return

        # ── <datalist> / autocomplete options ─────────────────────────────
        if name == "datalist":
            processed.add(id(node))
            options = [
                opt.get("value", "") or opt.get_text(strip=True)
                for opt in node.find_all("option")
                if opt.get("value") or opt.get_text(strip=True)
            ]
            if options:
                shown = options[:10]
                suffix = " …" if len(options) > 10 else ""
                lines.append(f"- [datalist] options: {', '.join(shown)}{suffix}")
            return

        # ── <address> / contact info ───────────────────────────────────────
        if name == "address":
            processed.add(id(node))
            r = _ref(node)
            text = _prose_text(node)
            if text:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [address]{ref_part}: {text}")
            return

        # ── <abbr> / abbreviation with title ──────────────────────────────
        if name == "abbr":
            title = node.get("title", "")
            text = node.get_text(strip=True)
            if title and text:
                processed.add(id(node))
                r = _ref(node)
                ref_part = f" {r}" if r else ""
                lines.append(f"- [abbr]{ref_part}: {text} = {title}")
                return
            # No title — let text propagate via parent.

        # ── <kbd> / keyboard shortcut ─────────────────────────────────────
        if name == "kbd":
            processed.add(id(node))
            r = _ref(node)
            text = node.get_text(strip=True)
            if text:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [kbd]{ref_part}: {text} (keyboard)")
            return

        # ── <mark> / highlighted text ────────────────────────────────────
        if name == "mark":
            r = _ref(node)
            if r:
                processed.add(id(node))
                text = node.get_text(strip=True)
                ref_part = f" {r}" if r else ""
                lines.append(f"- [mark]{ref_part}: {text} (highlighted)")
                return
            # No ref — let text bubble via parent.

        # ── <del> / deleted text ──────────────────────────────────────────
        if name == "del":
            processed.add(id(node))
            r = _ref(node)
            text = node.get_text(strip=True)
            if text:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [del]{ref_part}: ~~{text}~~")
            return

        # ── <ins> / inserted text ─────────────────────────────────────────
        if name == "ins":
            processed.add(id(node))
            r = _ref(node)
            text = node.get_text(strip=True)
            if text:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [ins]{ref_part}: {text} (inserted)")
            return

        # ── <code> inline (not inside <pre>, already handled) ────────────
        if name == "code":
            parent_name = node.parent.name if node.parent else ""
            if parent_name != "pre":
                processed.add(id(node))
                r = _ref(node)
                text = node.get_text(strip=True)
                if text:
                    ref_part = f" {r}" if r else ""
                    snippet = f"`{text}`" if len(text) <= 60 else f"```\n{text}\n```"
                    lines.append(f"- [code]{ref_part}: {snippet}")
                return

        # ── <template> — inert markup fragment, never rendered ───────────
        if name == "template":
            processed.add(id(node))
            return

        # ── <form> with aria-label ─────────────────────────────────────────
        if name == "form":
            processed.add(id(node))
            aria_label = node.get("aria-label", "")
            r = _ref(node)
            if aria_label:
                ref_part = f" {r}" if r else ""
                lines.append(f"\n**{aria_label}**{ref_part} (form)")
            for child in node.children:
                _walk(child)
            return

        # ── <hgroup> / heading group ────────────────────────────────────────
        if name == "hgroup":
            processed.add(id(node))
            for child in node.children:
                _walk(child)
            return

        # ── <picture> / responsive image ───────────────────────────────────
        if name == "picture":
            processed.add(id(node))
            for desc in node.find_all(True):
                processed.add(id(desc))
            r = _ref(node)
            img = node.find("img")
            alt = img.get("alt", "").strip() if img else ""
            if alt or r:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [img]{ref_part}: {alt or 'image'} (picture)")
            return

        # ── <map> / image map container ─────────────────────────────────────
        if name == "map":
            processed.add(id(node))
            for child in node.children:
                _walk(child)
            return

        # ── <area> / image map clickable region ─────────────────────────────
        if name == "area":
            processed.add(id(node))
            r = _ref(node)
            alt = node.get("alt", "").strip()
            href = node.get("href", "")
            shape = node.get("shape", "")
            if r or alt or href:
                ref_part = f" {r}" if r else ""
                shape_str = f", shape: {shape}" if shape else ""
                if href and href not in ("#", ""):
                    lines.append(
                        f"- [area]{ref_part}: [{alt or 'area'}]({href}) (clickable area{shape_str})"
                    )
                else:
                    lines.append(
                        f"- [area]{ref_part}: {alt or 'area'} (clickable area{shape_str})"
                    )
            return

        # ── <object> / <embed> ─────────────────────────────────────────────
        if name in ("object", "embed"):
            processed.add(id(node))
            r = _ref(node)
            if r:
                label = node.get("aria-label", "") or node.get("title", "") or name
                type_attr = node.get("type", "") or ""
                ref_part = f" {r}" if r else ""
                lines.append(f"- [{name}]{ref_part}: {label} ({type_attr or name})")
            return

        # ── <source> / <track> / <col> / <colgroup> / <param> / <wbr> ─────
        # These are sub-elements of media/table/object parents; already covered
        # by their parent handlers. Suppress to avoid noise.
        if name in ("source", "track", "col", "colgroup", "param", "wbr"):
            processed.add(id(node))
            return

        # ── <br> / line break ──────────────────────────────────────────────
        if name == "br":
            processed.add(id(node))
            return  # Newlines are implicit in line-by-line output.

        # ── <hr> / thematic break ─────────────────────────────────────────
        if name == "hr":
            processed.add(id(node))
            lines.append("---")
            return

        # ── <strong> / <b> (bold) and <em> / <i> / <u> (emphasis) ────────
        # Emit when ref-tagged (interactive labelled span).
        # Without a ref, let text propagate via parent (e.g. <p>, <li>).
        if name in ("strong", "b", "em", "i", "u"):
            r = _ref(node)
            if r:
                processed.add(id(node))
                text = node.get_text(strip=True)
                ref_part = f" {r}" if r else ""
                marker = (
                    "**"
                    if name in ("strong", "b")
                    else "*"
                    if name in ("em", "i")
                    else "__"
                )
                lines.append(f"- [{name}]{ref_part}: {marker}{text}{marker}")
                return
            # No ref → fall through to recurse so parent captures the text.

        # ── <small> / fine print, disclaimers ─────────────────────────────
        if name == "small":
            r = _ref(node)
            text = node.get_text(strip=True)
            if r or len(text) > 10:
                processed.add(id(node))
                ref_part = f" {r}" if r else ""
                lines.append(f"- [small]{ref_part}: {text} (fine print)")
                return
            # Short unlabelled — let text bubble via parent.

        # ── <s> / visual strikethrough (no edit-tracking semantics) ───────
        if name == "s":
            processed.add(id(node))
            r = _ref(node)
            text = node.get_text(strip=True)
            if text:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [s]{ref_part}: ~~{text}~~")
            return

        # ── <sub> / <sup> / subscript and superscript ─────────────────────
        if name in ("sub", "sup"):
            r = _ref(node)
            if r:
                processed.add(id(node))
                text = node.get_text(strip=True)
                ref_part = f" {r}" if r else ""
                notation = f"_{{{text}}}" if name == "sub" else f"^{{{text}}}"
                lines.append(f"- [{name}]{ref_part}: {notation}")
                return
            # No ref → let text bubble via parent (e.g. math expressions in <p>).

        # ── <q> / inline quotation ────────────────────────────────────────
        if name == "q":
            r = _ref(node)
            text = node.get_text(strip=True)
            if r or len(text) > 5:
                processed.add(id(node))
                ref_part = f" {r}" if r else ""
                cite_attr = node.get("cite", "")
                detail = f"cite: {cite_attr}" if cite_attr else "quotation"
                lines.append(f'- [q]{ref_part}: "{text}" ({detail})')
                return

        # ── <cite> / citation source ──────────────────────────────────────
        if name == "cite":
            r = _ref(node)
            text = node.get_text(strip=True)
            if r or len(text) > 5:
                processed.add(id(node))
                ref_part = f" {r}" if r else ""
                lines.append(f"- [cite]{ref_part}: {text} (citation)")
                return

        # ── <dfn> / definition term ───────────────────────────────────────
        if name == "dfn":
            processed.add(id(node))
            r = _ref(node)
            text = node.get_text(strip=True)
            title = node.get("title", "")
            if text:
                ref_part = f" {r}" if r else ""
                expansion = f" ({title})" if title and title != text else ""
                lines.append(f"- [dfn]{ref_part}: {text}{expansion} (definition)")
            return

        # ── <samp> / sample output ────────────────────────────────────────
        if name == "samp":
            processed.add(id(node))
            r = _ref(node)
            text = node.get_text(strip=True)
            if text:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [samp]{ref_part}: `{text}` (sample output)")
            return

        # ── <var> / variable name ─────────────────────────────────────────
        if name == "var":
            processed.add(id(node))
            r = _ref(node)
            text = node.get_text(strip=True)
            if text:
                ref_part = f" {r}" if r else ""
                lines.append(f"- [var]{ref_part}: {text} (variable)")
            return

        # ── <bdi> / bidirectional isolation ──────────────────────────────
        if name == "bdi":
            r = _ref(node)
            if r:
                processed.add(id(node))
                text = node.get_text(strip=True)
                ref_part = f" {r}" if r else ""
                lines.append(f"- [bdi]{ref_part}: {text}")
                return
            # No ref → let text propagate via parent.

        # ── <data> / machine-readable value with human label ─────────────
        if name == "data":
            processed.add(id(node))
            r = _ref(node)
            machine_val = node.get("value", "")
            human_text = node.get_text(strip=True)
            ref_part = f" {r}" if r else ""
            if human_text or machine_val:
                display = human_text if human_text else machine_val
                extra = (
                    f" (value: {machine_val})"
                    if machine_val and machine_val != human_text
                    else ""
                )
                lines.append(f"- [data]{ref_part}: {display}{extra}")
            return

        # ── <slot> / web component slot (fallback content) ────────────────
        if name == "slot":
            # Recurse into fallback content only (actual slotted content is
            # in the light DOM of the host element and handled separately).
            for child in node.children:
                _walk(child)
            return

        # ── <ruby> / East Asian text annotation ──────────────────────────
        if name == "ruby":
            processed.add(id(node))
            r = _ref(node)
            base_parts: list[str] = []
            annotations: list[str] = []
            for child in node.children:
                if isinstance(child, NavigableString):
                    # Base text (the characters being annotated)
                    t = str(child).strip()
                    if t:
                        base_parts.append(t)
                elif isinstance(child, Tag):
                    if child.name == "rt":
                        processed.add(id(child))
                        annotations.append(child.get_text(strip=True))
                    elif child.name == "rp":
                        processed.add(id(child))  # parentheses, skip
                    else:
                        # Other nested tags (e.g. <rb>) contribute to base
                        base_parts.append(child.get_text(strip=True))
            base = "".join(base_parts)
            ann = "/".join(a for a in annotations if a)
            ref_part = f" {r}" if r else ""
            if base:
                display = f"{base} ({ann})" if ann else base
                lines.append(f"- [ruby]{ref_part}: {display}")
            return

        if name in ("rt", "rp"):
            processed.add(id(node))
            return

        # ── <menu> / context or toolbar menu ──────────────────────────────
        if name == "menu":
            processed.add(id(node))
            r = _ref(node)
            aria_label = node.get("aria-label", "")
            if aria_label:
                ref_part = f" {r}" if r else ""
                lines.append(f"\n**{aria_label}**{ref_part} (menu)")
            for child in node.children:
                _walk(child)
            return

        # ── <menuitem> / context menu item (deprecated but in use) ────────
        if name == "menuitem":
            processed.add(id(node))
            r = _ref(node)
            label = node.get("label", "") or node.get_text(strip=True)
            item_type = node.get("type", "command")
            ref_part = f" {r}" if r else ""
            if label:
                checked = " (checked)" if node.has_attr("checked") else ""
                disabled = " (disabled)" if node.has_attr("disabled") else ""
                lines.append(
                    f"- [menuitem]{ref_part}: {label} ({item_type}{checked}{disabled})"
                )
            return

        # ── <bdo> / bidirectional override ────────────────────────────────
        if name == "bdo":
            r = _ref(node)
            if r:
                processed.add(id(node))
                text = node.get_text(strip=True)
                direction = node.get("dir", "")
                ref_part = f" {r}" if r else ""
                dir_str = f" (dir: {direction})" if direction else ""
                lines.append(f"- [bdo]{ref_part}: {text}{dir_str}")
                return
            # No ref → let text propagate via parent.

        # ── Custom elements / web components (hyphenated tag names) ───────
        # e.g. <org-button>, <dc-input>, <my-modal role="dialog">
        if "-" in name:
            r = _ref(node)
            role = node.get("role", "")
            aria_label = node.get("aria-label", "")
            valuetext = node.get("aria-valuetext", "")
            if r or aria_label or role:
                processed.add(id(node))
                ref_part = f" {r}" if r else ""
                label = aria_label or valuetext or node.get_text(strip=True)[:80]
                comp = role or name
                detail_parts = [comp]
                if node.has_attr("disabled") or node.get("aria-disabled") == "true":
                    detail_parts.append("disabled")
                if node.get("aria-expanded") == "true":
                    detail_parts.append("expanded")
                if label:
                    lines.append(
                        f"- [{comp}]{ref_part}: {label} ({', '.join(detail_parts)})"
                    )
                else:
                    lines.append(f"- [{comp}]{ref_part} ({', '.join(detail_parts)})")
            for child in node.children:
                _walk(child)
            return

        # ── <p> — standalone informational copy ───────────────────────────
        if name == "p":
            text = _prose_text(node)
            if len(text) > 5:
                processed.add(id(node))
                # Mark formatting-only inline descendants as processed to avoid
                # re-emitting their raw text out of context in the final sweep.
                # Preserve ref-tagged descendants so actionable refs remain visible.
                for desc in node.find_all(True):
                    if not desc.get("data-adk-id"):
                        processed.add(id(desc))
                lines.append(text)
                return
            # Short paragraph — fall through to recurse

        # ── recurse into all other containers ─────────────────────────────
        for child in node.children:
            _walk(child)

    root = soup.find("body") or soup
    for child in root.children:
        _walk(child)

    # ── Final sweep: emit any data-adk-id element the DFS did not process ─
    # Uses only *direct* text children (not descendants) to avoid dumping
    # an entire hidden panel's content for container elements.
    for el in soup.find_all(attrs={"data-adk-id": True}):
        if id(el) in processed:
            continue
        processed.add(id(el))

        ref_str = _ref(el)
        el_name = (el.name or "").lower()
        role = el.get("role", "")
        aria_label = el.get("aria-label", "")
        aria_hidden = el.get("aria-hidden") == "true"
        is_inert = el.has_attr("inert")

        # Direct visible text only (avoids pulling in nested child content).
        direct_text = " ".join(
            str(c).strip()
            for c in el.children
            if isinstance(c, NavigableString) and str(c).strip()
        )
        display = aria_label or direct_text

        # Skip: purely structural hidden containers with no label/role.
        if not display and not role:
            continue
        if el_name in _CONTAINER_TAGS and (is_inert or aria_hidden) and not aria_label:
            continue
        # Skip: invisible focus-trap spans with no content.
        if el_name == "span" and aria_hidden and not display:
            continue

        comp_type = role if role else el_name
        detail_parts: list[str] = [comp_type]
        if is_inert or aria_hidden:
            detail_parts.append("hidden")
        if el.has_attr("disabled") or el.get("aria-disabled") == "true":
            detail_parts.append("disabled")
        if el.get("aria-expanded") == "true":
            detail_parts.append("expanded")
        elif el.get("aria-expanded") == "false":
            detail_parts.append("collapsed")
        if el.get("aria-checked") == "true":
            detail_parts.append("checked")
        elif el.get("aria-checked") == "false":
            detail_parts.append("unchecked")
        if el.get("aria-selected") == "true":
            detail_parts.append("selected")
        if el.get("aria-pressed") == "true":
            detail_parts.append("pressed")
        curr = el.get("aria-current", "")
        if curr and curr not in ("false", ""):
            detail_parts.append(f"current:{curr}")
        invalid = el.get("aria-invalid", "")
        if invalid and invalid not in ("false", ""):
            detail_parts.append(f"invalid:{invalid}")
        if el.get("aria-busy") == "true":
            detail_parts.append("busy")
        detail = ", ".join(detail_parts)

        if display:
            lines.append(f"- [{comp_type}] {ref_str}: {display} ({detail})")
        else:
            lines.append(f"- [{comp_type}] {ref_str} ({detail})")

    # Deduplicate while preserving document order.
    seen: set[str] = set()
    result_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and stripped not in seen:
            seen.add(stripped)
            result_lines.append(line)

    if not result_lines:
        return ""

    result = "\n".join(result_lines)
    if extract_mode == "text":
        result = markdown_to_text(result)
    return result


# ------------------------------------------------------------------
# Step 2 – Safety guard
# ------------------------------------------------------------------


def exceeds_estimated_html_nesting_depth(
    html_str: str,
    max_size: int = MAX_HTML_SIZE,
    max_depth: int = MAX_NESTING_DEPTH,
) -> bool:
    """Lightweight check: *True* when *html_str* is too large or deeply nested.

    Scans character-by-character without building a DOM tree.
    """
    if len(html_str) > max_size:
        logger.info("html_size_exceeds_limit", len=len(html_str), max_size=max_size)
        return True

    depth = 0
    i = 0
    length = len(html_str)

    while i < length:
        if html_str[i] != "<":
            i += 1
            continue

        i += 1
        if i >= length:
            break

        is_closing = html_str[i] == "/"
        if is_closing:
            i += 1

        tag_start = i
        while i < length and html_str[i] not in (" ", "\t", "\n", "\r", ">", "/"):
            i += 1

        tag_name = html_str[tag_start:i].lower()
        if not tag_name or tag_name.startswith("!") or tag_name.startswith("?"):
            while i < length and html_str[i] != ">":
                i += 1
            i += 1
            continue

        self_closing = False
        while i < length and html_str[i] != ">":
            if html_str[i] == "/":
                self_closing = True
            i += 1
        i += 1

        if tag_name in _VOID_TAGS or self_closing:
            continue

        if is_closing:
            depth = max(0, depth - 1)
        else:
            depth += 1
            if depth > max_depth:
                logger.info(
                    "html_nesting_depth_exceeds_limit", depth=depth, max_depth=max_depth
                )
                return True

    return False


# ------------------------------------------------------------------
# Step 4 – regex HTML → Markdown fallback
# ------------------------------------------------------------------


def html_to_markdown(html_str: str) -> str:
    """Best-effort regex conversion of HTML to Markdown."""
    if not html_str:
        return ""

    text = html_str

    title = ""
    title_match = re.search(
        r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL
    )
    if title_match:
        title = title_match.group(1).strip()

    text = re.sub(r"<script[^>]*>[\s\S]*?</script>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<style[^>]*>[\s\S]*?</style>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<noscript[^>]*>[\s\S]*?</noscript>", "", text, flags=re.IGNORECASE)

    text = re.sub(
        r'<a\s+[^>]*href=["\']([^"\']*)["\'][^>]*>(.*?)</a>',
        r"[\2](\1)",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )

    for level in range(1, 7):
        hashes = "#" * level
        text = re.sub(
            rf"<h{level}[^>]*>(.*?)</h{level}>",
            rf"\n{hashes} \1\n",
            text,
            flags=re.IGNORECASE | re.DOTALL,
        )

    text = re.sub(
        r"<li[^>]*>(.*?)</li>", r"\n- \1", text, flags=re.IGNORECASE | re.DOTALL
    )

    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<hr\s*/?>", "\n---\n", text, flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|div|section|article|header|footer|main|aside|nav|blockquote"
        r"|figure|figcaption|details|summary|table|tr|ul|ol|dl"
        r"|center|marquee|dir|noframes|noembed)>",
        "\n",
        text,
        flags=re.IGNORECASE,
    )

    text = re.sub(r"<[^>]+>", "", text)

    text = _html_mod.unescape(text)

    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    lines = [line.strip() for line in text.splitlines()]
    text = "\n".join(lines)
    text = text.strip()

    if title:
        text = f"# {title}\n\n{text}"

    return text


def markdown_to_text(markdown: str) -> str:
    """Strip Markdown syntax, returning plain text."""
    if not markdown:
        return ""

    text = markdown
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"```[\s\S]*?```", "", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*\d+\.\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^---+$", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    text = re.sub(r"_{1,3}([^_]+)_{1,3}", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ------------------------------------------------------------------
# Step 3 – Readability extraction (happy path)
# ------------------------------------------------------------------


def _readability_extract(clean_html: str, url: str, extract_mode: ExtractMode) -> str:
    """Run *readability-lxml* on sanitized HTML.

    Returns the article content as Markdown or plain text, or an empty
    string when extraction produces nothing usable.
    """
    global _readability_cls

    if _readability_cls is None:
        from readability import Document

        _readability_cls = Document

    doc = _readability_cls(clean_html, url=url)
    content_html: str = doc.summary()
    if not content_html:
        return ""

    title: str = doc.short_title() or ""

    if extract_mode == "text":
        text = re.sub(r"<[^>]+>", " ", content_html)
        text = _html_mod.unescape(text)
        text = re.sub(r"\s+", " ", text).strip()
        if title:
            text = f"{title}\n\n{text}"
        return text

    md = html_to_markdown(content_html)
    if title and not md.startswith(f"# {title}"):
        md = f"# {title}\n\n{md}"
    return md


# ------------------------------------------------------------------
# Public API – full pipeline
# ------------------------------------------------------------------


def extract_page_tree(
    raw_html: str,
    frames: list[dict[str, Any]] | None = None,
) -> str:
    """Extract an indented accessibility-tree snapshot from *raw_html*.

    Every node is rendered as::

        componentName "visible text" [ref=eN] [state=…]

    Indentation (2 spaces) conveys parent-child relationships.
    Component names are *descriptive* (``button``, ``input``, ``heading``, …)
    — never ``generic``.

    When *frames* is provided (a list of child-frame snapshots as returned by
    the browser server), child frame content is inlined directly below the
    corresponding ``<iframe>`` node in the tree.

    Returns empty string when HTML is empty or parsing fails.
    """
    if not raw_html:
        return ""
    try:
        clean_html = sanitize_html(raw_html)
    except Exception as exc:
        logger.warning("html_sanitization_failed_using_raw_html", error=exc)
        clean_html = raw_html

    try:
        result = _extract_accessibility_tree(clean_html, frames=frames)
    except Exception as exc:
        logger.warning("accessibility_tree_extraction_failed", error=exc)
        result = ""

    return strip_invisible_unicode(result) if result else ""


def extract_readable_content(
    raw_html: str,
    url: str = "",
    extract_mode: ExtractMode = "markdown",
    preserve_refs: bool = False,
) -> str:
    """Run the full DOM-parser pipeline on *raw_html*.

    **Standard path** (``preserve_refs=False``):
    1. Sanitize (remove hidden elements).
    2. Safety guard (size + nesting depth).
    3. Readability extraction — falls back to regex on failure.
    4. Regex HTML → Markdown fallback.
    5. Invisible-Unicode stripping.

    **Ref-preserving path** (``preserve_refs=True``, used by the browser
    snapshot readability mode):
    1. Sanitize.
    2. Safety guard.
    3. Form-aware BeautifulSoup extractor (``_extract_with_refs``) — reads
       ``data-adk-id`` attributes directly, pairs labels with inputs, handles
       ARIA widgets and CSS-class headings.  Readability is **skipped** because
       it strips form structure and does not understand web-app UIs.
    4. Regex fallback with injected ``[eN]`` markers (if step 3 returns empty).
    5. Invisible-Unicode stripping.

    Never raises; always returns the best content available.
    """
    if not raw_html:
        return ""

    try:
        clean_html = sanitize_html(raw_html)
    except Exception as exc:
        logger.warning("html_sanitization_failed_using_raw_html", error=exc)
        clean_html = raw_html

    use_fallback = exceeds_estimated_html_nesting_depth(clean_html)

    result = ""

    if preserve_refs:
        # Form-aware extractor reads data-adk-id attributes directly —
        # no need to pre-inject text markers for this path.
        if not use_fallback:
            try:
                result = _extract_with_refs(clean_html, extract_mode)
            except Exception as exc:
                logger.warning(
                    "form_aware_extraction_failed_using_regex_fallback", error=exc
                )
                result = ""

        if not result:
            # Regex fallback: inject [eN] markers so they survive tag stripping.
            try:
                annotated = _inject_ref_text_markers(clean_html)
                md = html_to_markdown(annotated)
                result = markdown_to_text(md) if extract_mode == "text" else md
            except Exception as exc:
                logger.warning("regex_conversion_failed", error=exc)
                result = ""
    else:
        if not use_fallback:
            try:
                result = _readability_extract(clean_html, url, extract_mode)
            except Exception as exc:
                logger.warning(
                    "readability_extraction_failed_using_regex_fallback", error=exc
                )
                result = ""

        if not result:
            try:
                md = html_to_markdown(clean_html)
                result = markdown_to_text(md) if extract_mode == "text" else md
            except Exception as exc:
                logger.warning("regex_conversion_failed", error=exc)
                result = ""

    return strip_invisible_unicode(result)
