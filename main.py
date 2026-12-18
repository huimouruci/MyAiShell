"""MyAIShell 启动脚本（开发运行 / PyInstaller 打包入口）。"""
import sys

from myaishell.app import main

if __name__ == "__main__":
    sys.exit(main())
