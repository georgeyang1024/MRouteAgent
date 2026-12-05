"""文件说明：`python -m mrouteagent_messenger` 的入口，等同命令 `mrouteagent-messenger`。
时间：2026-11-23
"""
from .main import main

# spawn 的子进程会重新导入主模块；不守卫的话子进程会再跑一遍 CLI（ADR 0071）。
if __name__ == "__main__":
    main()
