"""Version lock for deterministic decisions, not an alternative evidence store.

Fingerprints cover the *whole* reviewed article in data/regulations after the
same normalization used for the real published chunks. Re-review rule and
exceptions together if either the edition or article changes. The caller still
has to obtain the article through the scoped published-document repository.
"""

import hashlib
import re
import unicodedata
from datetime import date

from pydantic import BaseModel

from app.db.base import business_today

BANK = "商业银行资本管理办法"
COMPANY_LAW = "中华人民共和国公司法"
RISK = "商业银行金融资产风险分类办法"
INSURANCE = "保险公司偿付能力管理规定"
FUND = "中华人民共和国证券投资基金法"
BANK_LAW = "中华人民共和国商业银行法"
INSURANCE_LAW = "中华人民共和国保险法"
WORKING_LOAN = "流动资金贷款管理办法"
DISCLOSURE = "上市公司信息披露管理办法"

# Edition label, effective date, full-text digests (verified by corpus test).
_EDITIONS = {
    DISCLOSURE: (
        "2025年发布",
        "2025-07-01",
        {
            "第十三条": "b812c2ed2c255cd9b529c7cdba789affc4c1be76e5bc1d2e0895d49febf0aeee"
        },
    ),
    BANK_LAW: (
        "2015年修正",
        "2015-10-01",
        {
            "第三十九条": "c58cd3d54ebf0af9c3f17e9d8be572430e3111f48da2bba812dd02aa1029a157"
        },
    ),
    INSURANCE_LAW: (
        "2015年修正",
        "2015-04-24",
        {
            "第十六条": "fe2c7485df9fc8291b3beacf5a63d5d90643ff158bc7d73310cf6ad865417a29"
        },
    ),
    # This publication has no version_note. Require the exact order number
    # and full published articles, not just a title and date match.
    WORKING_LOAN: (
        "国家金融监督管理总局令2024年第2号",
        "2024-07-01",
        {
            "第三十条": "c819a0960d45a3d12512df6ba738578e0884c1ffa3962e8748d5ff70b8857700",
            "第二十九条": "ec8c2e671e0af7f053af5f0ea9ebddba68ce51cc80a2fedfd2d3e9bbe8c6cba4",
        },
    ),
    BANK: (
        "2023年发布",
        "2024-01-01",
        {
            "第五条": "7c0dea2ec9879be26144eaa8495a531e8eebd5789329c47c14078234cd3626b4",
            "第六条": "155fd3eb1199cf0db5f4045e6bf7ceb011c6e10253948e2099e49a9700c5bb1a",
            "第二十六条": "22cdd4dbea40b6b92b4ec130d621e0905c3ce6c9dffa7029b728127b1f0a4395",
            "第二十七条": "a918345636171275e31815e59c75bf305652121f0692d274397c9daed46ee6f2",
            "第三十条": "ca718277f2603448cd7d5e034e3370009c33a58febb1380852f97acde22113ab",
            "第五十五条": "f0a2b07e8491c9f3ae2e60ccdc136669c97183f8bcaaf8b65d7c1b04d33a2acc",
            "第六十五条": "a1b8b4d9742e074f88114e873e5fba1f7fbe2368c380a211129170416993443d",
            "第七十条": "992b63364496f3dafc6535178d46d7461db1dbb62c48d99dc18311f965f6aba5",
        },
    ),
    COMPANY_LAW: (
        "2023年修订",
        "2024-07-01",
        {
            "第二百一十条": "cc51ac8929930e06fe24d5aacc6f68459d190b3944041bcf2cd84b0781402246",
            "第二百一十四条": "2cee0409ce17872f8bf848529d9bb621b63ace42b4442ffcdee73c2f4d41e8fa",
        },
    ),
    RISK: (
        "2023年发布",
        "2023-07-01",
        {
            "第十条": "b12cf3c074084926221193894dd97eb2e91e3056acdc1cd6792e2d58f347dc34",
            "第十一条": "40e3059751e61d9f5ee001ffd49061633ec5e1c1c7db56132558a12adb87f35a",
            "第十二条": "8711451382c67264e93f2a0eb263c085d8256fc0a0c8b966a2dba4a0c274d6c0",
            "第十三条": "dec46fc8bef2c2ea2ac403bcf0595906aab3e333ffa355a7ea4215b33ed420d8",
        },
    ),
    INSURANCE: (
        "2021年发布",
        "2021-03-01",
        {
            "第六条": "53cb359ca76c283bb7c468a1dc42b5e8879d7e24116ef5952bddc8611d60ce61",
            "第八条": "d06b2ca33cd3a78f9753f3cc8f4e10de37f74e9fdec1659277c19c7c895e8df6",
            "第二十三条": "28172fedd8218e47a8a7839b2b7402f23a7a4cae910db7e31314f22daa7c4ea7",
        },
    ),
    FUND: (
        "2015年修正",
        "2015-04-24",
        {
            "第八十六条": "db1cb36fac5e8de305c7c3c0bd81d49a48f5f4862599ddddd9023430c86dfc4a",
            "第八十七条": "6c6fc5a62b3ab5a89fb7a8bbf6f51df004ac8ed4a4daec2c28f7260fb3d3f144",
        },
    ),
}


class LegalBasis(BaseModel, frozen=True):
    document: str
    version: str
    document_id: str
    version_id: str
    effective_date: date
    references: dict[str, str]  # article -> this turn's opaque alias


def verified_basis(
    document: str,
    articles: tuple[str, ...],
    sources: dict[str, dict],
    as_of: date | None,
) -> LegalBasis | None:
    # Exact quotations may cover documents without any reviewed decision rules.
    if document not in _EDITIONS:
        return None
    edition, start, digests = _EDITIONS[document]
    effective = date.fromisoformat(start)
    if effective > (as_of or business_today()):
        return None
    references = {}
    identities = set()
    for alias, source in sources.items():
        article = source.get("article")
        if source.get("document") != document or article not in articles:
            continue
        # Ambiguous, partial, historical or mixed evidence is never a fact.
        if (
            article in references
            or not re.fullmatch(r"e[0-9a-f]{16}", alias)
            or alias != source.get("id")
            or not source.get("document_id")
            or not source.get("version_id")
            or (
                source.get("document_number") != edition
                or source.get("version") is not None
                if document == WORKING_LOAN
                else source.get("version") != edition
            )
            or (
                source.get("expiry_date")
                and str(source["expiry_date"]) <= str(as_of or business_today())
            )
            or str(source.get("effective_date")) != start
            or source.get("validity_status") != "effective"
            or source.get("truncated") is not False
            or source.get("date_status_conflict")
            or source.get("validity_warning")
            or source.get("requested_version_found") is False
            or not isinstance(source.get("content"), str)
        ):
            return None
        text = "".join(unicodedata.normalize("NFKC", source["content"]).split())
        if hashlib.sha256(text.encode()).hexdigest() != digests.get(article):
            return None
        identities.add((str(source["document_id"]), str(source["version_id"])))
        references[article] = alias
    if len(identities) != 1 or references.keys() != set(articles):
        return None
    doc_id, version_id = identities.pop()
    return LegalBasis(
        document=document,
        version=edition,
        document_id=doc_id,
        version_id=version_id,
        effective_date=effective,
        references={label: references[label] for label in articles},
    )
