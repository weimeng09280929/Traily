"""Verified figure assets and local, caption-grounded discussion."""

from functools import lru_cache
import json
from pathlib import Path
import re

from core.workspace.discovery import work_key


@lru_cache(maxsize=1)
def _figures():
    path = Path(__file__).resolve().parents[2] / "content" / "discovery" / "paper-figures.json"
    return json.loads(path.read_text(encoding="utf-8"))


def figure_for_work(work):
    return _figures().get(work_key(work))


FIGURE_QUESTION = re.compile(r"图|曲线|坐标轴|(?:灰|黑|蓝|红)(?:色)?(?:的)?线|\bfigure\b", re.I)
EXPLANATION_QUESTION = re.compile(r"为什么|为何|怎么算|如何计算|会不会|误差|准确率|数据从|怎么做到|显著|原因")


def figure_discussion(candidate, reference, text):
    figure = candidate.get("figure") if candidate and reference.view == "figure" else None
    if not candidate:
        reply = "当前讨论找不到刚才选中的论文。可以从原推荐消息重新打开来源。"
    elif not figure:
        reply = f"当前选中的是《{candidate['work']['title']}》。这次讨论没有选中可核验的论文图。可以打开论文原文，先核对图号和图注。"
    else:
        answers = [item["text"] for item in figure["legend"]
                   if re.search(item["pattern"], text, re.I)]
        if not answers and re.search(r"图例|各(?:条|种)线|颜色|怎么读|怎么看", text):
            answers = [item["text"] for item in figure["legend"]]
        if answers and not EXPLANATION_QUESTION.search(text):
            reply = f"按《{candidate['work']['title']}》{figure['label']}的原始图注，" + "".join(answers)
        else:
            reply = (f"《{candidate['work']['title']}》{figure['label']}的图注只说明图中各项表示什么，"
                     f"还不足以回答这个问题。{figure['further_reading']}")
    return {
        "intent": "figure_discussion",
        "reply": reply,
        "figure_reading": {"reference": reference.model_dump(), "figure": figure,
                           "work": candidate["work"] if candidate else None},
    }
