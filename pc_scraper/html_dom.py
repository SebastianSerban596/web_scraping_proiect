from __future__ import annotations

import html
from html.parser import HTMLParser
from typing import Callable, Iterable, Optional

from pc_scraper.price_utils import parse_html_price, parse_ron_price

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
    }
)


class HtmlNode:
    """Lightweight DOM node supporting CSS-class, tag, id, and attribute queries."""

    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(
        self,
        tag: str,
        attrs: dict[str, str],
        parent: Optional[HtmlNode] = None,
    ) -> None:
        self.tag = tag.lower()
        self.attrs = attrs
        self.children: list[HtmlNode | str] = []
        self.parent = parent

    @property
    def classes(self) -> set[str]:
        raw = self.attrs.get("class", "")
        return set(raw.split()) if raw else set()

    def get(self, attr: str, default: Optional[str] = None) -> Optional[str]:
        return self.attrs.get(attr.lower(), default)

    def text(self, separator: str = " ", strip: bool = True) -> str:
        parts: list[str] = []
        self._collect_text(parts)
        joined = separator.join(parts) if separator else "".join(parts)
        if strip:
            return " ".join(joined.split())
        return joined

    def _collect_text(self, out: list[str]) -> None:
        for child in self.children:
            if isinstance(child, str):
                if child.strip():
                    out.append(child.strip())
            else:
                if child.tag not in ("script", "style"):
                    child._collect_text(out)

    def raw_script_text(self) -> str:
        """Return exact unstripped text content (ideal for <script> JSON blocks)."""
        chunks: list[str] = []
        for child in self.children:
            if isinstance(child, str):
                chunks.append(child)
            else:
                chunks.append(child.raw_script_text())
        return "".join(chunks)

    def to_html(self) -> str:
        chunks: list[str] = []
        self._serialize_html(chunks)
        return "".join(chunks)

    def _serialize_html(self, out: list[str]) -> None:
        attr_str = "".join(
            f' {k}="{html.escape(v, quote=True)}"' for k, v in self.attrs.items()
        )
        out.append(f"<{self.tag}{attr_str}>")
        if self.tag in _VOID_TAGS:
            return
        for child in self.children:
            if isinstance(child, str):
                out.append(html.escape(child))
            else:
                child._serialize_html(out)
        out.append(f"</{self.tag}>")

    def extract_price(self) -> Optional[float]:
        """Extract RON price safely even when decimals are placed inside <sup>99</sup>."""
        val = parse_html_price(self.to_html())
        if val is not None:
            return val
        return parse_ron_price(self.text())

    def has_ancestor(
        self,
        predicate: Callable[[HtmlNode], bool],
        stop_at: Optional[HtmlNode] = None,
    ) -> bool:
        """Return True if any ancestor before `stop_at` satisfies `predicate`."""
        cur = self.parent
        while cur is not None and cur is not stop_at:
            if predicate(cur):
                return True
            cur = cur.parent
        return False

    def find_innermost_price_node(
        self,
        currency_words: tuple[str, ...] = ("lei", "ron"),
    ) -> Optional[HtmlNode]:
        """
        Find the innermost non-old-price descendant containing a currency label and digit,
        avoiding pre-order matching on outer card containers that wrap titles or installments.
        """
        price_tags = ("span", "div", "p", "strong", "b")

        def _is_old_price_node(node: HtmlNode) -> bool:
            if node.tag in ("s", "del"):
                return True
            cls_blob = " ".join(node.classes).lower()
            return any(
                tok in cls_blob
                for tok in ("old", "line-through", "was", "pret_vechi", "regular_price", "rrp")
            )

        def _looks_like_price(node: HtmlNode) -> bool:
            if _is_old_price_node(node) or node.has_ancestor(_is_old_price_node, stop_at=self):
                return False
            txt = node.text().lower()
            if not txt or txt.lstrip().startswith((",", ".")):
                return False
            return any(w in txt for w in currency_words) and any(ch.isdigit() for ch in txt)

        candidates = self.find_all(tag=price_tags, predicate=_looks_like_price)
        innermost: list[HtmlNode] = []
        for cand in candidates:
            has_price_child = cand.find(tag=price_tags, predicate=_looks_like_price) is not None
            if not has_price_child:
                innermost.append(cand)

        if not innermost:
            return None

        for cand in innermost:
            txt = cand.text().lower()
            if not any(term in txt for term in ("rate", "rata", "lunar")):
                return cand
        return innermost[0]

    def matches(
        self,
        tag: Optional[str | Iterable[str]] = None,
        class_: Optional[str | Iterable[str]] = None,
        id_: Optional[str] = None,
        attrs: Optional[dict[str, Optional[str]]] = None,
        predicate: Optional[Callable[[HtmlNode], bool]] = None,
    ) -> bool:
        if tag is not None:
            if isinstance(tag, str):
                if self.tag != tag.lower():
                    return False
            else:
                if self.tag not in {t.lower() for t in tag}:
                    return False

        if id_ is not None and self.attrs.get("id") != id_:
            return False

        if class_ is not None:
            node_classes = self.classes
            if isinstance(class_, str):
                if class_ not in node_classes:
                    return False
            else:
                if not any(c in node_classes for c in class_):
                    return False

        if attrs:
            for k, expected in attrs.items():
                actual = self.attrs.get(k.lower())
                if expected is None:
                    if actual is None:
                        return False
                elif actual != expected:
                    return False

        if predicate is not None and not predicate(self):
            return False

        return True

    def find_all(
        self,
        tag: Optional[str | Iterable[str]] = None,
        class_: Optional[str | Iterable[str]] = None,
        id_: Optional[str] = None,
        attrs: Optional[dict[str, Optional[str]]] = None,
        predicate: Optional[Callable[[HtmlNode], bool]] = None,
    ) -> list[HtmlNode]:
        results: list[HtmlNode] = []
        for child in self.children:
            if isinstance(child, HtmlNode):
                if child.matches(
                    tag=tag,
                    class_=class_,
                    id_=id_,
                    attrs=attrs,
                    predicate=predicate,
                ):
                    results.append(child)
                results.extend(
                    child.find_all(
                        tag=tag,
                        class_=class_,
                        id_=id_,
                        attrs=attrs,
                        predicate=predicate,
                    )
                )
        return results

    def find(
        self,
        tag: Optional[str | Iterable[str]] = None,
        class_: Optional[str | Iterable[str]] = None,
        id_: Optional[str] = None,
        attrs: Optional[dict[str, Optional[str]]] = None,
        predicate: Optional[Callable[[HtmlNode], bool]] = None,
    ) -> Optional[HtmlNode]:
        for child in self.children:
            if isinstance(child, HtmlNode):
                if child.matches(
                    tag=tag,
                    class_=class_,
                    id_=id_,
                    attrs=attrs,
                    predicate=predicate,
                ):
                    return child
                found = child.find(
                    tag=tag,
                    class_=class_,
                    id_=id_,
                    attrs=attrs,
                    predicate=predicate,
                )
                if found is not None:
                    return found
        return None


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = HtmlNode("document", {})
        self._stack: list[HtmlNode] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag_lower = tag.lower()
        # Handle implicit close for common non-nesting tags (li, p, tr, td)
        if tag_lower in ("li", "p", "tr", "td", "th") and self._stack[-1].tag == tag_lower:
            self._stack.pop()

        attr_dict = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = HtmlNode(tag_lower, attr_dict, parent=self._stack[-1])
        self._stack[-1].children.append(node)
        if tag_lower not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        tag_lower = tag.lower()
        attr_dict = {k.lower(): (v if v is not None else "") for k, v in attrs}
        node = HtmlNode(tag_lower, attr_dict, parent=self._stack[-1])
        self._stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in _VOID_TAGS:
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == tag_lower:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].children.append(data)


def parse_html(markup: str) -> HtmlNode:
    """Parse HTML markup into an HtmlNode tree using stdlib HTMLParser."""
    builder = _TreeBuilder()
    builder.feed(markup or "")
    builder.close()
    return builder.root
