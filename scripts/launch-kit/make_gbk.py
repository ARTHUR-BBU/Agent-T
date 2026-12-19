"""从 src-utf8/*.bat 生成 GBK+CRLF 正式交付 bat（批处理纪律：GBK+CRLF；
chcp 65001 段内只许 ASCII）。用法：python -X utf8 scripts/launch-kit/make_gbk.py
"""
from pathlib import Path
import sys

BASE = Path(__file__).resolve().parent


def build(name: str) -> None:
    src = BASE / "src-utf8" / name
    content = src.read_text(encoding="utf-8")
    dst = BASE / name
    dst.write_bytes(content.replace("\r\n", "\n").replace("\n", "\r\n").encode("gbk"))
    raw = dst.read_bytes()
    text = raw.decode("gbk")  # 可解码性自检
    assert raw.count(b"\r\n") == text.count("\n"), f"{name}: CRLF 不完整"
    in_ascii_section = False
    for line in text.split("\r\n"):
        if line.startswith("chcp 65001"):
            in_ascii_section = True
            continue
        if line.startswith("chcp 936"):
            in_ascii_section = False
        if in_ascii_section and line and any(ord(c) > 127 for c in line):
            raise SystemExit(f"{name}: chcp 65001 段含非 ASCII：{line!r}")
    print(f"OK {name}: GBK 可解码 / CRLF 完整 / 65001 段纯 ASCII（{len(raw)} 字节）")


if __name__ == "__main__":
    # 默认只含仓库 src-utf8/ 里有源码的脚本（打开Agent-T.bat 源尚在
    # 仓库外 closure-home，未收编前不进默认列表——避免静默跳过）
    targets = sys.argv[1:] or ["初始化管理员.bat"]
    for name in targets:
        build(name)
