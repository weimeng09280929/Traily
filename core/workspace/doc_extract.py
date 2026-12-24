"""把非 PDF 的常见文献格式转成纯文本，供上传入库使用。

设计取舍：
- 只做「取正文」，不做排版还原。上传入库后进入 paper_chunks，正文按
  1600 字符切片交给检索，标题层级和样式对下游没有用处。
- 压缩包只解一层，且只挑文献类扩展名。不做递归解压——那是 zip 炸弹的
  经典入口，而且嵌套包里基本不会放正经论文。
- .doc 老格式不猜。二进制 OLE 结构没有可靠的纯 Python 解析器，硬解出来
  的多半是乱码，误入库比拒收更糟。直接给出可执行的替代建议。
"""

from io import BytesIO
from pathlib import Path
import re
import zipfile

# 压缩包里允许展开的文献类型。图片、可执行文件、嵌套包一律跳过。
ARCHIVE_MEMBERS = (".pdf", ".docx", ".doc", ".txt", ".md", ".rtf")
# 单个压缩包最多展开多少个文件，防止一个包塞几千篇把项目库撑爆。
MAX_ARCHIVE_MEMBERS = 50
# 解压后单文件上限，与上传单文件上限保持一致的口径。
MAX_MEMBER_BYTES = 8 * 1024 * 1024


class ExtractError(Exception):
    """正文提取失败，带一句能直接给用户看的说明。"""

    def __init__(self, message, code=422):
        super().__init__(message)
        self.code = code


def _clean(text):
    """压掉 PDF/DOCX 提取常见的多余空行与行尾空格。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    # 连续 3 行以上空行压成 1 行，避免切片里全是空白。
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return text.strip()


def docx_text(raw, filename=""):
    """从 .docx 取正文。段落之外也取表格文字，论文里表格常是核心数据。"""
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover - 依赖缺失时的兜底
        raise ExtractError("服务端缺少 Word 解析依赖，暂不能读取 .docx") from exc
    try:
        document = Document(BytesIO(raw))
    except Exception as exc:
        raise ExtractError(f"{filename or 'Word 文件'}无法打开，可能已损坏或加密。") from exc
    parts = [p.text for p in document.paragraphs if p.text and p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    text = _clean("\n".join(parts))
    if not text:
        raise ExtractError(f"{filename or 'Word 文件'}没有可读取的正文，可能整篇是图片。")
    return text


def rtf_text(raw, filename=""):
    """从 .rtf 取正文。只做最朴素的去控制字，够读论文正文即可。"""
    try:
        data = raw.decode("latin-1")
    except UnicodeDecodeError as exc:
        raise ExtractError(f"{filename or 'RTF 文件'}编码异常，无法读取。") from exc
    # 去掉 {\* ...} 这类目标组（字体表、样式表、图片），它们不是正文。
    data = re.sub(r"\{\\\*.*?\}", " ", data, flags=re.S)
    data = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), data)
    data = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) % 65536), data)
    # \par \line 是换行，其余控制字连同参数一起丢掉。
    data = re.sub(r"\\(par|line)\b ?", "\n", data)
    data = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", data)
    data = data.replace("{", "").replace("}", "")
    text = _clean(re.sub(r"[ \t]{2,}", " ", data))
    if len(text) < 20:
        raise ExtractError(f"{filename or 'RTF 文件'}没有可读取的正文。")
    return text


def text_file(raw, filename=""):
    """纯文本。先按 UTF-8 读，失败再退 GB18030——中文论文常见编码。"""
    for encoding in ("utf-8-sig", "gb18030", "utf-16"):
        try:
            text = _clean(raw.decode(encoding))
        except (UnicodeDecodeError, UnicodeError):
            continue
        if text.strip():
            return text
    raise ExtractError(f"{filename or '文本文件'}不是可识别的编码，请转成 UTF-8 后重试。")


def extract_text(raw, filename):
    """按扩展名把文件正文抽成纯文本。PDF 不走这里（有 MinerU/pypdf 专门链路）。"""
    suffix = Path(filename).suffix.lower()
    if suffix == ".docx":
        return docx_text(raw, filename)
    if suffix == ".rtf":
        return rtf_text(raw, filename)
    if suffix in (".txt", ".md", ".csv"):
        return text_file(raw, filename)
    if suffix == ".doc":
        raise ExtractError(
            f"{filename} 是旧版 Word 格式（.doc），无法可靠提取正文。"
            "请在 Word/WPS 里「另存为」.docx 或 PDF 后再上传。", 415)
    raise ExtractError(f"不支持的文件类型：{suffix or '无扩展名'}", 415)


def archive_members(raw, filename=""):
    """展开 .zip，返回 [(成员名, 字节内容)]。

    只解一层、只挑文献扩展名、跳过目录与危险条目。
    """
    try:
        bundle = zipfile.ZipFile(BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ExtractError(f"{filename or '压缩包'}不是有效的 zip 文件。") from exc
    picked, skipped = [], []
    with bundle:
        infos = [i for i in bundle.infolist() if not i.is_dir()]
        for info in infos:
            name = info.filename
            # 目录穿越与绝对路径：直接拒收整个包，不给它落盘的机会。
            if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/"):
                raise ExtractError(f"压缩包内含可疑路径（{name}），已拒收。")
            suffix = Path(name).suffix.lower()
            if suffix not in ARCHIVE_MEMBERS:
                skipped.append(name)
                continue
            if info.file_size > MAX_MEMBER_BYTES:
                skipped.append(f"{name}（超过单文件上限）")
                continue
            if len(picked) >= MAX_ARCHIVE_MEMBERS:
                raise ExtractError(
                    f"压缩包内文献超过 {MAX_ARCHIVE_MEMBERS} 个，请分批上传。")
            try:
                picked.append((Path(name).name, bundle.read(info)))
            except (RuntimeError, zipfile.BadZipFile):
                # 加密条目或损坏条目：跳过，不因一个坏文件废掉整包。
                skipped.append(f"{name}（无法读取）")
    if not picked:
        reason = "、".join(skipped[:3]) if skipped else "没有文件"
        raise ExtractError(f"压缩包里没有可导入的文献（{reason}）。支持 "
                           f"{'、'.join(ARCHIVE_MEMBERS)}。")
    return picked, skipped
