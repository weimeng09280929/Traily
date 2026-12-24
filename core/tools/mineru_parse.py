"""MinerU 开源 PDF 文档解析引擎集成。

用于把上传的 PDF 解析成结构化文本与版面信息，是文献入库的前置步骤。

MinerU 是 opendatalab 开源的 PDF→结构化内容深度解析工具，支持：
- 多层章节结构（含页码）
- 图/表识别（含 caption 与位置）
- LaTeX 公式抽取
- 参考文献解析
- 多种输出格式（markdown / json / layout）

三种解析模式（优雅降级）：
- api  ：MinerU 云端 API v4（`MINERU_API_TOKEN` 或 `MINERU_API_KEY` 任一存在即启用）
- local：本地安装 mineru（如 `pip install magic-pdf`）时通过 subprocess 调用
- fallback：MinerU 不可用时回退到 pypdf 简单文本提取

无 API key / 未安装时 `is_available()` 返回 False，所有调用不抛异常，
调用方应自行检查可用性。

注意：云端解析会把 PDF 上传到 mineru.net。涉及未发表内容时请改用本地模式
或 `parse_pdf_locally()`。
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import subprocess
import shutil
import time
from dataclasses import dataclass, field, asdict
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


# ===========================================================================
# 数据结构
# ===========================================================================


@dataclass
class MinerUSection:
    """结构化章节。"""

    heading: str
    level: int = 1
    page: int = 0
    text: str = ""


@dataclass
class MinerUFigure:
    """结构化图。"""

    caption: str = ""
    page: int = 0
    figure_id: str = ""
    note: str = ""


@dataclass
class MinerUTable:
    """结构化表。"""

    caption: str = ""
    page: int = 0
    table_id: str = ""
    rows: list[list[str]] = field(default_factory=list)


@dataclass
class MinerUDocument:
    """MinerU 解析结果。"""

    doc_id: str
    title: str = ""
    sections: list[MinerUSection] = field(default_factory=list)
    figures: list[MinerUFigure] = field(default_factory=list)
    tables: list[MinerUTable] = field(default_factory=list)
    equations: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    full_text: str = ""
    mode: str = "fallback"  # api / local / fallback
    parse_meta: dict = field(default_factory=dict)
    # 按阅读顺序排列的内容块：{"kind": "heading"|"text"|"table"|"equation",
    # "text": ..., "page": ..., "level": ...}。
    #
    # 为什么要多存这一份：sections 只保留正文，表格 HTML 被塞进
    # parse_meta["table_html"]，公式只进 equations 列表——三者在原文里的
    # 先后关系全部丢失。切块时只能退化成「按 section 取纯文本」，于是
    # 「表 2 比 BM25 高多少」这类问题永远检索不到表格，因为表格从来没
    # 进过 paper_chunks。保留有序块流，切块才能「表格整块不切、公式跟
    # 上下文走」。
    blocks: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ===========================================================================
# 表格还原
# ===========================================================================


class _TableRows(HTMLParser):
    """把 MinerU 的 ``table_body`` HTML 还原成「一行一个列表」。

    只认 tr / td / th，不碰样式和嵌套表。论文表格最多两层合并单元格，
    这里不做 rowspan/colspan 展开——展开需要知道整张表的网格，而我们的
    用途是**检索**：只要单元格文字按行归拢，模型就能读出「Table 1 里
    BPR 在 Top20 上是 96.26」这种关系，视觉对齐精度无关紧要。
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            if not self.rows:
                self.rows.append([])
            text = " ".join("".join(self._cell).split())
            self.rows[-1].append(text)
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def close(self):
        # MinerU 的 table_body 偶尔会被截断（``<td>96.26`` 没有闭合），
        # 只靠 endtag 收尾会把这格内容整段丢掉。这里把残留单元格补收一下：
        # 少一列远好过整张表的最后一行凭空消失。
        super().close()
        if self._cell is not None:
            text = " ".join("".join(self._cell).split())
            if not self.rows:
                self.rows.append([])
            self.rows[-1].append(text)
            self._cell = None


def html_table_text(html: str) -> str:
    """表格 HTML → 管道分隔的纯文本（一行一行）。

    为什么不用 HTML 原样：下游 chunk 打分是纯文本词面匹配，``<td>`` 这些
    标签会变成噪声词，而管道分隔的形态既保留行列、又天然干净可读。
    """
    if not html or "<" not in html:
        return " ".join((html or "").split())
    parser = _TableRows()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # 畸形 HTML 不能让整篇解析失败
        return " ".join(re.sub(r"<[^>]+>", " ", html).split())
    lines = [" | ".join(cell for cell in row if cell) for row in parser.rows]
    return "\n".join(line for line in lines if line.strip())


def propagate_table_captions(blocks: list[dict]) -> list[dict]:
    """把题注补给紧邻的无题注表格。

    MinerU 常把一张宽表拆成两三个内容块：数据行一块、题注连同部分行
    再一块，而且**题注不一定在前**。实测 BPR 论文的表 1 就是这样——含
    ``Index size`` 列（2.0GB）的那块没有题注，题注单独在后面一块里。
    结果问「表 1 里索引多大」时，命中的是带题注但缺这几列的那块，
    数据明明在库里却检索不到。

    规则收紧到不可能误判的程度：只对「相邻块、同为 table、同页、
    且本块原本无题注」的块补，且题注必须像 ``Table N`` 开头。
    补错了会把两块不同表的数据挂到同一个题注下，比漏补更糟。
    """
    if not isinstance(blocks, list):
        return blocks
    # 收集每块可见的题注（自己的，或紧邻同页表格的）。
    candidates = []
    for index, block in enumerate(blocks):
        if not isinstance(block, dict) or (block.get("kind") or "") != "table":
            candidates.append("")
            continue
        own = " ".join((block.get("caption") or "").split())
        if own:
            candidates.append(own)
            continue
        inherited = ""
        for neighbour in (index - 1, index + 1):
            if not 0 <= neighbour < len(blocks):
                continue
            other = blocks[neighbour]
            if not isinstance(other, dict) or (other.get("kind") or "") != "table":
                continue
            caption = " ".join((other.get("caption") or "").split())
            page, other_page = block.get("page"), other.get("page")
            # 页号不可比时（旧解析器没有页号）只靠相邻关系判断。
            same_page = page is None or other_page is None or page == other_page
            if caption and same_page and re.match(r"(?i)\s*(?:table|表)\s*\d+", caption):
                inherited = caption
                break
        candidates.append(inherited)

    for block, caption in zip(blocks, candidates):
        if not caption or not isinstance(block, dict):
            continue
        if (block.get("kind") or "") != "table":
            continue
        if " ".join((block.get("caption") or "").split()):
            continue
        block["caption"] = caption
        # 题注也要进正文：切块时靠它做检索锚点，只放元数据等于没写。
        text = block.get("text") or ""
        if caption not in text:
            block["text"] = (caption + "\n" + text).strip()
    return blocks


# ===========================================================================
# 客户端
# ===========================================================================


class MinerUClient:
    """MinerU 解析客户端。

    使用示例：
        client = MinerUClient()
        if client.is_available():
            doc = client.parse_pdf("paper.pdf")
            print(doc.sections)
    """

    def __init__(self, api_key: Optional[str] = None, base_url: Optional[str] = None):
        # 兼容两个名字：文档/控制台写的是 MINERU_API_TOKEN（和官方 MCP 一致），
        # 早期代码用的是 MINERU_API_KEY。只认一个会让「按文档配了 token 却静默
        # 失效」，这种坑排查起来极费时间，所以两个都读。
        self.api_key = (
            api_key
            or os.getenv("MINERU_API_KEY", "")
            or os.getenv("MINERU_API_TOKEN", "")
        ).strip()
        # v4 域名。旧默认值 api.mineru.net/v1 整条路径都已下线。
        self.base_url = (
            base_url or os.getenv("MINERU_BASE_URL", "https://mineru.net/api/v4")
        ).rstrip("/")
        self._mode = self._detect_mode()

    def is_available(self) -> bool:
        """是否可调用 MinerU（API 或本地安装）。"""
        return self._mode in ("api", "local")

    @property
    def mode(self) -> str:
        return self._mode

    def _detect_mode(self) -> str:
        """检测可用的解析模式（api > local > fallback）。"""
        if self.api_key:
            return "api"
        # 检测本地是否安装了 mineru CLI
        if shutil.which("mineru"):
            return "local"
        try:
            import magic_pdf  # noqa: F401
            return "local"
        except ImportError:
            pass
        return "fallback"

    # ----- 主入口 -----

    def parse_pdf(self, pdf_path: str | Path) -> MinerUDocument:
        """解析 PDF 文件，返回结构化文档。

        失败时优雅降级到 fallback 模式（pypdf 简单文本提取）。
        """
        pdf_path = Path(pdf_path)
        if not pdf_path.exists():
            raise FileNotFoundError(f"PDF 文件不存在：{pdf_path}")

        if self._mode == "api":
            try:
                return self._parse_via_api(pdf_path)
            except Exception as e:
                logger.warning("MinerU API 解析失败，降级到 fallback：%s", e)

        if self._mode == "local":
            try:
                return self._parse_via_local(pdf_path)
            except Exception as e:
                logger.warning("MinerU 本地解析失败，降级到 fallback：%s", e)

        # fallback
        return self._parse_fallback(pdf_path)

    # ----- API 模式 -----

    def _parse_via_api(self, pdf_path: Path) -> MinerUDocument:
        """通过 MinerU 云端 API 解析（v4 协议）。

        流程（官方 2026 版）：
        1. ``POST /api/v4/file-urls/batch`` 申请上传链接，拿到 batch_id + 预签名 PUT 地址；
        2. ``PUT <预签名地址>`` 上传本地文件——**上传完成即自动提交解析**，
           不需要再调一次建任务接口；
        3. ``GET /api/v4/extract-results/batch/{batch_id}`` 轮询，
           state 到 ``done`` 时拿 ``full_zip_url``；
        4. 下载 zip，读其中的 ``full.md``（Markdown 正文）与 ``*_content_list.json``。

        旧实现调的是 ``api.mineru.net/v1/file/upload``，域名和路径都已下线，
        配了 key 也只会 404——这才是「MinerU 配了却仍走 pypdf」的真正原因。
        """
        try:
            import requests  # type: ignore
        except ImportError:
            raise RuntimeError("需要 requests 库支持 MinerU API 调用")

        headers = {"Authorization": f"Bearer {self.api_key}"}
        # vlm 版对公式/表格的还原明显好于 pipeline，正是我们要的那部分能力。
        model_version = os.environ.get("MINERU_MODEL_VERSION", "vlm").strip() or "vlm"

        # 1. 申请上传链接
        apply_resp = requests.post(
            f"{self.base_url}/file-urls/batch",
            headers={**headers, "Content-Type": "application/json"},
            json={"files": [{"name": pdf_path.name}], "model_version": model_version},
            timeout=60,
        )
        apply_resp.raise_for_status()
        applied = apply_resp.json()
        if applied.get("code") != 0:
            raise RuntimeError(f"申请上传链接失败：{applied.get('msg') or applied}")
        file_urls = (applied.get("data") or {}).get("file_urls") or []
        batch_id = (applied.get("data") or {}).get("batch_id") or ""
        if not file_urls:
            raise RuntimeError("MinerU 未返回上传链接")

        # 2. 上传。官方明确要求这里不要带 Content-Type，带上反而会被预签名校验拒绝。
        with open(pdf_path, "rb") as handle:
            upload = requests.put(file_urls[0], data=handle, timeout=300)
        upload.raise_for_status()

        # 3. 轮询。解析是异步的，一篇十页论文实测十几秒到一分钟。
        deadline = time.monotonic() + float(os.environ.get("MINERU_TIMEOUT", "300"))
        state, result = "pending", {}
        while time.monotonic() < deadline:
            poll = requests.get(
                f"{self.base_url}/extract-results/batch/{batch_id}",
                headers=headers, timeout=60,
            )
            poll.raise_for_status()
            payload = poll.json()
            if payload.get("code") != 0:
                raise RuntimeError(f"查询解析结果失败：{payload.get('msg') or payload}")
            items = ((payload.get("data") or {}).get("extract_result")
                     or (payload.get("data") or {}).get("extract_results") or [])
            if isinstance(items, dict):
                items = [items]
            if items:
                result = items[0]
                state = result.get("state") or "pending"
                if state in ("done", "failed"):
                    break
            time.sleep(3)

        if state != "done":
            reason = result.get("err_msg") or ("超时未完成" if state != "failed" else "解析失败")
            raise RuntimeError(f"MinerU 解析未成功（state={state}）：{reason}")

        zip_url = result.get("full_zip_url") or ""
        if not zip_url:
            raise RuntimeError("MinerU 返回成功但没有结果下载地址")

        # 4. 取回并解包
        bundle = requests.get(zip_url, timeout=300)
        bundle.raise_for_status()
        doc = self._parse_zip_bundle(bundle.content, pdf_path, model_version=model_version)
        doc.parse_meta["batch_id"] = batch_id
        return doc

    def _parse_zip_bundle(self, payload: bytes, pdf_path: Path, *, model_version: str) -> MinerUDocument:
        """把结果压缩包解成 MinerUDocument。

        优先读 ``*_content_list.json``：它把正文、表格、公式都按阅读顺序
        切成带 type 的块，表格是结构化的（含 html/行列），公式是 LaTeX。
        没有它就是老版本输出，退回读 ``full.md``。
        """
        import zipfile

        try:
            archive = zipfile.ZipFile(io.BytesIO(payload))
        except zipfile.BadZipFile as exc:
            raise RuntimeError(f"MinerU 结果不是有效压缩包：{exc}")

        names = archive.namelist()
        content_name = next((n for n in names if n.endswith("_content_list.json")), "")
        md_name = next((n for n in names if n.endswith("full.md")), "")

        if content_name:
            raw = archive.read(content_name).decode("utf-8", errors="ignore")
            doc = self._parse_content_list(raw, pdf_path, model_version=model_version)
            # 同时保留 Markdown：表格的 Markdown 形态是现有阅读链路最认的格式。
            if md_name:
                doc.parse_meta["markdown"] = archive.read(md_name).decode("utf-8", errors="ignore")
            return doc
        if md_name:
            md_text = archive.read(md_name).decode("utf-8", errors="ignore")
            doc = self._parse_markdown_to_doc(md_text, pdf_path, mode="api")
            doc.parse_meta["model_version"] = model_version
            return doc
        raise RuntimeError(f"结果压缩包里没有可用正文（{', '.join(names[:6])}）")

    def _parse_content_list(self, raw: str, pdf_path: Path, *, model_version: str) -> MinerUDocument:
        """解析 MinerU 的 content_list.json。

        结构是 ``[{"type": "text"|"table"|"equation"|"image", "text": ..., "page_idx": ...}]``，
        按文档阅读顺序排列。这里按 type 分流：正文进 sections、表格进 tables
        （保留 HTML 形态的单元格结构），公式进 equations。
        """
        doc = MinerUDocument(
            doc_id=f"mineru:{pdf_path.stem}",
            title=pdf_path.stem,
            mode="api",
            parse_meta={"source": "mineru_v4", "path": str(pdf_path), "model_version": model_version},
        )
        try:
            blocks = json.loads(raw)
        except json.JSONDecodeError:
            # 内容清单坏了不能连累整篇：退回空结构，调用方会看到 full_text 为空。
            doc.parse_meta["error"] = "content_list.json 解析失败"
            return doc
        if not isinstance(blocks, list):
            doc.parse_meta["error"] = "content_list.json 结构异常"
            return doc

        current: Optional[MinerUSection] = None
        text_parts: list[str] = []
        for index, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            kind = (block.get("type") or "").lower()
            page = int(block.get("page_idx") or 0) + 1  # API 的 page_idx 从 0 起
            body = (block.get("text") or "").strip()

            if kind in ("text", "list"):
                if not body:
                    continue
                # 层级标记会出现在 text_level 里；缺省按正文处理。
                level = int(block.get("text_level") or 0)
                if level > 0:
                    current = MinerUSection(heading=body[:200], level=level, page=page, text="")
                    doc.sections.append(current)
                    if level == 1 and doc.title == pdf_path.stem:
                        doc.title = body[:200]
                    doc.blocks.append({"kind": "heading", "text": body[:200],
                                       "page": page, "level": level})
                else:
                    if current is None:
                        current = MinerUSection(heading="", level=0, page=page, text="")
                        doc.sections.append(current)
                    current.text += body + "\n"
                    doc.blocks.append({"kind": "text", "text": body, "page": page})
                text_parts.append(body)
            elif kind == "table":
                # table_body 是 HTML 表格，行列关系完整保留；caption 单独给。
                caption = ((block.get("table_caption") or [""])[0] if isinstance(
                    block.get("table_caption"), list) else str(block.get("table_caption") or ""))
                doc.tables.append(MinerUTable(
                    caption=caption,
                    page=page,
                    table_id=f"t{index}",
                    rows=[],
                ))
                html = block.get("table_body") or ""
                if html:
                    doc.parse_meta.setdefault("table_html", []).append(html)
                    # 转成管道分隔的纯文本再进块流：下游检索是纯文本打分，
                    # 直接塞 HTML 标签会污染词面（`<td>` 里的 td 会被当词）。
                    # 题注必须并进来——「表 2」本身是最强的检索锚点。
                    rendered = html_table_text(html)
                    if rendered:
                        doc.blocks.append({
                            "kind": "table",
                            "text": (caption + "\n" + rendered).strip() if caption else rendered,
                            "page": page, "caption": caption,
                        })
                        text_parts.append(rendered)
            elif kind == "equation":
                latex = (block.get("text") or block.get("latex") or "").strip()
                if latex:
                    doc.equations.append(latex)
                    doc.blocks.append({"kind": "equation", "text": latex, "page": page})
                    text_parts.append(f"$${latex}$$")
            elif kind == "image":
                doc.figures.append(MinerUFigure(
                    caption=((block.get("image_caption") or [""])[0]
                             if isinstance(block.get("image_caption"), list)
                             else str(block.get("image_caption") or "")),
                    page=page, figure_id=f"f{index}",
                ))

        doc.full_text = "\n".join(text_parts)
        # 宽表常被拆成「数据行一块 + 题注一块」，且题注不一定在前。
        # 不给无题注的那半补上，问「表 1 里索引多大」时命中的是不含
        # Index size 列的那半，数据在库里却检索不到（实测 BPR 论文如此）。
        propagate_table_captions(doc.blocks)
        if doc.title == pdf_path.stem and doc.sections:
            doc.title = doc.sections[0].heading or pdf_path.stem
        return doc


    def _parse_api_result(self, result: dict, pdf_path: Path) -> MinerUDocument:
        """解析 MinerU API 返回结果。"""
        doc = MinerUDocument(
            doc_id=f"mineru:{pdf_path.stem}",
            title=result.get("title", pdf_path.stem),
            mode="api",
            parse_meta={"source": "mineru_api", "path": str(pdf_path)},
        )

        # 解析 sections
        for sec in result.get("sections", []):
            doc.sections.append(MinerUSection(
                heading=sec.get("heading", ""),
                level=int(sec.get("level", 1)),
                page=int(sec.get("page", 0)),
                text=sec.get("text", ""),
            ))

        # 解析 figures
        for fig in result.get("figures", []):
            doc.figures.append(MinerUFigure(
                caption=fig.get("caption", ""),
                page=int(fig.get("page", 0)),
                figure_id=fig.get("id", ""),
            ))

        # 解析 tables
        for tbl in result.get("tables", []):
            doc.tables.append(MinerUTable(
                caption=tbl.get("caption", ""),
                page=int(tbl.get("page", 0)),
                table_id=tbl.get("id", ""),
                rows=tbl.get("rows", []),
            ))

        # equations & references
        doc.equations = result.get("equations", [])
        doc.references = result.get("references", [])

        # full_text：拼接所有 section 文本
        text_parts: list[str] = []
        if doc.title:
            text_parts.append(f"# {doc.title}\n")
        for sec in doc.sections:
            text_parts.append(f"\n## {sec.heading}\n{sec.text}")
            # 块流按同样的顺序还原：标题 → 该节正文。用的是 sections 里
            # 已经拼好的 text，所以和 full_text 完全一致，不会出现
            # 「检索看到的内容和展示的全文对不上」。
            if sec.heading:
                doc.blocks.append({"kind": "heading", "text": sec.heading,
                                   "page": sec.page, "level": sec.level})
            if (sec.text or "").strip():
                doc.blocks.append({"kind": "text", "text": sec.text.strip(),
                                   "page": sec.page})
        doc.full_text = "\n".join(text_parts)

        return doc

    # ----- Local 模式 -----

    def _parse_via_local(self, pdf_path: Path) -> MinerUDocument:
        """通过本地 MinerU CLI 解析。"""
        output_dir = pdf_path.parent / f".mineru_{pdf_path.stem}"
        output_dir.mkdir(exist_ok=True)

        # 调用 mineru CLI
        cli = "mineru" if shutil.which("mineru") else "magic-pdf"
        cmd = [
            cli,
            "-p", str(pdf_path),
            "-o", str(output_dir),
            "-m", "auto",
        ]
        logger.info("调用本地 MinerU CLI：%s", " ".join(cmd))
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=300
        )
        if result.returncode != 0:
            raise RuntimeError(f"MinerU CLI 失败：{result.stderr[:200]}")

        # 解析输出（假设输出 markdown）
        md_file = output_dir / f"{pdf_path.stem}.md"
        if not md_file.exists():
            # 尝试其他位置
            md_files = list(output_dir.glob("*.md"))
            if md_files:
                md_file = md_files[0]
            else:
                raise RuntimeError("MinerU CLI 输出无 markdown 文件")

        md_text = md_file.read_text(encoding="utf-8", errors="ignore")
        return self._parse_markdown_to_doc(md_text, pdf_path, mode="local")

    # ----- Fallback 模式 -----

    @staticmethod
    def _parse_fallback(pdf_path: Path) -> MinerUDocument:
        """Fallback：使用 pypdf 简单文本提取。

        不进行深度结构化，仅返回全文 + 按页切分 sections。
        """
        try:
            import pypdf
            reader = pypdf.PdfReader(str(pdf_path))
        except ImportError:
            logger.warning("pypdf 未安装，无法 fallback 解析")
            return MinerUDocument(
                doc_id=f"mineru:{pdf_path.stem}",
                title=pdf_path.stem,
                mode="fallback",
                parse_meta={"error": "pypdf 未安装"},
            )

        if len(reader.pages) > 400:
            raise ValueError("本地 PDF 文本提取最多支持 400 页")
        sections: list[MinerUSection] = []
        full_parts: list[str] = []
        extracted_chars = 0

        for i, page in enumerate(reader.pages):
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
            extracted_chars += len(text)
            if extracted_chars > 2_000_000:
                raise ValueError("PDF 提取文本超过本地 200 万字符上限")
            # 按页作为最小 section
            sec = MinerUSection(
                heading=f"Page {i + 1}",
                level=2,
                page=i + 1,
                text=text,
            )
            sections.append(sec)
            full_parts.append(text)

        # 这个模式**故意不产出 blocks**：pypdf 只有一行行裸文本，「Page 4」
        # 是页码不是论文标题，标成 heading 会污染章节命中打分；而按页当
        # text 块又会让切块跨页合并，把逐页的定位精度丢掉（下游按 page
        # 定位引用）。没有结构可用时就老老实实走等长窗口。

        # 尝试从首页抽取标题（首行非空文本）
        title = ""
        if sections and sections[0].text:
            first_line = sections[0].text.strip().split("\n")[0].strip()
            if 5 <= len(first_line) <= 200:
                title = first_line

        return MinerUDocument(
            doc_id=f"mineru:{pdf_path.stem}",
            title=title or pdf_path.stem,
            sections=sections,
            mode="fallback",
            full_text="\n".join(full_parts),
            parse_meta={"source": "pypdf_fallback", "path": str(pdf_path),
                        "pages_without_text": sum(not part.strip() for part in full_parts)},
        )

    # ----- 工具方法 -----

    def _parse_markdown_to_doc(
        self, md_text: str, pdf_path: Path, mode: str
    ) -> MinerUDocument:
        """从 MinerU CLI 输出的 markdown 解析为 MinerUDocument。"""
        import re

        sections: list[MinerUSection] = []
        figures: list[MinerUFigure] = []
        tables: list[MinerUTable] = []
        equations: list[str] = []
        references: list[str] = []
        blocks: list[dict] = []

        current_section: Optional[MinerUSection] = None
        lines = md_text.split("\n")
        # Markdown 表格是多行连续的 `| a | b |`，一次循环只能看到一行。
        # 这里按状态机把连续的表行攒成一张表，遇到非表行就收尾——
        # 否则每一行都会变成独立的 table block，切片时整张表散成十几段。
        table_rows: list[str] = []
        table_caption = ""

        def flush_table():
            nonlocal table_rows, table_caption
            if not table_rows:
                return
            body = "\n".join(
                " | ".join(c.strip() for c in row.strip().strip("|").split("|"))
                for row in table_rows
                if not re.fullmatch(r"\|?[\s:|-]+\|?", row.strip())
            )
            if body.strip():
                blocks.append({"kind": "table", "text": (table_caption + "\n" + body).strip()
                               if table_caption else body, "caption": table_caption})
            table_rows, table_caption = [], ""

        for line in lines:
            stripped = line.strip()

            # 标题识别：# / ## / ### ...
            m = re.match(r"^(#{1,6})\s+(.+)$", stripped)
            if m:
                flush_table()
                level = len(m.group(1))
                heading = m.group(2).strip()
                current_section = MinerUSection(heading=heading, level=level, text="")
                sections.append(current_section)
                blocks.append({"kind": "heading", "text": heading, "level": level})
                continue

            # 表识别：管道表行；`**Table N:` 之类是题注，单独记下来。
            if stripped.startswith("|") and stripped.count("|") >= 2:
                table_rows.append(stripped)
                continue
            if "**Table" in stripped or stripped.lower().startswith("table "):
                flush_table()
                table_caption = stripped[:200]
                tables.append(MinerUTable(caption=stripped[:200]))
                continue
            flush_table()

            # 图识别：![xxx](yyy) 或 **Figure N:** ...
            if re.match(r"^!\[" , stripped) or "**Figure" in stripped:
                figures.append(MinerUFigure(caption=stripped[:300]))
                continue

            # 公式识别：$$...$$
            if stripped.startswith("$$") and stripped.endswith("$$"):
                equations.append(stripped.strip("$"))
                blocks.append({"kind": "equation", "text": stripped.strip("$")})
                continue

            # 参考文献：^[1] 或 1. xxx
            if re.match(r"^\[\d+\]", stripped) or re.match(r"^\d+\.\s+[A-Z]", stripped):
                references.append(stripped[:300])

            # 累积到当前 section
            if current_section:
                current_section.text += line + "\n"
            if stripped:
                blocks.append({"kind": "text", "text": stripped})
        flush_table()

        # 抽取标题（首个 # 标题）
        title = ""
        for s in sections:
            if s.level == 1 and s.heading:
                title = s.heading
                break
        if not title:
            title = pdf_path.stem

        return MinerUDocument(
            doc_id=f"mineru:{pdf_path.stem}",
            title=title,
            sections=sections,
            figures=figures,
            tables=tables,
            equations=equations,
            references=references,
            full_text=md_text,
            mode=mode,
            parse_meta={"source": f"mineru_{mode}", "path": str(pdf_path)},
            blocks=blocks,
        )


# ===========================================================================
# 模块级便捷函数
# ===========================================================================


_default_client: Optional[MinerUClient] = None


def _get_default_client() -> MinerUClient:
    global _default_client
    if _default_client is None:
        _default_client = MinerUClient()
    return _default_client


def mineru_is_available() -> bool:
    """模块级：MinerU 是否可用（API 或本地安装）。"""
    return _get_default_client().is_available()


def parse_pdf_with_mineru(pdf_path: str | Path) -> MinerUDocument:
    """模块级：解析 PDF，返回结构化文档（不可用时降级 fallback）。"""
    return _get_default_client().parse_pdf(pdf_path)


def parse_pdf_locally(pdf_path: str | Path) -> MinerUDocument:
    """Text layer only. This entry point never instantiates a remote parser."""
    return MinerUClient._parse_fallback(Path(pdf_path))
