"""Bounded, model-free direction discovery for the interest conversation."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import re
from urllib.parse import quote

from core.invocation_audit import CallLimitError
from core.tools.crossref_search import search_crossref
from core.tools.openalex_search import search_openalex
from core.workspace.discovery import add_to_project, now, public_url, work_key
from core.workspace.direction_figures import figure_for_work
from core.workspace.paper_identity import normalize_doi


@dataclass(frozen=True)
class Topic:
    name: str
    query: str
    explanation: str
    starter: str
    title_pattern: str = ""
    question: str = ""
    concepts: tuple = ()


def selected_topic(selection):
    return Topic(
        selection.get("topic") or selection["direction"], selection["query"], selection.get("explanation", ""),
        selection["starter"], question=selection["title"], concepts=selection["concepts"],
    )


PHISHING = Topic(
    "钓鱼网站识别", "phishing website detection",
    "研究怎样从网址和网页的可见特征判断一个页面是否疑似冒充正规站点。",
    "先从论文中记下两种检测特征，用自己编写的示例网址比较它们各自会漏掉什么。",
    r"phish.*(?:web|url|detect)|(?:web|url|detect).*phish",
    "哪些网址特征能帮助识别钓鱼网站？",
)
PASSWORDS = Topic(
    "密码强度评分与提示", "password strength meter usability",
    "研究工具怎样根据密码的特征给出强度评分，以及用户能从提示中读出什么。",
    "先选两种公开可见的强度提示，用虚构密码记录提示是否解释了下一步该怎么改。",
    r"(?:password.*(?:meter|feedback|usability)|(?:meter|feedback|usability).*password)",
    "密码强度提示能告诉用户哪里需要改吗？",
)
def _security_topic(question_id):
    from core.workspace.major_catalog import catalogs, question_from
    security = next(c for c in catalogs() if c["id"] == "information-security")
    return selected_topic(question_from(security, question_id))


IMAGE_TEXT = _security_topic("image-text-content-risk")
ENERGY = _security_topic("regional-load-forecast")
ENERGY_TERMS = (r"电力负荷|用电量|用电负荷|用电需求|电网负荷", r"预测|预报",
                r"联邦学习|多方|协作|协同|一起|跨地?区|不.{0,6}集中|保留本地")
IMAGE_TEXT_PATTERN = (r"(?:图文|多模态|图[片像]和?文字|图[片像]与文本)"
                      r"[^。；！？\n]{0,34}(?:内容安全|内容风险|风险内容|有害内容|仇恨|不当内容|违规内容)"
                      r"|(?:内容安全|风险内容|仇恨言论)[^。；！？\n]{0,15}(?:图文|多模态)")
ANDROID_PATTERN = r"(?:(?:android|安卓)\s*(?:应用|app)?\s*(?:的)?(?:权限|授权)(?:申请|请求|变化|变更|演化|分析|更新|管理|的变化)*|android permissions?(?: evolution)?)"

# Aliases translate common interests into search terms. They never identify a
# particular work or person. Other subjects can be expressed as topic phrases.
TOPICS = (
    (IMAGE_TEXT_PATTERN, IMAGE_TEXT),
    (r"(?:海洋|近岸)遥感叶绿素(?:预测|预报)|(?:卫星|遥感)[^。；！？\n]{0,35}(?:海水|海洋|海域|近岸)"
     r"[^。；！？\n]{0,18}叶绿素(?:浓度|变化|预测|预报|监测)*", Topic(
        "海洋遥感叶绿素预测", "coastal ocean satellite chlorophyll forecasting",
        "用卫星观测估计海水中的叶绿素浓度，并尝试预测它接下来的变化。",
        "先从论文选定一个海域，画出作者使用的观测、预测目标和评估指标之间的关系。",
        r"(?=.*\b(?:ocean|marine|coastal|sea)\b)(?=.*chlorophyll)(?=.*(?:forecast|predict))",
        "卫星观测能帮我们预测海洋叶绿素变化吗？",
    )),
    (r"钓鱼(?:网站|网页|检测)|phishing", PHISHING),
    (r"密码(?:安全|强度|提示)|口令(?:安全|强度)|password (?:strength|security|meter)", PASSWORDS),
    (r"联邦学习|federated learning", Topic(
        "联邦学习", "federated learning",
        "研究如何让多方各自在本地处理数据，再汇总模型更新。",
        "先画出论文里各方交换信息的流程，再用两个自造小数据集检查汇总步骤。",
    )),
    (r"检索增强(?:生成)?|\bRAG\b|retrieval.augmented generation", Topic(
        "检索增强生成", "retrieval augmented generation",
        "研究怎样先找相关资料，再让生成系统依据这些资料回答问题。",
        "先写五个能在几段文本里找到答案的问题，检查简单关键词检索能找对几段。",
    )),
)
SECURITY = r"信息安全|网络安全|计算机安全|\bcybersecurity\b|\binformation security\b"
REQUEST = re.compile(
    r"(?:请|帮我)(?:查(?:找)?|找(?:找)?|搜(?:索)?)[^。！？!?\n]{1,38}(?:方向|选题|切入点)(?=[。！？，,;；!?\s]|$)|"
    r"查找相关方向|开始选题探索|帮我找(?:个|相关|研究)?方向|^\s*(?:请)?帮我(?:找找|搜搜|找一下)[。！!？?\s]*$|"
    r"(?:找找|搜搜|找一下|检索|查找|搜索|寻找|推荐|看看|了解|探索)"
    r"[^。！？!?\n]{0,30}(?:方向|选题|话题|切入点)",
    re.I,
)
DIRECT_QUESTION = re.compile(
    r"(?:请|帮我|想)(?:帮我)?(?:查(?:找|查)?|搜(?:搜|索)?|检索|找(?:找|一下)?)"
    r"(?:一下)?\s*(?P<topic>[^，,。！？?!\n]{2,45}?)(?:的)?(?:论文|文献)"
    r"(?:和|及|与)(?:相关)?(?:研究)?方向"
)
FOLLOW = re.compile(
    r"(?:继续|展开|细讲|深入|详细)[^。！？!?\n]{0,38}(?:方向|选题)|"
    r"(?:方向|选题)[^。！？!?\n]{0,18}(?:继续|展开|怎么开始|第一步)", re.I,
)
NO_SEARCH = re.compile(
    r"(?:不要|不用|无需|不必|不能|暂不|先不|(?<!识)别|不想)[^。！？!?\n]{0,9}"
    r"(?:联网|上网|检索|搜索|找|查询|推荐|查|发(?:送)?到外部|对外|外部查询)"
)
INTRO = re.compile(
    r"我是|我会|我只会|我学过|我(?:学|读)的是|我想知道|大[一二三四]|(?:还没|尚未)(?:想好|确定)方向|"
    r"没有.{0,5}(?:显卡|GPU)|初学|想在.{0,10}(?:周|个月)内|^\s*(?:信息安全|网络安全|计算机安全)", re.I,
)
TOPIC_LEAD = re.compile(
    r"(?P<interest>我(?:现在|目前|更|比较|特别)?对)|"
    r"感兴趣的(?:方向|主题)是|感兴趣的是|感兴趣于|(?:研究)?(?:主题|方向)[：:]|"
    r"(?:研究)?方向是|兴趣(?:方向)?[：:]|"
    r"(?:想|打算|准备|希望)(?:要|先)?(?:研究|了解|知道)|"
    r"(?:改|换)(?:题|个(?:研究)?方向)?(?:研究|做|(?:成|到|为)(?:研究)?)|转向"
)
CLAUSE_END = re.compile(r"[，,。；;！？?!\n]")
QUESTION_WORDING = re.compile(r"有没有讲清|是否讲清|有没有|如何|怎样|怎么|能不能|是否|什么变化|[吗呢]$")
CONDITION_START = re.compile(
    r"[」”》]|但是|不过|可是|然而|但(?=我|每|只|能|没有|没|无|手头|时间|预算|设备)|"
    r"每(?:天|周|星期|月|日)(?=\s*(?:大约|约|只|仅|能|最多|至少|有|可以|花|投入|[\d一二两三四五六七八九十半]))|"
    r"(?:我)?(?:是.{0,12}学生|只会|会一点|仅会|刚学|学过|不太会|不会|只能用|只用|会用|擅长)|"
    r"(?:我)?(?:没有|没|无|只有|只能用|只用|可用)(?=\s*(?:[一台部]*(?:电脑|笔记本|显卡)|GPU|CPU|Python|设备))|"
    r"(?:我)?(?:想|希望|计划|打算)在|(?:我)?(?:手头|预算|可用时间|时间预算|技能|设备条件)|"
    r"(?:请)?帮我|(?:请)?(?:推荐|找找|搜搜)(?=相关|一下|方向|选题)",
    re.I,
)
WEEKLY_TIME = re.compile(
    r"每(?:周|星期)\s*(?:大约|约|只有|只能|最多|仅有|可以|能|有)?\s*(?:投入|花费?|用)?\s*"
    r"((?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百半]+)\s*(?:个半?|半)?\s*(?:小时|分钟))"
)
PRIVATE_OR_CONDITIONS = re.compile(
    r"^我|私人|私有|内部|保密|机密|客户|公司|团队|课题组|学校|大学|单位|实验室|账号|密码是|数据在|"
    r"没有|想在|预算|电脑|显卡|期限|学生|会一点|帮我|有没有|哪些|有什么|值得|请问|入门|"
    r"每(?:周|天|星期|月)|[0-9一二两三四五六七八九十半]\s*(?:个)?(?:小时|分钟)|"
    r"只能|仅能|投入|^这个|^那个|^相关|^一些|^什么|^如何|"
    r"\b(?:GPU|CPU|private|internal|confidential|months?|weeks?|budget)\b", re.I,
)
TOO_BROAD = {"研究", "选题", "新研究", "人工智能", "计算机", "待明确主题的研究", "ai"}
ARTICLES = {"article", "preprint", "review", "proceedings-article", "conference-paper"}
ORCID = re.compile(r"https://orcid\.org/(?:\d{4}-){3}\d{3}[\dX]")
SOURCE_ERRORS = {
    "local_calls_disabled": "当前入口未启用公开书目检索",
    "network": "连接 OpenAlex 失败",
    "proxy_error": "访问 OpenAlex 的代理连接失败",
    "timeout": "等待 OpenAlex 响应超时",
    "rate_limited": "OpenAlex 暂时限制请求频率",
    "authentication": "OpenAlex 要求验证检索凭据",
    "access_denied": "OpenAlex 拒绝访问",
    "server_error": "OpenAlex 服务暂时不可用",
    "parse_error": "OpenAlex 返回的书目记录无法解析",
}


def intent(text):
    if FOLLOW.search(text) and not re.search(r"(?:不要|不用|别|先不|暂不)(?:再)?继续", text):
        return "follow"
    if REQUEST.search(text) or direct_topic(text):
        return "blocked" if NO_SEARCH.search(text) else "search"
    return None


def _clean_topic(value):
    value = value.strip()
    return (value if re.fullmatch(r"[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9 +\-]{1,44}", value)
            and value.casefold() not in TOO_BROAD and not PRIVATE_OR_CONDITIONS.search(value) else "")


def direct_topic(text):
    match = DIRECT_QUESTION.search(text)
    if match:
        return _clean_topic(match["topic"])
    return ""


def _explicit_subject(text):
    """Return None for no interest statement and an empty string for an unsafe subject."""
    if not NO_SEARCH.search(text):
        # A new, broader subject must not inherit a previous question's evidence.
        broad = re.fullmatch(r"(?:帮我(?:找找?|查找)|请查找)?(联邦学习|数据隐私|电价预测)(?:方向)?[。！？?!\s]*", text.strip())
        if broad:
            return broad[1]
        if all(re.search(pattern, text) for pattern in ENERGY_TERMS):
            return ENERGY.name
        if (re.search(r"安卓|android", text, re.I) and "权限" in text
                and re.search(r"更新|升级|版本", text)):
            return "Android 权限变化"
    if name := direct_topic(text):
        return name
    # Translate only known public concepts, not a whole sentence containing
    # study conditions. Leave unresolved/private topic names to clarification.
    if re.search(IMAGE_TEXT_PATTERN, text, re.I) and not NO_SEARCH.search(text):
        return IMAGE_TEXT.name
    if re.search(r"(?:想|希望|打算|准备)(?:要|先)?(?:分析|比较|对比)(?:一下)?(?:应用|App)?(?:的)?隐私政策", text, re.I):
        return "隐私政策"
    if re.search(r"(?:帮我|请|想)?(?:找找?|查找|搜索|推荐)(?:有关|关于)?\s*(?:Android|安卓)\s*权限", text, re.I):
        return "Android 权限变化"
    if re.search(r"(?:帮我|请)(?:找找?|查找|搜索|推荐)(?:有关|关于)?\s*隐私政策", text):
        return "隐私政策"
    for lead in reversed(list(TOPIC_LEAD.finditer(text))):
        tail = text[lead.end():].lstrip(" ，,：:「“《")
        clause = CLAUSE_END.split(tail, maxsplit=1)[0]
        if lead["interest"]:
            interest = re.search(r"(?:很|非常|比较|特别|挺|更)?感兴趣", clause)
            if not interest:
                continue
            clause = clause[:interest.start()]
        name = CONDITION_START.split(clause, maxsplit=1)[0].strip()
        name = re.sub(r"(?:的(?:相关)?方向|相关方向|方向)$", "", name).strip()
        return _clean_topic(name) or _clean_topic(QUESTION_WORDING.sub(" ", name).strip())
    from core.workspace.direction_practice import practice_catalog
    first = CLAUSE_END.split(text.strip(), maxsplit=1)[0]
    subject = _clean_topic(CONDITION_START.split(first, maxsplit=1)[0])
    if subject and (re.fullmatch(ANDROID_PATTERN, subject, re.I)
                    or any(subject.casefold() in practice["topics"] for practice in practice_catalog())):
        return subject
    return None


def topics_from(statements, project_topic, *, background=()):
    # The most recent explicit interest wins, even if a later message mentions
    # a field of study. An unsafe new interest requires clarification.
    for text in [*reversed(statements), *reversed(background)]:
        name = _explicit_subject(text)
        if name is None:
            continue
        if not name:
            return []
        if re.fullmatch(SECURITY, name, re.I):
            return [PHISHING, PASSWORDS]
        if name == ENERGY.name:
            return [ENERGY]
        if name == "隐私政策" or re.fullmatch(ANDROID_PATTERN, name, re.I):
            from core.workspace.major_catalog import catalogs, question_from
            question_id = "app-policy-purpose" if name == "隐私政策" else "android-permission-evolution"
            for catalog in catalogs():
                question = question_from(catalog, question_id)
                if question:
                    return [selected_topic({"topic": name, **question})]
        return [next((topic for pattern, topic in TOPICS
                      if topic.name == name or re.fullmatch(pattern, name, re.I)),
                     Topic(name, name, "", "先读摘要，把研究对象、作者比较的对象和评估指标各记一行。"))]

    for text in [*reversed(statements), *reversed(background), project_topic]:
        matches = [topic for pattern, topic in TOPICS if re.search(pattern, text, re.I)]
        if matches:
            return matches[:3]
        if re.search(SECURITY, text, re.I):
            return [PHISHING, PASSWORDS]
    return []


def _matches(topic, title):
    if topic.title_pattern:
        return bool(re.search(topic.title_pattern, title, re.I))
    compact_title = re.sub(r"[^\w]+", "", title.casefold())
    compact_query = re.sub(r"[^\w]+", "", topic.query.casefold())
    return compact_query in compact_title or (
        " " in topic.query
        and all(re.search(r"\b" + re.escape(word) + r"\w*\b", title, re.I)
                for word in re.findall(r"[A-Za-z0-9]+", topic.query) if len(word) > 2)
        and bool(re.search(r"[A-Za-z]{3}", topic.query))
    )


def _paper_match(topic, paper):
    if not topic.concepts:
        if not _matches(topic, paper.title):
            return None
        matched = [term for term in topic.query.split() if term.casefold() in paper.title.casefold()]
        return 1, "题名中可核对" + (" “" + "、".join(matched) + "”。" if matched else "与该方向对应的主题词。")
    title = paper.title.casefold()
    abstract = paper.abstract.casefold()
    def patterns(group):
        return [r"\b" + re.escape(term) + (r"\b" if len(term) <= 3 else r"\w*") for term in group[1:]]
    matchers = [patterns(group) for group in topic.concepts]
    title_hits = [next((match[0] for pattern in group if (match := re.search(pattern, title))), None)
                  for group in matchers]
    if not any(title_hits):
        return None
    evidence = [in_title or next((match[0] for pattern in group if (match := re.search(pattern, abstract))), None)
                for in_title, group in zip(title_hits, matchers)]
    if not all(evidence):
        return None
    reasons = []
    for part, in_title in (("题名", True), ("摘要", False)):
        terms = [f"{g[0]}（{h}）" for g, h, t in zip(topic.concepts, evidence, title_hits) if bool(t) == in_title]
        if terms:
            reasons.append(part + "提到" + "、".join(terms))
    reason = "，".join(reasons) + "。"
    return sum(bool(hit) for hit in title_hits), reason


def _source(paper):
    if (not re.fullmatch(r"https://openalex\.org/W[1-9]\d*", paper.openalex_id)
            or paper.work_type not in ARTICLES or not paper.year or not paper.venue):
        return None
    author = next((a for a in paper.author_details
                   if re.fullmatch(r"https://openalex\.org/A[1-9]\d*", a.openalex_id)), None)
    if not paper.author_details:
        return None
    # A signature still supports a link to the work, never a name-based lookup.
    verified = author is not None
    author = author or paper.author_details[0]
    doi = normalize_doi(paper.doi or "")
    # OpenAlex may combine an arXiv DOI and a different, published landing
    # record. Never give a preprint the publication venue's identity.
    related = ""
    if (doi.startswith("10.48550/arxiv.") and paper.location_version == "publishedVersion"
            and paper.source_type in ("journal", "conference") and paper.landing_url
            and paper.location_doi.casefold() != doi
            and not re.search(r"arxiv\.org|10\.48550/", paper.landing_url, re.I)):
        related, doi = doi, normalize_doi(paper.location_doi)
    try:
        original = public_url("https://doi.org/" + quote(doi, safe="/") if doi else paper.landing_url)
    except ValueError:
        return None
    orcid = author.orcid if ORCID.fullmatch(author.orcid) else ""
    return {
        "authors": [
            {"name": a.name, "institutions": a.institutions,
             "id": a.openalex_id if re.fullmatch(r"https://openalex\.org/A[1-9]\d*", a.openalex_id) else "",
             "orcid": a.orcid if ORCID.fullmatch(a.orcid) else ""}
            for a in paper.author_details
        ],
        "author": {"name": author.name, "id": author.openalex_id if verified else paper.openalex_id,
                   "orcid": orcid, "registry": "OpenAlex" if verified else "OpenAlex 署名",
                   "institutions": author.institutions},
        "work": {"title": paper.title, "authors": paper.authors, "year": paper.year, "venue": paper.venue,
                 "doi": doi, "work_type": paper.work_type, "source_url": original, "source_url_kind": "work",
                 "source_type": paper.source_type, "source_id": paper.source_id,
                 "issn": paper.issn, "issn_l": paper.issn_l, "raw_venue": paper.raw_venue,
                 "location_version": paper.location_version,
                 "openalex_id": paper.openalex_id,
                 **({"preprint_doi": related} if related else {}),
                 "provider": "OpenAlex", "relation_url": paper.openalex_id,
                 "relation_excerpt": f"{author.name} 列于该作品的 OpenAlex 作者署名。"},
    }


def _crossref_source(paper):
    if (paper.work_type not in {"journal-article", "proceedings-article", "posted-content"}
            or not paper.year or not paper.venue or not re.fullmatch(r"10\.\d{4,9}/[^\s]+", paper.doi)):
        return None
    # A missing ORCID limits author disambiguation, not the DOI record itself.
    for name, orcid, affiliations in sorted(zip(paper.authors, paper.author_orcids, paper.author_affiliations),
                                            key=lambda row: not bool(ORCID.fullmatch(row[1]))):
        if name:
            has_id = bool(ORCID.fullmatch(orcid))
            record_url = "https://api.crossref.org/works/" + quote(paper.doi, safe="/")
            return {
                "authors": [{"name": n, "id": "", "orcid": o if ORCID.fullmatch(o) else "",
                             "institutions": units}
                            for n, o, units in zip(paper.authors, paper.author_orcids, paper.author_affiliations)],
                "author": {"name": name, "id": orcid if has_id else record_url,
                           "orcid": orcid if has_id else "", "registry": "ORCID" if has_id else "Crossref 署名",
                           "institutions": affiliations},
                "work": {"title": paper.title, "authors": paper.authors, "year": paper.year, "venue": paper.venue,
                         "doi": normalize_doi(paper.doi), "work_type": paper.work_type, "issn": paper.issn,
                         "source_url": public_url("https://doi.org/" + quote(paper.doi, safe="/")),
                         "source_url_kind": "work", "provider": "Crossref",
                         "relation_url": record_url,
                         "relation_excerpt": (f"Crossref 的作品署名将 {name} 与此 ORCID 对应。" if has_id
                                              else f"{name} 见 Crossref 作品署名；尚无独立作者标识。")},
            }
    return None


def _advice(topic, statements, brief):
    local = " ".join([*brief.values(), *statements])
    constraints = []
    for text in reversed([brief.get("resources", ""), *statements]):
        if re.search(r"没有.{0,5}(显卡|GPU)|无.{0,2}(显卡|GPU)|仅.{0,4}CPU|without (?:a )?GPU", text, re.I):
            constraints.append("没有显卡也能先完成下面的小任务。")
            break
        if re.search(r"(?:有|可用).{0,5}(显卡|GPU)|RTX\s*\d", text, re.I):
            break
    if re.search(r"\bPython\b", local, re.I):
        constraints.append("可用少量 Python 代码整理或检查记录。")
    weekly_time = next((match[1] for text in reversed([brief.get("time_budget", ""), *statements])
                        if (match := WEEKLY_TIME.search(text))), None)
    if weekly_time:
        constraints.append(f"按每周{weekly_time}安排，先完成一页阅读记录或一个小验证。")
    elif any(re.search(r"\d+\s*(?:天|周|个?月)|[一二两三四五六七八九十]+(?:天|周|个?月)|\b(?:days?|weeks?|months?)\b", text, re.I)
           for text in [brief.get("time_budget", ""), *statements]):
        constraints.append("在现有期限里，先把目标设为一页记录或一项小验证。")
    return ("".join(constraints) or "可从一项低成本的阅读或小验证开始。") + " " + topic.starter


BACKGROUND = re.compile(r"\b(survey|systematic review|overview|mapping study|meta.analysis|tutorial|comprehensive analysis)\b|综述|概述|调研", re.I)
METHOD = re.compile(r"\b(framework|algorithm|methods?|model[s]?|dataset|corpus|benchmark|approach|classifier|embedding[s]?|toolkit|learning)\b|模型|方法|算法|数据集", re.I)


_AIM = re.compile(
    r"\b(?:objectives?|aims?|purpose)\s*[:：]|\b(?:the |our )?(?:aim|objective|goal|purpose) (?:of|is|was) "
    r"|\b(?:we|this (?:work|paper|study|research))\s+(?:aim|seek|propos|present|investigat|examin|"
    r"evaluat|assess|compar|analy[sz]|explor|introduc|address|stud|ask|focus|consider|test)\w*\b"
    r"|(?:本文|本研究)(?:探讨|研究|旨在|分析|调查|比较|提出|评估)|研究目的[：:]", re.I,
)


def focus_excerpt(abstract):
    """Use a literal, locatable passage. Do not infer an aim from a title."""
    for sentence in re.split(r"(?<=[.!?。！？])\s+", abstract):
        match = _AIM.search(sentence)
        if not match:
            continue
        start = match.start() if match.start() > 55 else 0
        value = sentence[start:start + 180].strip()
        if len(value) < 16:
            continue
        if start + len(value) < len(sentence) and " " in value:
            value = value.rsplit(" ", 1)[0]
        return {"text": value, "prefix": start > 0, "suffix": start + len(value) < len(sentence)}
    return None


def _recommendation(topic, paper, source, matches, reason):
    """Keep which field supports the suggestion. Rank without venue prestige."""
    title, abstract, work = paper.title, paper.abstract.strip(), source["work"]
    figure = figure_for_work(work)
    if paper.work_type == "review" or BACKGROUND.search(title):
        role, next_read = "适合了解背景", "先看研究覆盖的范围、比较对象和术语解释。"
    elif METHOD.search(title):
        role, next_read = "可进一步查看方法", "先定位方法或数据描述，记下输入和比较对象。"
    else:
        role, next_read = "与问题直接相关", "先核对研究对象和问题，再找作者用来判断的证据。"
    if not abstract:
        next_read = "当前只有书目。打开原始出处后，" + next_read
    scope = "题名与公开摘要" if abstract else "仅书目与题名"
    if figure:
        scope += "、已核对图注"
    excerpt = abstract[:2000]
    # Keep evidence words that happen to be near the end of a long abstract.
    fragments = []
    if "摘要提到" in reason:
        for term in re.findall(r"（([^（）]+)）", reason.split("摘要提到")[-1]):
            pos = abstract.casefold().find(term.casefold())
            if pos >= len(excerpt):
                fragments.append(abstract[max(0, pos - 54):pos + len(term) + 60])
    score = (4 * matches + 3 * bool(abstract) + 2 * bool(figure) +
             int(bool(work["doi"] or work.get("location_version") == "publishedVersion")) +
             int(bool(source["author"]["orcid"] or source["author"]["registry"] == "OpenAlex")) +
             int(role != "可进一步查看方法"))
    basis = ["题名覆盖 " + str(matches) + " 组概念" if topic.concepts else "题名命中主题",
             "可以先核对摘要" if abstract else "需要另查摘要"]
    if figure:
        basis.append("有可定位的原图与图注")
    if work.get("doi"):
        basis.append("有 DOI 可追溯")
    elif work.get("location_version") == "publishedVersion":
        basis.append("有发表版本入口")
    return {"role": role, "next_read": next_read, "scope": scope, "reason": reason,
            "focus_excerpt": focus_excerpt(excerpt),
            "ranking": "，".join(basis) + "。", "abstract": excerpt, "truncated": len(abstract) > len(excerpt),
            "abstract_evidence": fragments, "score": score, **({"figure": figure} if figure else {})}


def author_context(snapshot, ref):
    original = next((c for c in snapshot.get("candidates", []) if c["id"] == ref.candidate_id), None)
    if not original or ref.author_index >= len(original["work"].get("authors") or []):
        return None
    authors = original.get("authors") or []
    author = authors[ref.author_index] if ref.author_index < len(authors) else {
        "name": original["work"]["authors"][ref.author_index], "id": ""}
    return {"intent": "author", "ref": ref.model_dump(), "selected": author,
            "work": original["work"], "topic": original.get("search_topic"),
            "question": original.get("question") or original["name"]}


def _version_keys(work):
    keys = {work_key(work), "title:" + re.sub(r"[\W_]", "", work["title"].casefold())}
    if work.get("openalex_id"):
        keys.add(work["openalex_id"])
    if work.get("preprint_doi"):
        keys.add("doi:" + work["preprint_doi"].casefold())
    for value in (work.get("doi"), work.get("preprint_doi"), work.get("source_url")):
        arxiv = re.search(r"arxiv(?:\.|\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?$", value or "", re.I)
        if arxiv:
            keys.add("arxiv:" + arxiv[1])
    return keys


def _author_results(context):
    author = context["selected"]
    origin = {**context["ref"], "author": author, "question": context["question"],
              "work": context["work"], "checked_at": now()}
    if not context.get("topic") or not re.fullmatch(r"https://openalex\.org/A[1-9]\d*", author.get("id") or ""):
        return "作者身份待核对，保留原署名和论文入口。", {
            "status": "unverified", "author_search": origin, "candidates": []}
    topic = Topic(**context["topic"])
    result = discover([topic], [], {}, author_search=origin)
    result["author_search"] = {**origin, "topic": topic.name}
    if result["candidates"]:
        return f"在 {author['name']} 的署名作品中找到 {len(result['candidates'])} 篇相关论文。", result
    if result["problems"]:
        result["status"] = "unavailable"
        return "书目服务暂不可用，原论文和已保存资料仍可查看。", result
    return "本次没有找到其他相关作品。原论文、重复版本及署名不符的记录已排除。", result


def discover(topics, statements, brief, *, author_search=None):
    candidates, problems, seen = [], [], set()
    unavailable = set()
    for topic in topics:
        for provider, search, source_for in (("OpenAlex", search_openalex, _source),
                                             ("Crossref", search_crossref, _crossref_source)):
            if provider in unavailable or (author_search and provider != "OpenAlex"):
                continue
            try:
                if author_search:
                    selected = author_search["author"]["id"]
                    # Only reuse a short, public subject from a known topic.
                    term = {PHISHING.query: "phishing", ENERGY.query: "load forecasting",
                            IMAGE_TEXT.query: "memes", PASSWORDS.query: "password"}.get(topic.query, "")
                    results = search(term, author_id=selected.rsplit("/", 1)[1], max_results=40, timeout=20)
                else:
                    results = search(topic.query, max_results=12, timeout=20 if provider == "OpenAlex" else 12)
            except CallLimitError as exc:
                reason = SOURCE_ERRORS.get(exc.reason, "本轮调用限制阻止了 OpenAlex 请求")
                problems.append(reason.replace("OpenAlex", provider))
                unavailable.add(provider)
                continue
            if getattr(results, "status", None) in {"error", "partial"}:
                reason = SOURCE_ERRORS.get(results.error_class, "OpenAlex 检索失败").replace("OpenAlex", provider)
                code = getattr(results, "http_status", None)
                problems.append(f"{reason}（HTTP {code}）" if code else reason)
                if results.error_class not in {"parse_error", "http_error"}:
                    unavailable.add(provider)
            eligible = []
            for paper in results:
                if author_search and not any(a.openalex_id == selected for a in paper.author_details):
                    continue
                match = _paper_match(topic, paper)
                source = source_for(paper) if match else None
                if source:
                    if author_search:
                        a = next(a for a in source["authors"] if a["id"] == selected)
                        source["author"] = {**a, "registry": "OpenAlex"}
                        source["work"]["relation_excerpt"] = f"{a['name']} 的 OpenAlex 作者标识与所选署名一致。"
                    eligible.append({**source, **_recommendation(topic, paper, source, *match)})
            ordered = sorted(eligible, key=lambda c: -c["score"])
            # A compact reading list should include a useful alternative when
            # available, without admitting a paper that missed a concept.
            unique = {}
            excluded = _version_keys(author_search["work"]) if author_search else set()
            for item in ordered:
                if author_search:
                    keys = _version_keys(item["work"])
                    if keys & excluded:
                        continue
                    excluded.update(keys)
                key = work_key(item["work"])
                if key not in seen:
                    unique.setdefault(key, item)
            if not unique:
                continue
            roles = set()
            for position in range(3 if author_search else 4 if len(topics) == 1 else 2):
                if not unique:
                    break
                best = max(unique, key=lambda k: unique[k]["score"] + 3 * (unique[k]["role"] not in roles))
                item = unique.pop(best)
                roles.add(item["role"])
                seen.add(best)
                candidates.append({
                    **item, "id": sha256(best.encode()).hexdigest()[:24], "checked_at": now(),
                    "name": topic.name, "question": topic.question or topic.name + "可以怎样观察或评估？",
                    "explanation": topic.explanation, "advice": _advice(topic, statements, brief),
                    "reading_order": position + 1,
                    "search_topic": asdict(topic),
                })
            break
    status = "partial" if candidates and problems else "found" if candidates else "error" if problems else "empty"
    return {"status": status, "candidates": candidates, "problems": list(dict.fromkeys(problems))}


def deliver(context):
    kind = context["intent"]
    if kind == "author":
        return _author_results(context)
    if kind == "figure_discussion":
        return context["reply"], {"status": kind, "candidates": [], "figure_reading": context["figure_reading"]}
    if kind == "source_discussion":
        return context["reply"], {"status": kind, "candidates": [], "discussed_source": context["source"]}
    if kind == "unlisted_major":
        return "你最近最感兴趣的是哪门课，或哪类现象？可以直接用日常语言说。", {
            "status": "needs_topic", "candidates": [],
        }
    if kind == "blocked":
        return "这轮先保留你的兴趣与条件。可以从项目已有文献里选择一篇作为讨论依据。", {
            "status": "blocked", "candidates": [],
        }
    if kind == "offer":
        catalog = context.get("catalog")
        reply = catalog["intro"] if catalog else "可以先看下面的切入点。想深入哪一个，再查找相关论文、研究者和公开需求。"
        return reply, {
            "status": "offer", "candidates": [],
            "interests": [{"name": topic.name, "explanation": topic.explanation,
                           "advice": _advice(topic, context["statements"], context["brief"])}
                          for topic in context["topics"]],
            **({"catalog": catalog} if catalog else {}),
        }
    if kind == "follow":
        candidates = context["candidates"]
        if not context["chosen"]:
            return "刚才有几个方向。可以说方向名称，也可以打开其中一个来源后继续。", {
                "status": "choose", "candidates": candidates,
            }
        candidate = candidates[0]
        work = candidate["work"]
        return (
            f"接着看「{candidate['name']}」。还是用 {candidate['author']['name']} 署名的"
            f"《{work['title']}》（{work['year']}）作起点。"
            "阅读时先找作者想区分或比较的对象，再确认他们用什么证据支持判断。"
            "做完下面的小任务后，记下一条符合预期的观察和一条仍需核对的情况。",
            {"status": "follow", "candidates": candidates},
        )
    if not context["topics"]:
        return "还缺一个可用于检索的主题。说一个感兴趣的对象即可，例如「我想研究城市热岛」。", {
            "status": "needs_topic", "candidates": [],
        }
    snapshot = discover(context["topics"], context["statements"], context["brief"])
    if len(context["topics"]) == 1:
        snapshot["question"] = context["topics"][0].question
    if snapshot["candidates"]:
        reply = f"找到 {len(snapshot['candidates'])} 篇相关论文。先看与问题的交集，再核对发表出处。"
    elif snapshot["status"] == "error":
        reply = "这次未取得可核对的外部书目。"
    else:
        reply = "这次没有找到同时具备主题相关性、作者标识和作品出处的记录。换一个更具体的研究对象，可以再查一次。"
    return reply, snapshot


def paper_origin(candidate):
    author, work = candidate["author"], candidate["work"]
    return {
        "id": author["id"], "name": author["name"], "kind": "author", "homepage": author["id"],
        "verification": work["provider"] + " 作品署名", "verified_at": candidate["checked_at"], "works": [work],
    }


def save_candidate(db_path, candidate):
    return add_to_project(db_path, paper_origin(candidate), work_key(candidate["work"]))
