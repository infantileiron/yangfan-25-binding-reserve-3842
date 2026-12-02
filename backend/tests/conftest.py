"""确保无论从哪个目录启动 pytest，都能导入 backend 下的 src 包。"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
