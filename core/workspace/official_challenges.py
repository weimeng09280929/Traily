"""Match a bounded official catalog against research topics and retain evidence."""

from datetime import datetime, timedelta, timezone
import os
import re

import requests

from core.invocation_audit import CallLimitError
from core.tools.discovery_sources import plain
from core.tools.http import http_get
from core.workspace.discovery import now


ANNOUNCEMENT = "https://youth.ecnu.edu.cn/e8/88/c52355a583816/page.htm"
ATTACHMENT = "https://youth.qau.edu.cn/userfiles/files/tw/2024/04/20240424222914.pdf#page=1"
FINAL_NOTICE = "https://www.sio.org.cn/index.php/a/snyw/22480.html"
OFFICIAL_UPDATE_URLS = (FINAL_NOTICE,)
LAST_CHECK_KEY = "discovery.official_challenges.last_check"
CHINA_TIME = timezone(timedelta(hours=8))

# Each entry identifies the source location, the actual requirement and the
# phrases which must coexist in a user's topic. A field label alone cannot match.
OCEAN = {
    "id": "challenge-2024-08",
    "kind": "challenge",
    "source_kind": "original_call",
    "name": "海洋生态环境的遥感大数据智能预报",
    "homepage": ANNOUNCEMENT,
    "edition": "第十九届“挑战杯”全国大学生课外学术科技作品竞赛 2024 年度“揭榜挂帅”专项赛",
    "issuer": "自然资源部第二海洋研究所",
    "organizers": "共青团中央、中国科协、教育部、中国社会科学院、全国学联及承办地省级人民政府",
    "published_at": "2024-04-22",
    "topic_number": "第 8 题",
    "requirements": "使用多源卫星遥感数据，选择有代表性的海洋生态环境参数和应用场景，建立智能预报模型并开发演示软件。",
    "deliverables": "提交书面材料和演示系统。",
    "registration_notices": [
        {"published_at": "2024-04-22", "deadline": "2024-08-10", "url": ATTACHMENT},
    ],
    "deadline_note": "榜单第 8 题的报名栏列明 8 月 10 日前，作品提交另有独立栏。",
    "finished_notice": {"published_at": "2024-11-27", "url": FINAL_NOTICE, "label": "发榜单位终审通知"},
    "sources": [
        {"url": ANNOUNCEMENT, "location": "原发榜通知 · 四、具体榜单 · 第 8 题"},
        {"url": ATTACHMENT, "location": "官方榜单附件 · PDF 第 1 页 · 第 8 题"},
        {"url": FINAL_NOTICE, "location": "发榜单位终审通知 · 需求说明与终审结果"},
    ],
    "attachment_url": ATTACHMENT,
    "attachment_name": "官方榜单附件 · PDF 第 1 页 · 第 8 题",
    "verification": "官方发布榜单和发榜单位终审通知",
    "verified_at": "2026-12-10",
    "check_key": LAST_CHECK_KEY,
    "check_terms": ["海洋生态环境的遥感大数据智能预报", "终审决赛", "预报参数"],
}

RISK_ATTACHMENT = ATTACHMENT.split("#")[0] + "#page=2"
RISK_NOTICE = "https://www.ahjzu.edu.cn/auatw/2024/0604/c5718a233581/page.htm"
RISK = {
    "id": "challenge-2024-16", "kind": "challenge", "source_kind": "original_call",
    "name": "基于大模型的多模态风险内容识别技术研究",
    "homepage": RISK_NOTICE,
    "edition": OCEAN["edition"], "organizers": OCEAN["organizers"],
    "issuer": "中国联合网络通信集团有限公司", "topic_number": "第 16 题",
    "published_at": "2024-06-04", "verified_at": "2026-12-23", "static_snapshot": True,
    "verification": "人工核验高校通知与榜单附件",
    "requirements": "独立研发基于大模型的多模态风险内容识别系统，在服务器部署并确保系统可运行。",
    "deliverables": "作品文档和程序压缩包。",
    "registration_notices": [{"published_at": "2024-06-04", "deadline": "2024-08-05", "url": RISK_ATTACHMENT}],
    "deadline_note": "第 16 题报名栏原文为“8 月 5 日前”。",
    "attachment_url": RISK_ATTACHMENT, "attachment_name": "榜单附件 · PDF 第 2 页 · 第 16 题",
    "sources": [
        {"url": RISK_NOTICE, "location": "安徽建筑大学通知 · 第 16 题及发榜单位"},
        {"url": RISK_ATTACHMENT, "location": "榜单附件 · PDF 第 2 页 · 第 16 题"},
    ],
}

ENERGY_NOTICE = "https://cpp.cau.edu.cn/art/2026/5/23/art_23668_1115021.html"
ENERGY_LIST = "https://tw.njtech.edu.cn/info/1012/56220.htm"
ENERGY = {
    "id": "challenge-xa-202613", "kind": "challenge", "source_kind": "original_call",
    "name": "面向能源可信数据空间的多方安全协同与隐私保护技术创新解决方案",
    "homepage": ENERGY_LIST, "edition": "2026 年度中国青年科技创新“揭榜挂帅”擂台赛",
    "issuer": "国网山东省电力公司经济技术研究院", "topic_number": "XA-202613",
    "published_at": "2026-05-23", "verified_at": "2026-12-23", "static_snapshot": True,
    "verification": "人工核验历史榜题 · 中国农业大学转发通知与南京工业大学第一批榜单",
    "requirements": "题名关注能源可信数据空间中的多方安全协同与隐私保护。未核到单题原件、交付物、资格细则或延期通知。",
    "registration_notices": [{"published_at": "2026-05-23", "deadline": "2026-06-30", "url": ENERGY_NOTICE}],
    "registration_label": "全国系统报名为 2026 年 5 月 30 日至 6 月 30 日",
    "deadline_note": "中国农业大学植物保护学院另要求在 6 月 23 日 17:00 前向学院提交报名表办理盖章，仅适用于该学院。",
    "sources": [
        {"url": ENERGY_LIST, "location": "南京工业大学 · 第一批榜单 · XA-202613 及系统开放报名时间"},
        {"url": ENERGY_NOTICE, "location": "中国农业大学 · XA-202613 及四、赛程安排（一）报名安排"},
    ],
}

CATALOG = (OCEAN, RISK, ENERGY)
MATCH_RULES = {
    ENERGY["id"]: (
        (r"电力负荷|用电量|负荷预测|load forecast", r"预测|forecast", r"协作|多方|联邦学习|federated"),
        "可借鉴的历史需求。跨地区预测用电量是理解多方数据协作的一个切入点。",
        "榜单未指定联邦学习或负荷预测，也没有说明研究组与发榜单位存在合作。",
    ),
    RISK["id"]: (
        (r"图文|多模态|multimodal", r"内容安全|内容风险|风险内容|有害内容|仇恨|hate speech",
         r"识别|检测|分类|内容安全|hate speech"),
        "同样要识别图文风险，先读第 16 题的作品要求，看看怎样把识别方法做成可部署的系统。",
        "Hateful Memes 聚焦表情包中的仇恨表达，这道题还要求在服务器部署可运行的系统。",
    ),
    OCEAN["id"]: (
        (r"海洋|近海|滨海|海岸|ocean|marine|coastal", r"遥感|卫星|remote sensing|satellite",
         r"预报|预测|forecast|predict"),
        "榜题要求用多源卫星遥感数据预报海洋生态环境要素。当前方向同样利用遥感数据预测海洋环境指标。",
        "可以借鉴榜题先选一个预报参数和一个应用场景的做法，从一项指标和一个海域着手。",
    ),
}


def registration_status(record, today):
    notices = [notice for notice in record.get("registration_notices", []) if notice["published_at"] <= today]
    latest = max(notices, key=lambda item: item["published_at"], default=None)
    deadline = latest["deadline"] if latest else ""
    finished = record.get("finished_notice")
    closed = finished and finished["published_at"] <= today and (
        not latest or latest["published_at"] <= finished["published_at"]
    )
    if closed or (deadline and deadline < today):
        status = "已截止，可作选题参考"
    elif deadline and deadline >= today:
        status = "报名中"
    else:
        status = "报名状态待核实"
    return {"event_status": status, "deadline": deadline, "registration_evidence": latest}


def _snapshot(record):
    return {**record, **registration_status(record, datetime.now(CHINA_TIME).date().isoformat())}


def _refresh_record(store, record):
    if not record.get("finished_notice"):
        return {"status": "snapshot", "last_success_at": record["verified_at"]}
    last = store.get_kv(record["check_key"]) or record["verified_at"]
    if os.environ.get("SRA_ALLOW_CHALLENGE_SOURCES") != "1":
        return {"status": "snapshot", "last_success_at": last}
    try:
        response = http_get(record["finished_notice"]["url"], timeout=7, max_bytes=1024 * 1024)
        response.raise_for_status()
        page = plain(response.content.decode("utf-8"))
        if not all(term in page for term in record["check_terms"]):
            raise ValueError("官方通知格式或内容已变化")
    except CallLimitError as exc:
        return {"status": "error", "last_success_at": last,
                "error": "官方来源在限流等待期" if exc.reason == "rate_limited" else "本轮调用限制阻止了官方请求"}
    except (requests.RequestException, ValueError) as exc:
        return {"status": "error", "last_success_at": last,
                "error": "官方来源请求超时" if isinstance(exc, requests.Timeout) else "官方通知暂不可核对"}
    last = now()
    store.save_kv(record["check_key"], last)
    return {"status": "updated", "last_success_at": last}


def find_official_challenges(store, topics):
    matches = {}
    checks = {}
    for topic in topics:
        for record in CATALOG:
            patterns, reason, starter = MATCH_RULES[record["id"]]
            summary = topic.name + " " + topic.query
            if all(re.search(pattern, summary, re.I) for pattern in patterns):
                if record["id"] not in checks:
                    checks[record["id"]] = _refresh_record(store, record)
                snapshot = _snapshot(record)
                if snapshot["event_status"] == "报名中" and checks[record["id"]]["status"] != "updated":
                    snapshot["event_status"] = "报名状态待核实"
                matches.setdefault(topic.name, []).append({
                    **snapshot, "reason": reason, "starter": starter,
                    "last_success_at": checks[record["id"]]["last_success_at"],
                })
    if not matches:
        return {"status": "not_covered", "by_topic": {}}
    freshness = next((check for check in checks.values() if check["status"] == "error"),
                     next(iter(checks.values())))
    return {**freshness, "by_topic": matches}


def refresh_challenge(store, object_id):
    record = next((record for record in CATALOG if record["id"] == object_id), None)
    if not record:
        raise ValueError("榜题已移出已接入的官方来源")
    return {**_refresh_record(store, record), "challenge": _snapshot(record)}
