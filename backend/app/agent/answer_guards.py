"""Local checks for model-authored prose. Never execute model expressions."""

import json
import re
import unicodedata
from decimal import Decimal
from fractions import Fraction

_AMOUNT = r"\d{1,3}(?:,\d{3})*(?:\.\d{1,8})?|\d{1,14}(?:\.\d{1,8})?"
_TERM = rf"[\u4e00-\u9fff]{{0,16}}?({_AMOUNT})(亿元|万元|元)?"
_PERCENT_MUL = r"(?:[×*]\s*100\s*%)?"
_RATIO = re.compile(
    rf"=\(?{_TERM}(?:\+{_TERM})?\)?[÷/]{_TERM}{_PERCENT_MUL}"
    rf"(?:=({_AMOUNT})(亿元|万元|元)?[÷/]({_AMOUNT})(亿元|万元|元)?{_PERCENT_MUL})?=(?P<pct>{_AMOUNT})%"
)
_UNIT_SCALES = {
    "元": Fraction(1),
    "万元": Fraction(10_000),
    "亿元": Fraction(100_000_000),
}
_TOOL_KEY = re.compile(
    r'"(?:base_content|target_content|old_text|new_text|version_evidence_id|'
    r'evidence_id|chunk_id|diff_articles|requested_version_found|tool_calls)"\s*:'
)


def _to_decimal(raw: str) -> Decimal:
    return Decimal(raw.replace(",", ""))


def _to_fraction(raw: str) -> Fraction:
    return Fraction(raw.replace(",", ""))


def ratio_results(claim: str, inputs: set[tuple[Decimal, str]]) -> set[tuple[int, int]]:
    """Only authorize the result token of a same-unit ratio with known operands."""
    if not inputs or "=" not in claim:
        return set()
    offsets = [i for i, c in enumerate(claim) if not c.isspace() and c != "*"]
    text = "".join(claim[i] for i in offsets)
    spans = set()
    for m in _RATIO.finditer(text):
        a, ua, b, ub, d, ud, subtotal, us, divisor, uv, pct = m.groups()
        expr = m.group().split("÷")[0].split("/")[0]
        if expr.count("(") != expr.count(")") or (b and not expr.startswith("=(")):
            continue
        if re.search(
            r"(?:最低|监管|法定|标准|底线|不得低于)[^，,。；]{0,10}$", text[: m.start()]
        ):
            continue
        if text[max(0, m.start() - 1) : m.start()] in ("<", ">", "!", "+", "-"):
            continue
        terms = [(_to_decimal(a), ua), (_to_decimal(d), ud)]
        if b:
            terms.append((_to_decimal(b), ub))
        if not any(
            us in (None, u)
            and uv in (None, u)
            and all((not unit or unit == u) and (n, u) in inputs for n, unit in terms)
            for u in ("元", "万元", "亿元")
        ):
            # Allow explicitly scaled mixed-unit operands (e.g., 180000万元 ÷ 20亿元).
            if not (
                all(unit in _UNIT_SCALES and (n, unit) in inputs for n, unit in terms)
                and (not subtotal or (us in _UNIT_SCALES and uv in _UNIT_SCALES))
            ):
                continue
            numerator = Fraction(_to_decimal(a)) * _UNIT_SCALES[ua] + (
                Fraction(_to_decimal(b)) * _UNIT_SCALES[ub] if b else Fraction(0)
            )
            denominator = Fraction(_to_decimal(d)) * _UNIT_SCALES[ud]
            if not denominator or (
                subtotal
                and (
                    Fraction(_to_decimal(subtotal)) * _UNIT_SCALES[us] != numerator
                    or Fraction(_to_decimal(divisor)) * _UNIT_SCALES[uv] != denominator
                )
            ):
                continue
        else:
            numerator = Fraction(_to_decimal(a) + (_to_decimal(b) if b else Decimal(0)))
            denominator = Fraction(_to_decimal(d))
            if not denominator or (
                subtotal
                and (
                    Fraction(_to_decimal(subtotal)) != numerator
                    or Fraction(_to_decimal(divisor)) != denominator
                )
            ):
                continue
        rate = numerator * 100 / denominator
        pct_clean = pct.replace(",", "")
        scale = 10 ** max(2, len(pct_clean.partition(".")[2]))
        if abs(rate - Fraction(pct_clean)) * scale <= Fraction(1, 2):
            spans.add((offsets[m.start("pct")], offsets[m.end() - 1] + 1))
    # Permit only the left operand of an explicit comparison in the same
    # calculation, never a restatement as a regulatory limit.
    for start, end in list(spans):
        value = claim[start:end]
        for repeat in re.finditer(
            re.escape(value) + r"(?=\**\s*(?:[<>≤≥]|高于|低于))", claim[end:]
        ):
            before = claim[end : end + repeat.start()].rstrip(" *")
            if before.endswith(("因此", "所以", "即", "故")) and not re.search(
                r"[=；。]", before
            ):
                spans.add((end + repeat.start(), end + repeat.end()))
    return spans


def filter_tool_objects(text: str, *, streaming: bool) -> tuple[str, str]:
    """Buffer split JSON objects. Leave ordinary examples and UI cards intact."""
    out = []
    start = 0
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\{(?=\s*(?:"|$))', text):
        pos = match.start()
        if pos < start:
            continue
        try:
            _, end = decoder.raw_decode(text, pos)
        except (ValueError, RecursionError):
            if streaming:
                return "".join(out) + text[start:pos], text[pos:]
            if _TOOL_KEY.search(text, pos):
                return "".join(out) + text[start:pos], ""
            continue
        out.append(text[start:pos])
        if not _TOOL_KEY.search(text, pos, end):
            out.append(text[pos:end])
        start = end
    return "".join(out) + text[start:], ""


def named_ratios(
    markdown: str, inputs: set[tuple[Decimal, str]]
) -> set[tuple[str, Decimal]]:
    """Bind verified math to an explicit metric name, never to a bare percentage."""
    results = set()
    for line in markdown.splitlines():
        line = re.sub(r"^(?:[-+] |\d+[.)、]\s*)", "", line.replace("*", "").strip(" |"))
        line = re.sub(r"^([一-龥]{1,20}率)\s*[:：]\s*", r"\1=", line)
        label = re.match(r"([\u4e00-\u9fff]{1,20}率)\s*[=|]", line)
        if not label:
            continue
        # Consecutive table cells for name, computation and result.
        formula = line.replace("|", "=")
        for start, end in ratio_results(formula, inputs):
            results.add(
                (label[1], _to_decimal("".join(formula[start : end - 1].split())))
            )
    return results


_FIELD = r"[一-龥]{2,24}"
_FORMULA = re.compile(
    rf"(?:^|[。;,:、\s])(?P<label>{_FIELD}率)=(?:\(({_FIELD})\+({_FIELD})\)|({_FIELD}))[÷/]({_FIELD})(?:[×*]100%)?(?=[,。;\s]|$)"
)


def source_ratios(content: str, question: str) -> dict[str, Fraction]:
    """Evaluate only explicit monetary A/B and (A+B)/C definitions from a citation."""
    text = re.sub(r" *([=+÷/()*×]) *", r"\1", unicodedata.normalize("NFKC", content))
    prompt = "".join(unicodedata.normalize("NFKC", question).split())
    rates = {}
    for match in _FORMULA.finditer(text):
        label, a, b, single, d = match.groups()
        amounts = []
        for name in [single, d] if single else [a, b, d]:
            values = re.findall(
                re.escape(name) + rf"(?:为|是|=|:)?({_AMOUNT})(亿元|万元|元)", prompt
            )
            if len(values) != 1:
                break
            amount, unit = values[0]
            amounts.append(_to_fraction(amount) * _UNIT_SCALES[unit])
        else:
            if amounts[-1]:
                rates.setdefault(label, set()).add(
                    100 * sum(amounts[:-1]) / amounts[-1]
                )
    return {name: next(iter(vals)) for name, vals in rates.items() if len(vals) == 1}
