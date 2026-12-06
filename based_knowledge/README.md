# 官方金融制度语料

本批收录 13 份官方原版 PDF：银行监管 4 份、证券行业规范 5 份、保险制度 4 份。文件存放于 `official-regulations/`；机器可读的[来源清单](official-regulations/sources.json)记录发文机构、文号、公布与施行日期、官网发布页、PDF 下载地址及 SHA-256。

来源为[国家金融监督管理总局](https://www.nfra.gov.cn/cn/view/pages/rulesDetail.html?docId=1134197)和[中国证监会](https://www.csrc.gov.cn/csrc/c101953/c7547359/content.shtml)（链接指向发布页示例）。证券类选取规定正文，不以配套修订说明替代正文。《商业银行资本管理办法》仅收录规章正文，官网另行提供的附件未纳入。

在 FinOracle 中，原件由对象存储保管，制度切片带 PDF 物理页码。后续 LLM 可用 `POST /api/v1/search` 检索本库已发布版本，使用结果中的制度标题、条号、页码和官网发布页生成可追溯引用。发布是应用内状态，不等于法规仍然有效；本批时效未逐件核验，统一标记为 `unknown`。
