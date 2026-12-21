"""把插件打成可发布的仓库内容：排除运行配置、缓存，输出到指定目录。用法：python build_release.py <输出目录>"""
import shutil, sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
SKIP = {"config.toml", "config_back", "__pycache__", "dist", ".git"}
out = Path(sys.argv[1])
if out.exists():
    shutil.rmtree(out)
shutil.copytree(SRC, out, ignore=lambda d, names: [n for n in names if n in SKIP or n.endswith(".pyc")])
print("OK", sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()))
