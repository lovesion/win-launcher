#!/usr/bin/env python3
"""启动Windows —— 给 libvirt/KVM Windows 虚拟机用的 GTK4 启动器。

填入核心数与内存 → 点「启动」。若虚拟机正在运行，会先优雅关机
（超时强制），把配置写回域 XML，然后再启动。

默认域 win11（qemu:///system），可用环境变量覆盖：
  WINLAUNCHER_DOMAIN / WINLAUNCHER_CONN
界面优先使用 libadwaita；没有时回退到纯 GTK4（WINLAUNCHER_NO_ADW=1 可强制测试）。
"""
import os
import sys

# 允许通过 ~/.local/bin 的软链接启动时仍能 import 同目录的模块。
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from ui import run  # noqa: E402

if __name__ == "__main__":
    sys.exit(run(sys.argv))
