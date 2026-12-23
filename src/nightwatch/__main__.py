# -*- coding: utf-8 -*-
"""允许 `python -m nightwatch` / `pythonw -m nightwatch` 直接启动托盘程序。"""
import sys

from .main import main

if __name__ == "__main__":
    sys.exit(main())