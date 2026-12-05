#!/usr/bin/env bash
# 把「启动Windows」安装到当前用户的 ~/.local（应用菜单可搜到）
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
DEST="$DATA_HOME/win-launcher"
APPS="$DATA_HOME/applications"
BIN="$HOME/.local/bin"

mkdir -p "$DEST" "$APPS" "$BIN"

cp -f "$SRC/win_launcher.py" "$SRC/ui.py" "$SRC/vm.py" "$SRC/win11.svg" "$SRC/README.md" \
      "$SRC/fix-kvmfr.sh" "$DEST/"
chmod +x "$DEST/win_launcher.py" "$DEST/fix-kvmfr.sh"

cat > "$APPS/win-launcher.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=启动Windows
Name[zh_CN]=启动Windows
GenericName=虚拟机启动器
Comment=设置核心数与内存并启动 Windows 虚拟机
Exec=python3 "$DEST/win_launcher.py"
Icon=$DEST/win11.svg
Terminal=false
Categories=System;
Keywords=windows;vm;libvirt;qemu;virtual machine;
StartupWMClass=com.local.winlauncher
EOF
chmod +x "$APPS/win-launcher.desktop"

# 软链接：win_launcher.py 会用 realpath 处理模块导入，软链接可正常工作
ln -sf "$DEST/win_launcher.py" "$BIN/win-launcher"

update-desktop-database "$APPS" >/dev/null 2>&1 || true

echo "已安装到：$DEST"
echo "应用菜单中搜索「启动Windows」，或命令行运行：win-launcher"
