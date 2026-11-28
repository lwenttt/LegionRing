"""LegionRing 入口脚本：只做一件事——把控制权交给 core 包。

开发期运行：  python app.py
打包后运行：  dist\\LegionRing.exe
"""

from core.LegionRingApp import runApplication

if __name__ == "__main__":
    raise SystemExit(runApplication())
