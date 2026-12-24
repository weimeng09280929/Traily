"""用 TokenDance 真实账单校准 ``core/llm/tokendance_catalog.py`` 的单价。

为什么需要这一步：目录里的单价最初是从文档和零散试算里估的，
但网关同一模型在不同上游渠道的实际价格可以差好几倍。科研点按 1:1
对齐微元，单价估错就意味着用户被多扣或少扣，并且和他在 TokenDance
后台看到的余额变化对不上账。

做法：拉最近 N 条真实用量，按模型把 (input_tokens, output_tokens, cost)
做一次最小二乘，解出输入/输出两个单价；样本太少解不出来就退化成
「按总 token 均摊」——不精确，但比拍脑袋的数字靠谱。

用法（在部署目录下）：

    python tools/calibrate_prices.py            # 只看差异，不改文件
    python tools/calibrate_prices.py --write    # 实际回写目录文件
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "core" / "llm" / "tokendance_catalog.py"
USAGE_URL = "https://tokendance.space/portal/api/v1/usage?limit=100"


def api_key() -> str:
    import os

    key = os.environ.get("TOKENDANCE_API_KEY")
    if key:
        return key
    env = ROOT / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("TOKENDANCE_API_KEY="):
                return line.split("=", 1)[1].strip()
    raise SystemExit("找不到 TOKENDANCE_API_KEY（环境变量或 .env 都没有）")


def fetch_usage(key: str) -> list[dict]:
    request = urllib.request.Request(
        USAGE_URL, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=40) as resp:
        return json.loads(resp.read().decode("utf-8")).get("items") or []


def fit(rows: list[tuple[int, int, int]]) -> tuple[float, float] | None:
    """解 cost ≈ a·in + b·out，返回每 1K token 的单价（微元）。

    只有一个样本时不返回结果：单点既分不开输入输出价，又极易是
    促销渠道或缓存命中的偶然值（实测偏差能到 30 倍）。目录里的
    文档标价在有多个观测前反而更可信。
    """
    if len(rows) < 2:
        return None
    total_in = sum(r[0] for r in rows)
    total_out = sum(r[1] for r in rows)
    total_cost = sum(r[2] for r in rows)
    flat = total_cost / max(1, total_in + total_out)
    if len(rows) < 4 or not total_in or not total_out:
        # 样本太少解不出两个参数，按「输入输出同价」均摊
        return flat * 1000, flat * 1000
    sxx = sum(r[0] * r[0] for r in rows)
    sxy = sum(r[0] * r[1] for r in rows)
    syy = sum(r[1] * r[1] for r in rows)
    sxz = sum(r[0] * r[2] for r in rows)
    syz = sum(r[1] * r[2] for r in rows)
    det = sxx * syy - sxy * sxy
    if abs(det) < 1e-9:
        return flat * 1000, flat * 1000
    a = (sxz * syy - syz * sxy) / det
    b = (syz * sxx - sxz * sxy) / det
    if a <= 0 or b <= 0:  # 样本噪声导致负单价，退回均摊
        return flat * 1000, flat * 1000
    # 输入价明显低于输出价（比值 < 1/3）基本都是 prompt 缓存命中打折造成的。
    # 这种折扣不是每次都有，按它定价会让预检低估、并发时穿透余额，
    # 所以退回均摊单价 —— 与网关账单总额一致，又不依赖缓存一定命中。
    if a / b < 1 / 3:
        return flat * 1000, flat * 1000
    return a * 1000, b * 1000


def measured(items: list[dict]) -> dict[str, tuple[int, int, int]]:
    grouped: dict[str, list[tuple[int, int, int]]] = {}
    for item in items:
        cost = item.get("effective_cost") or item.get("cost") or 0
        if not cost:
            continue
        grouped.setdefault(item.get("model_slug") or "", []).append(
            (int(item.get("input_tokens") or 0), int(item.get("output_tokens") or 0), int(cost))
        )
    result = {}
    for slug, rows in grouped.items():
        fitted = fit(rows)
        if fitted is None:
            continue
        cost_in, cost_out = fitted
        # 单价极小的模型多半是免费/试用渠道，写进目录会误导用户「白送」
        if cost_in < 1 and cost_out < 1:
            continue
        result[slug] = (round(cost_in), round(cost_out), len(rows))
    return result


def rewrite(updates: dict[str, tuple[int, int]]) -> int:
    text = CATALOG.read_text(encoding="utf-8")
    changed = 0
    for model_id, (cost_in, cost_out) in updates.items():
        # 匹配 ModelSpec("id", ... 换行后的两个单价数字
        pattern = re.compile(
            r'(ModelSpec\(\s*"' + re.escape(model_id) + r'"(?:[^)]*?))\b\d+(,\s*)\d+(,)',
            re.S,
        )

        def repl(match: re.Match) -> str:
            # 组 2 已经带上了分隔用的逗号，这里不能再补一个，否则会写成 "2319,, 2319"
            return f"{match.group(1)}{cost_in}{match.group(2)}{cost_out}{match.group(3)}"

        text, count = pattern.subn(repl, text, count=1)
        changed += count
    if changed:
        CATALOG.write_text(text, encoding="utf-8")
    return changed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="把校准结果写回目录文件")
    args = parser.parse_args()

    import sys

    sys.path.insert(0, str(ROOT))
    from core.llm import tokendance_catalog as catalog

    priced = measured(fetch_usage(api_key()))
    updates: dict[str, tuple[int, int]] = {}
    print(f"{'model':30}{'now in/out':>18}{'measured':>18}{'samples':>8}")
    for spec in catalog.MODELS:
        hit = priced.get(spec.id)
        if not hit:
            print(f"{spec.id:30}{spec.cost_in:>9}/{spec.cost_out:<8}{'—':>18}")
            continue
        cost_in, cost_out, n = hit
        drift = abs(cost_in - spec.cost_in) / max(1, spec.cost_in) + abs(cost_out - spec.cost_out) / max(1, spec.cost_out)
        mark = "  <- 偏差 >30%" if drift > 0.6 else ""
        print(f"{spec.id:30}{spec.cost_in:>9}/{spec.cost_out:<8}{cost_in:>9}/{cost_out:<8}{n:>8}{mark}")
        # 样本 < 2 的情况已经在 measured() 里被过滤掉了，这里都是有实测依据的
        updates[spec.id] = (cost_in, cost_out)

    if not args.write:
        print("\n只预览。加 --write 才会改文件。")
        return
    print(f"\n已改写 {rewrite(updates)} 个模型的单价。")


if __name__ == "__main__":
    main()
