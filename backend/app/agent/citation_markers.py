"""Parse *internal* turn-local evidence names, not general Markdown brackets."""

import re
from collections.abc import Callable

# Both sides may lose one bracket independently, especially in adjacent groups
# [[a]][b]][c]]. Never recover a key by prefix, order or article number.
_ALIAS = r"e[0-9a-f]{16}"
_BRACKETED = re.compile(
    rf"[\[［]{{1,2}}[ \t]*(?P<key>{_ALIAS})[ \t]*[\]］]{{1,2}}"
    rf"|[\[［]{{1,2}}[ \t]*(?P<open>{_ALIAS})(?![0-9a-z_])"
    rf"|(?<![0-9a-z_])(?P<bare>{_ALIAS})(?![0-9a-z_])[\]］]{{0,2}}",
    re.I,
)
_MIXED = re.compile(
    rf"[\[［]([^\[\]［］\n]{{1,40}}?)[，,、 \t:：]{{1,12}}({_ALIAS})[\]］]{{1,2}}", re.I
)
# An incomplete ID is never eligible for binding. Do not eat following prose,
# as in '[[e1234其余内容'. Keep ordinary [e], [example](...), etc. intact.
_MATH = r"\$\$[\s\S]*?\$\$|\$[^$\n]*\$|\\\(.*?\\\)|\\\[[\s\S]*?\\\]"
# [[123]] is a forged chunk key (including legacy [[1]] turn numbers),
# unlike a single [123], a JSON matrix or an index in a formula.
_FRAGMENT = re.compile(
    rf"(?P<literal>{_MATH}|(?:`{{3,}}|~{{3,}})[\s\S]*?(?:`{{3,}}|~{{3,}})|`[^`\n]*`)"
    r"|\[\[[ \t]*\d+[ \t]*\]\]"
    r"|(?:[\[［]{2}e[0-9a-z_]{0,80}|[\[［]e[0-9a-f]{4,80})(?![0-9a-z_]|\]\()"
    r"[\]］]{0,2}",
    re.I,
)
# A provisional frame may end after just the first closing bracket. Hold the
# entire token so the other bracket can never leak into the next delta.
OPEN_MARKUP = re.compile(
    r"(?:[\[［]{1,2}[^\[\]［］\n]{0,80}"
    r"|[\[［]{1,2}(?:[^\[\]［］\n]{1,40}[，,、 \t:：]{1,12})?[ \t]{0,12}"
    r"e[0-9a-z_]{1,80}[ \t]{0,12}[\]］]"
    r"|(?<![0-9a-z_])e[0-9a-f]{0,16}[\]］]?"
    r"|</?(?:[|｜]{1,2}(?:D(?:S(?:M)?)?)?)?)\Z",
    re.I,
)


def replace_aliases(
    text: str, render: Callable[[str], str], *, invalid: str | None = None
) -> str:
    """Normalize exact aliases. Only drafts have a reserved fragment grammar.

    Old published Markdown can contain arbitrary look-alike code or labels;
    there, replace only full internal IDs and leave short literals alone.
    """

    def mixed(m: re.Match[str]) -> str:
        first = m[1].strip()
        label = f"[[{first}]]" if re.fullmatch(_ALIAS, first) else f"（{m[1]}）"
        return f"{label}[[{m[2]}]]"

    text = _MIXED.sub(mixed, text)
    if invalid is not None:
        # Run this separately on gaps so a broken prefix cannot consume a valid
        # sibling or be mistaken for a shorter, already bound ID.
        def clean(gap: str) -> str:
            return _FRAGMENT.sub(lambda m: m[0] if m["literal"] else invalid, gap)

        parts = []
        start = 0
        for match in _BRACKETED.finditer(text):
            parts.append(clean(text[start : match.start()]))
            parts.append(render(match[match.lastgroup]))
            start = match.end()
        parts.append(clean(text[start:]))
        return "".join(parts)
    return _BRACKETED.sub(lambda m: render(m[m.lastgroup]), text)


def hide_aliases(text: str) -> str:
    return replace_aliases(text, lambda _: "", invalid="")


def normalize_aliases(text: str) -> str:
    return replace_aliases(text, lambda key: f"[[{key}]]", invalid="[[e-invalid]]")


# A model-typed [1] does not prove a citation. Keep it as literal Markdown
# instead of deleting numbers. Don't rewrite links, indexes, dates or math.
_LITERAL_NUMBER = re.compile(
    rf"({_MATH})"
    r"|(?<![a-zA-Z_\\\[])(\[[1-9][0-9]{0,2}\])(?![\](]|:|\[[^\d\[])"
)


def literal_numbers(text: str) -> str:
    return _LITERAL_NUMBER.sub(lambda m: m[0] if m[1] else "\\" + m[0], text)
