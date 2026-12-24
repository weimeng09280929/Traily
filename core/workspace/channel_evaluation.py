"""Versioned channel directories and licensed local journal-data imports."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BUNDLED = Path(__file__).resolve().parents[2] / "content/channel-evaluations"
SYSTEMS = ("SCIE", "JCR_JIF", "CAS")
JOURNAL_LINKS = {
    "SCIE": "https://mjl.clarivate.com/",
    "JCR_JIF": "https://jcr.clarivate.com/",
    "CAS": "https://www.fenqubiao.com/",
}


def normal(value):
    value = unicodedata.normalize("NFKC", value).casefold()
    value = re.sub(r"\bproceedings\s+(?:of\s+)?(?:the\s+)?", "", value)
    value = re.sub(r"\b\d+(?:st|nd|rd|th)\b|\b(?:19|20)\d{2}\b", "", value)
    return "".join(c for c in value if c.isalnum())


def issn(value):
    raw = value.replace("-", "").upper()
    if not re.fullmatch(r"\d{7}[\dX]", raw):
        raise ValueError("ISSN 格式无效")
    digits = [int(c) for c in raw[:7]] + [10 if raw[-1] == "X" else int(raw[-1])]
    if sum(n * (8 - i) for i, n in enumerate(digits)) % 11:
        raise ValueError("ISSN 校验位无效")
    return raw[:4] + "-" + raw[4:]


class JournalRow(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    system: Literal["SCIE", "JCR_JIF", "CAS"]
    year: int = Field(ge=1900, le=2200, strict=True)
    version: str = Field(min_length=1, max_length=100)
    channel_id: str = Field(min_length=1, max_length=150)
    name: str = Field(min_length=1, max_length=500)
    issns: list[str] = Field(default_factory=list, max_length=10)
    source_id: str | None = None
    aliases: list[str] = Field(default_factory=list, max_length=30)
    subject: str = Field(min_length=1, max_length=200)
    subject_level: Literal["coverage", "jif_category", "major", "minor"]
    quartile: int | None = Field(default=None, ge=1, le=4, strict=True)
    indexed: bool | None = Field(default=None, strict=True)
    source_url: str = Field(min_length=1, max_length=2000)
    source_name: str = Field(min_length=1, max_length=300)
    license_note: str = Field(min_length=1, max_length=1000)

    @field_validator("issns")
    @classmethod
    def identifiers(cls, values):
        return sorted({issn(v) for v in values})

    @field_validator("source_id")
    @classmethod
    def channel_identifier(cls, value):
        if value is not None and not re.fullmatch(r"https://openalex.org/S[0-9]+", value):
            raise ValueError("source_id 须为 OpenAlex 渠道 S 标识，不能使用作品 W 标识")
        return value

    @field_validator("source_url")
    @classmethod
    def safe_url(cls, value):
        parsed = urlsplit(value)
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password or any(c.isspace() for c in value):
            raise ValueError("来源须为不含凭据的可追溯 HTTP(S) 地址")
        return value

    @model_validator(mode="after")
    def compatible(self):
        if not self.issns and not self.source_id:
            raise ValueError("年度期刊数据须至少有 ISSN 或渠道 source_id")
        if self.system == "SCIE":
            if self.subject_level != "coverage" or self.subject != "SCIE" or self.quartile is not None:
                raise ValueError("SCIE 只记录 coverage/SCIE 收录状态")
        elif self.system == "JCR_JIF":
            if self.subject_level != "jif_category" or self.quartile is None or self.indexed is not None:
                raise ValueError("JCR_JIF 须记录学科与 JIF 分区 1–4")
        elif self.subject_level not in ("major", "minor") or self.quartile is None or self.indexed is not None:
            raise ValueError("CAS 须记录大类/小类和分区 1–4")
        return self


def database():
    default = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ScientificAgent/channel-data"
    return Path(os.environ.get("SRA_CHANNEL_DATA_DB", default / "evaluations.sqlite"))


def import_rows(path, db=None):
    """Validate a whole batch before one SQLite transaction. Exact replay is idempotent."""
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(payload, list) or not payload or len(payload) > 100000:
        raise ValueError("输入须为非空 JSON 数组，最多十万条")
    rows = [JournalRow.model_validate(value).model_dump() for value in payload]
    target = Path(db or database())
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(target)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS channel_rows (row_key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        channels = {}
        existing = [json.loads(r[0]) for r in conn.execute("SELECT value FROM channel_rows")]
        identifier_owners = {}
        for row in existing + rows:
            for identifier in [*row["issns"], *([row["source_id"]] if row["source_id"] else [])]:
                identifier_key = (row["system"], row["version"], row["year"], identifier)
                owner = identifier_owners.setdefault(identifier_key, row["channel_id"])
                if owner != row["channel_id"]:
                    raise ValueError("同一渠道标识关联多个 channel_id，整批未导入")
            identity = (row["name"], tuple(row["issns"]), row["source_id"])
            key = (row["system"], row["version"], row["channel_id"])
            if key in channels and channels[key] != identity:
                raise ValueError("同渠道标识在同体系版本下的名称或渠道标识冲突")
            channels[key] = identity
        inserted = 0
        for row in rows:
            key = json.dumps([row[k] for k in ("system", "year", "version", "channel_id", "subject_level", "subject")])
            value = json.dumps(row, ensure_ascii=False, sort_keys=True)
            prior = conn.execute("SELECT value FROM channel_rows WHERE row_key=?", (key,)).fetchone()
            if prior and prior[0] != value:
                raise ValueError("同体系、年度版本、渠道和学科存在矛盾值，整批未导入")
            if prior is None:
                conn.execute("INSERT INTO channel_rows VALUES (?,?)", (key, value))
                inserted += 1
    return {"inserted": inserted, "received": len(rows)}


def journal_rows(db=None):
    path = Path(db or database())
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='channel_rows'").fetchone():
            return []  # A first failed transaction may leave an empty SQLite file.
        return [json.loads(r[0]) for r in conn.execute("SELECT value FROM channel_rows ORDER BY row_key")]


@lru_cache(maxsize=12)
def _read_file(path, modified):
    return json.loads(path.read_text(encoding="utf8"))


def catalogs():
    files = sorted(BUNDLED.glob("ccf-*.json"))
    return sorted((_read_file(p, p.stat().st_mtime_ns) for p in files),
                  key=lambda item: (item["catalog_year"], item["retrieved_at"]))


def kind(record):
    work = record.get("work_type") or ""
    source = record.get("source_type")
    if (work in ("preprint", "posted-content") or record.get("version") == "preprint" or record.get("paper_form") == "preprint"
            or re.search(r"^(?:https?://doi.org/)?10\.48550/arxiv\.", record.get("doi") or "", re.I)
            or normal(record.get("venue") or "") in {"arxiv", "biorxiv", "medrxiv"}):
        return "preprint"
    if (work == "journal-article" and source == "conference"
            or work in ("conference-paper", "proceedings-article") and source == "journal"):
        return "unknown"
    if work == "journal-article" or work in ("article", "review") and source == "journal":
        return "journal"
    if (work in ("proceedings-article", "conference-paper", "full-paper", "regular-paper",
                 "short-paper", "demo", "findings", "workshop", "technical-brief", "summary")
            or work == "article" and source == "conference"):
        return "conference"
    return "unknown"


def names(entry):
    return {normal(entry["name"]), *[normal(a) for a in entry.get("aliases", []) if len(normal(a)) >= 12]}


def identifiers(record):
    values = list(record.get("issn") or []) + ([record["issn_l"]] if record.get("issn_l") else [])
    return {v.replace("-", "").upper() for v in values if isinstance(v, str)}


def channel_match(record, entries):
    name = normal(record.get("venue") or "")
    matching = []
    conflict = False
    for entry in entries:
        same_name = name in names(entry)
        same_id = bool(identifiers(record) & {s.replace("-", "").upper() for s in entry.get("issns", [])}
                       or record.get("source_id") and record["source_id"] == entry.get("source_id"))
        if same_id and not same_name:
            conflict = True
        if same_name:
            if not same_id and (entry.get("require_identifier") or
                                entry.get("alias_requires_id") and name != normal(entry["name"])):
                conflict = True
            if (identifiers(record) and entry.get("issns") and not identifiers(record) & {s.replace("-", "").upper() for s in entry["issns"]}
                    or record.get("source_id") and entry.get("source_id") and record["source_id"] != entry["source_id"]):
                conflict = True
            matching.append(entry)
    distinct = {e.get("entry_id", e.get("channel_id")) for e in matching}
    if conflict or len(distinct) > 1:
        return "review", []
    return ("matched", matching) if matching else ("unmatched", [])


def publication_evidence(record, entry):
    """Verified annotations may classify an existing work, never supply a hit."""
    path = BUNDLED.parent / "discovery/publication-types.json"
    for item in _read_file(path, path.stat().st_mtime_ns):
        if (not entry or item["entry_id"] != entry["entry_id"] or item["year"] != record.get("year")
                or normal(item["title"]) != normal(record.get("title") or "")
                or normal(item["first_author"]) != normal((record.get("authors") or [""])[0])):
            continue
        if item.get("doi") and item["doi"] == (record.get("doi") or "").casefold():
            return item
        if item.get("publication_url") and item["publication_url"] in (
                record.get("landing_url"), record.get("source_url")) and not record.get("doi"):
            return item
    return None


def applicability(record, entry):
    """Venue recognition and evidence about the particular paper are separate."""
    channel = kind(record)
    if channel == "preprint":
        return {"status": "excluded", "label": "预印本不适用正式发表评价"}
    if channel != "conference":
        return {"status": "journal" if channel == "journal" else "review",
                "label": "期刊渠道" if channel == "journal" else "待核对渠道类型"}
    form = (record.get("paper_form") or record.get("work_type") or "").replace("-", " ")
    venue = record.get("venue") or ""
    # Some listed conferences themselves contain “Workshop”. Their own name is
    # not proof of a satellite workshop or of a full-length paper.
    detail = " ".join([form, record.get("track") or "", record.get("raw_venue") or "",
                       venue if not entry else ""])
    title = record.get("title") or ""
    if re.match(r"^\s*[\[(]?(?:short paper|demo|findings|summary|technical brief|workshop|poster)[\]):\s-]", title, re.I):
        detail += " " + title[:20]
    for pattern, label in ((r"short(?: paper)?s?", "短文"), (r"demo(?:nstration)?s?", "Demo"),
                           (r"findings", "Findings"), (r"technical briefs?", "技术简报"),
                           (r"summar(?:y|ies)", "摘要"), (r"posters?", "海报"),
                           (r"workshops?|companion|satellite", "伴随会议或 Workshop")):
        if re.search(r"\b(?:" + pattern + r")\b", detail, re.I):
            if (label.startswith("伴随") and entry and "workshop" in entry["name"].casefold()
                    and normal(record.get("raw_venue") or venue) in names(entry)
                    and not re.search(r"workshop|companion|satellite", form + (record.get("track") or ""), re.I)):
                continue
            return {"status": "excluded", "label": label + "不适用主会长文类别"}
    proof = publication_evidence(record, entry)
    if proof and record.get("paper_form") != "unknown":
        return {"status": "eligible", "label": "主会正式长文（" + proof["form"].title() + " paper）",
                "evidence": proof}
    if form.casefold() in ("full", "full paper", "regular", "regular paper"):
        if record.get("track") == "main" and record.get("form_source"):
            return {"status": "eligible", "label": "主会正式长文（" + form.split()[0].title() + " paper）",
                    "evidence": {"basis": "主会及长文类型据作品来源核对。",
                                 "sources": [{"label": "作品类型依据", "url": record["form_source"]}]}}
    return {"status": "review", "label": "待核对是否为主会 Full / Regular 长文"}


def evaluate(identity, year=None, ccf_version=None, journal_versions=None, db=None, *, rows=None):
    available_catalogs = catalogs()
    selected = next((c for c in available_catalogs if c["version"] == ccf_version), None) if ccf_version else (available_catalogs[-1] if available_catalogs else None)
    if ccf_version and selected is None:
        raise ValueError("所选 CCF 目录版本不存在")
    adopted = identity.get("adopted")
    adopted = adopted if identity.get("status") in ("matched", "confirmed", "corrected", "querying") else None
    base = {"identity_revision": identity.get("revision", 0), "catalogs": [{"version": c["version"], "name": c["name"]} for c in available_catalogs],
            "ccf_version": selected["version"] if selected else None,
            "scope_notice": "评价对象是发表渠道。当前覆盖" + (selected["scope"] if selected else "范围待核对") + "。",
            "linked_formal_version": bool(identity.get("local", {}).get("version") == "preprint" and adopted and kind(adopted) in ("journal", "conference"))}
    if not adopted or not adopted.get("venue") and kind(adopted) != "preprint":
        return {**base, "status": "pending", "label": "待确认发表出处", "year": year,
                "ccf": {"label": "待确认发表出处"}, "journals": {}}
    channel_kind = kind(adopted)
    selected_year = year if year is not None else adopted.get("year")
    rows = (journal_rows(db) if rows is None else rows) if channel_kind == "journal" else []
    ccf = {"status": "unmatched", "label": "当前已收录目录未匹配", "catalog": {k:v for k,v in selected.items() if k != "entries"} if selected else None}
    if selected:
        entries = [e for e in selected["entries"] if e["kind"] == channel_kind]
        match, found = channel_match(adopted, entries)
        ccf.update(status=match, label="渠道标识或名称待核对" if match == "review" else ccf["label"])
        if found:
            ccf.update(entry=found[0], label="CCF " + found[0]["rank"] + " 类",
                       basis="渠道类型与规范全称或已核对的完整别名一致")
    if channel_kind == "preprint":
        ccf.update(status="not_applicable", label="预印本不适用")
    elif channel_kind == "unknown":
        ccf.update(status="review", label="待核对发表渠道类型")
    ccf["applicability"] = applicability(adopted, ccf.get("entry"))
    journals = {}
    for system in SYSTEMS:
        if channel_kind in ("conference", "preprint"):
            journals[system] = {"status": "not_applicable", "label": "不适用", "rows": [], "versions": []}
            continue
        if channel_kind != "journal":
            journals[system] = {"status": "review", "label": "待核对渠道类型", "rows": [], "versions": []}
            continue
        system_rows = [r for r in rows if r["system"] == system]
        match, found = channel_match(adopted, system_rows)
        versions = sorted({(r["year"], r["version"]) for r in found})
        requested_version = (journal_versions or {}).get(system)
        filtered = [r for r in found if r["year"] == selected_year and (not requested_version or r["version"] == requested_version)]
        ambiguous = len({r["version"] for r in filtered}) > 1
        status = "review" if match == "review" or ambiguous else "verified" if filtered else "missing"
        gap = ("本地尚未导入该体系的授权数据" if not system_rows else
               "未核实该刊的标识或全称" if not found else
               "发表年份未知，请选择已有年度" if not selected_year else
               f"缺少该刊 {selected_year} 年" + ("所选版本" if requested_version else "") + "的数据")
        journals[system] = {"status": status, "official_url": JOURNAL_LINKS[system],
            "gap": gap if status == "missing" else "",
            "label": "渠道标识或版本待核对" if status == "review" else "已有年度数据" if filtered else "该年度未核验",
            "year": selected_year, "version": requested_version or (filtered[0]["version"] if filtered and not ambiguous else None),
            "versions": [{"year": y, "version": v} for y, v in versions],
            "rows": filtered if status == "verified" else []}
    fingerprint = sha256(json.dumps([adopted, ccf, journals, selected_year],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return {**base, "status": "evaluated", "label": "发表渠道评价", "adopted_channel": adopted,
            "kind": channel_kind, "year": selected_year, "ccf": ccf, "journals": journals,
            "fingerprint": fingerprint}


def summary(result):
    if result["status"] == "pending":
        return result["label"]
    ccf = result["ccf"]
    entry = ccf.get("entry")
    parts = [(("会议场所 " if result["kind"] == "conference" else "期刊 ") if entry else "") + ccf["label"]]
    if entry:
        parts.append("第七版 · " + entry.get("scope", ccf["catalog"]["scope"]))
    if result["kind"] == "conference":
        parts.append("本篇" + ccf["applicability"]["label"])
    if result["kind"] == "journal":
        parts.append(str(result["year"] or "年份未知"))
        for system, level, field in (("SCIE", "coverage", "SCIE"), ("JCR_JIF", "jif_category", "JCR JIF"),
                                     ("CAS", "major", "中科院大类"), ("CAS", "minor", "中科院小类")):
            data = result["journals"][system]
            rows = [r for r in data["rows"] if r["subject_level"] == level]
            if not rows:
                detail = "该层级未核验" if data["status"] == "verified" else data["label"]
            elif len(rows) > 1:
                detail = str(len(rows)) + " 条学科结果（详情）"
            elif system == "SCIE":
                detail = {True:"已收录", False:"未收录", None:"状态未知"}[rows[0]["indexed"]]
            else:
                val = str(rows[0]["quartile"])
                detail = rows[0]["subject"] + " " + ("Q" + val if system == "JCR_JIF" else val + " 区")
            parts.append(field + " " + detail)
    if result["kind"] == "conference":
        parts.append("期刊收录与分区不适用")
    return " · ".join(parts)
