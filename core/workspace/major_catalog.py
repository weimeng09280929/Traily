"""Local, edition-independent study choices and separately verified team evidence.

注意 ``project_domain`` 与 ``core/research_scope.PUBLIC_DOMAINS`` 是两件事：

- 目录只负责把「我是学环境科学的」翻成可选的起步方向，**不代表该领域开放新建**；
- 若某专业的 ``project_domain`` 已退为历史领域（当前 ``environmental-science``
  指向 ``engineering``），前端 ``statedMajorDomain`` 会因为下拉框里没有这个
  值而不自动填充，改为让用户从开放领域里选——不会静默创建无法运行的项目。

因此这里**不回改目录数据**：历史专业照样能识别、能看方向，只是落不到新项目上。
"""

from functools import lru_cache
import json
from pathlib import Path
import re


CONTENT = Path(__file__).resolve().parents[2] / "content" / "discovery"
MAJOR_PREFIX = re.compile(r"^(?:(?:我)?(?:是|学(?:的是)?|读(?:的是)?|本科读)\s*)?")
MAJOR_END = r"(?=$|[，,。！；、\s]|的|专业|方向|学生|大[一二三四]|本科)"
MAJOR_STATEMENT = re.compile(r"^(?:我(?:是|学|读)|本科(?:读|学)).{1,30}?(?:专业|系)(?:[，,。\s]|$)")


@lru_cache(maxsize=1)
def catalogs():
    return json.loads((CONTENT / "major-catalog.json").read_text(encoding="utf-8"))


def major_for(text):
    name = MAJOR_PREFIX.sub("", text.strip(), count=1)
    return next((major for major in catalogs()
                 if any(re.match(re.escape(alias) + MAJOR_END, name, re.I) for alias in major["aliases"])), None)


def major_openings():
    return [{"aliases": major["aliases"], "domain": major["project_domain"]} for major in catalogs()]


def question_from(catalog, question_id):
    for direction in catalog["directions"]:
        for question in direction["questions"]:
            if question["id"] == question_id:
                return {**question, "direction": direction["name"], "major": catalog["name"], "major_id": catalog["id"]}
    return None


@lru_cache(maxsize=1)
def _team_sources():
    return json.loads((CONTENT / "topic-teams.json").read_text(encoding="utf-8"))


def teams_for(question_id, candidates, topics):
    from core.workspace.discovery import work_key

    names = {t.name for t in topics}
    works = {work_key(c["work"]): c for c in candidates}
    results = []
    for team in _team_sources():
        matched = [works[k] for k in team["work_keys"] if k in works]
        if team.get("reading_hint") or team.get("is_person"):
            matched = [c for c in matched if c["work"]["title"].casefold() == team["publication"].casefold()]
        if team.get("works"):
            titles = {w["doi"]: w["title"].casefold() for w in team["works"]}
            matched = [c for c in matched if titles.get(c["work"]["doi"].casefold()) == c["work"]["title"].casefold()]
        if not (matched or question_id in team["question_ids"] or names.intersection(team.get("topics", []))):
            continue
        results.append({**team, "listed_work_found": bool(matched),
                        "matched_ids": [c["id"] for c in matched]})
    return results
