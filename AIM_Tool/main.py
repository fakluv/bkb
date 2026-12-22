# -*- coding: utf-8 -*-
"""AIM 报文模拟工具入口。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gui import main  # noqa: E402

if __name__ == "__main__":
    main()
