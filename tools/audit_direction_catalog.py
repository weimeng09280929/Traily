"""Reproduce the edition-7 comparison offline from the public CCF release files.

See docs/direction-round1/catalog.md. This command neither fetches records nor
updates any application DB. A changed PDF needs a fresh editorial review.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata

from lxml import html
from pypdf import PdfReader


REPO = Path(__file__).resolve().parents[1]
BASE = REPO / "content/channel-evaluations/ccf-nis-2026.json"
PDF = "https://www.ccf.org.cn/ccf/contentcore/resource/download?ID=112CF3BF7E1140ACEB271ADAED12A67ADFABB8FF099E40C2759502A85C8A281F"
NIS = "https://www.ccf.org.cn/Academic_Evaluation/NIS/"
AI = "https://www.ccf.org.cn/Academic_Evaluation/AI/"
SCOPE = "网络与信息安全"
EXTRACT = "人工智能目录节选"
AI_CONFERENCES = [
    ("AAAI", "AAAI Conference on Artificial Intelligence"),
    ("NeurIPS", "Conference on Neural Information Processing Systems"),
    ("ACL", "Annual Meeting of the Association for Computational Linguistics"),
    ("CVPR", "IEEE/CVF Computer Vision and Pattern Recognition Conference"),
    ("ICCV", "International Conference on Computer Vision"),
    ("ICML", "International Conference on Machine Learning"),
    ("ICLR", "International Conference on Learning Representations"),
]
SECTIONS = {
    17: ("NIS", "journal", "A"),
    18: ("NIS", "journal", "B"),
    19: ("NIS", "journal", "C"),
    20: ("NIS", "conference", "A"),
    21: ("NIS", "conference", "B"),
    22: ("NIS", "conference", "C"),
    23: ("NIS", "conference", "C"),
    57: ("AI", "conference", "A"),
}


def compact(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


def category(path):
    values = []
    tables = html.fromstring(path.read_text(encoding="utf-8")).xpath('//ul[contains(@class,"x-list3")]')
    if len(tables) != 6:
        raise ValueError(f"分类页结构变化 {path.name}")
    for i, ul in enumerate(tables):
        rank = "ABC"[i % 3]
        if rank + "类" not in compact(ul.getprevious().text_content()):
            raise ValueError("分类页类别变化")
        for li in ul.xpath("./li")[1:]:
            cols = [" ".join(d.text_content().split()) for d in li.xpath("./div")]
            values.append(
                dict(
                    kind="journal" if i < 3 else "conference",
                    rank=rank,
                    index=int(cols[0]),
                    acronym=cols[1],
                    name=cols[2],
                )
            )
    return values


def check_pdf(path, entries):
    pdf = PdfReader(path)
    found = set()
    for number, (area, kind, rank) in SECTIONS.items():
        page = pdf.pages[number - 1].extract_text()
        if number in (17, 20, 57):
            assert ("网络与信息安全" if area == "NIS" else "人工智能") in compact(page)
            assert ("期刊" if kind == "journal" else "会议") in compact(page)
        if number != 23:
            assert rank + "类" in compact(page)
        for line in page.splitlines():
            start = re.match(r"^(\d+) +", line)
            if not start:
                continue
            key = f"{area}-{kind}-{rank}-{start[1]}"
            entry = entries[key]
            expected = compact(start[1] + entry["acronym"] + entry["name"])
            if (
                not compact(line).startswith(expected)
                or entry["page"] != number
                or entry["kind"] != kind
                or entry["rank"] != rank
                or key in found
            ):
                raise ValueError(f"目录条目不一致，请人工复核 {key} 第 {number} 页")
            found.add(key)
    if found != set(entries):
        raise ValueError(f"有未核对条目 {found ^ set(entries)}")


def compare(entry, listing):
    matches = [
        row
        for row in listing
        if row["kind"] == entry["kind"]
        and (
            compact(entry["name"]) == compact(row["name"])
            or entry["acronym"]
            and compact(entry["acronym"]) == compact(row["acronym"])
        )
    ]
    if not matches:
        return None, "分类页未列"
    if len(matches) != 1:
        raise ValueError("分类页对应关系不唯一")
    row = matches[0]
    diffs = []
    if entry["rank"] != row["rank"]:
        diffs.append("分类页为 " + row["rank"] + " 类")
    if row["acronym"] != entry["acronym"]:
        diffs.append("简称不同" if row["acronym"] else "分类页简称空白")
    if row["name"] != entry["name"]:
        diffs.append(
            "空格差异"
            if compact(row["name"]) == compact(entry["name"])
            else "全称不同" if row["name"] else "分类页全称空白"
        )
    return row, "，".join(diffs) or "一致"


def build(root, output):
    old = json.loads(BASE.read_text(encoding="utf-8"))
    pdf = root / "ccf-7.pdf"
    digest = sha256(pdf.read_bytes()).hexdigest()
    if digest != old["copy_sha256"]:
        raise ValueError("官方附件与已复核文件不同，请新建目录版本")
    notice = html.fromstring((root / "notice.html").read_text(encoding="utf-8"))
    assert notice.xpath('//a[contains(.,"第七版") and contains(.,"正式版")]/@href') == [PDF]
    entries = old["entries"] + [
        {
            "entry_id": f"AI-conference-A-{i}",
            "kind": "conference",
            "rank": "A",
            "acronym": short,
            "name": name,
            "page": 57,
            "aliases": [],
        }
        for i, (short, name) in enumerate(AI_CONFERENCES, 1)
    ]
    assert len(entries) == len({e["entry_id"] for e in entries}) == 70
    check_pdf(pdf, {entry["entry_id"]: entry for entry in entries})
    tables = {"NIS": category(root / "nis.html"), "AI": category(root / "ai.html")}
    rows = []
    for entry in entries:
        area = entry["entry_id"].split("-")[0]
        index = int(entry["entry_id"].split("-")[-1])
        row, diff = compare(entry, tables[area])
        entry.update(
            scope=SCOPE if area == "NIS" else EXTRACT,
            official_verified=True,
            number=index,
            category_url=NIS if area == "NIS" else AI,
        )
        if diff != "一致":
            entry["category_difference"] = diff
        if entry["name"] == "Cybersecurity":
            entry.update(
                issns=["2523-3246"],
                require_identifier=True,
                identifier_url="https://api.crossref.org/journals/2523-3246",
            )
        if entry["acronym"] == "CCS":
            entry["alias_basis"] = "Crossref 记录的 SIGSAC 完整会名。仅凭 CCS 缩写不匹配。"
            entry["alias_url"] = "https://api.crossref.org/works/10.1145/2660267.2660315"
        if entry["acronym"] == "NeurIPS":
            entry.update(
                aliases=["Neural Information Processing Systems"],
                source_id="https://openalex.org/S4363606243",
                alias_basis="仅配合 OpenAlex 会议来源标识使用。另核对正式论文集的年份与论文类型。",
                alias_url="https://openalex.org/S4363606243",
                alias_requires_id=True,
            )
        rows.append(
            {
                "entry_id": entry["entry_id"],
                "name": entry["name"],
                "short": entry["acronym"],
                "pdf_page": entry["page"],
                "pdf_row": index,
                "rank": entry["rank"],
                "local": "一致" if area == "NIS" else "新增节选",
                "category": row,
                "difference": diff,
            }
        )
    catalog = dict(
        name="CCF 第七版 · 网络与信息安全及人工智能目录节选",
        version="ccf-7-2026-verified-20261222",
        catalog_year=2026,
        publication_date=old["publication_date"],
        version_basis="以中国计算机学会 2026 年 3 月 31 日发布、4 月 9 日勘误后的第七版正式附件为准。已逐行核对第 17–23 页和第 57 页。",
        official_notice_url=old["official_notice_url"],
        source_url=PDF,
        sha256=digest,
        retrieved_at="2026-12-22",
        scope=SCOPE + "、" + EXTRACT,
        official_verified=True,
        coverage={"journals": 17, "conferences": 53},
        entries=entries,
    )
    report = dict(
        checked_at=catalog["retrieved_at"],
        release=catalog["official_notice_url"],
        documents=[
            dict(file=name, url=url, sha256=sha256((root / name).read_bytes()).hexdigest())
            for name, url in [
                ("notice.html", catalog["official_notice_url"]),
                ("ccf-7.pdf", PDF),
                ("nis.html", NIS),
                ("ai.html", AI),
            ]
        ],
        local_sha256=sha256(BASE.read_bytes()).hexdigest(),
        public_copy_matches_pdf=True,
        security_html_count=len(tables["NIS"]),
        compared=rows,
    )
    output.mkdir(exist_ok=True, parents=True)
    for name, value in (("ccf-verified-20261222.json", catalog), ("ccf-comparison.json", report)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"逐条核对通过 {len(entries)} 项。安全分类网页 {len(tables['NIS'])} 项。")
    for row in rows:
        if row["difference"] != "一致":
            print(row["short"], row["difference"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.sources, args.output)
