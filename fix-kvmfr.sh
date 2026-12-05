#!/usr/bin/env bash
# 为当前运行的内核重新编译并加载 Looking Glass 的 kvmfr 模块。
# 内核升级后 /dev/kvmfr0 消失、虚拟机启动报 Permission denied 时运行：
#   sudo bash fix-kvmfr.sh
# 可用 LG_SOURCE_TARBALL=/path/to/looking-glass.tar.gz 指定源码包。
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "请用 sudo 运行：sudo bash $0" >&2
  exit 1
fi

TARBALL="${LG_SOURCE_TARBALL:-}"
[[ -n "$TARBALL" ]] || {
  echo "请用 LG_SOURCE_TARBALL=/path/to/looking-glass.tar.gz 指定 Looking Glass 源码包" >&2
  exit 1
}
[[ -f "$TARBALL" ]] || { echo "找不到源码包：$TARBALL" >&2; exit 1; }

KREL="$(uname -r)"
KBUILD="/lib/modules/$KREL/build"
[[ -d "$KBUILD" ]] || { echo "缺少内核构建目录：$KBUILD（请安装与当前内核匹配的 headers 包）" >&2; exit 1; }

BUILD="/var/tmp/lg-kvmfr-build"
rm -rf "$BUILD"
mkdir -p "$BUILD"
tar xzf "$TARBALL" -C "$BUILD"
SRC="$(find "$BUILD" -maxdepth 3 -type d -name module | head -1)"
[[ -n "$SRC" ]] || { echo "源码包里找不到 module/ 目录" >&2; exit 1; }

echo "==> 编译 kvmfr（内核 $KREL）"
make -C "$KBUILD" M="$SRC" LLVM=1 modules

echo "==> 安装到 /lib/modules/$KREL/extramodules"
install -Dm644 "$SRC/kvmfr.ko" "/lib/modules/$KREL/extramodules/kvmfr.ko"
depmod -a "$KREL"

# 让设备节点归 qemu 所有、kvm 组可读写（LG 客户端用户已在 kvm 组）
RULE=/etc/udev/rules.d/99-kvmfr.rules
if [[ -f "$RULE" ]] && ! grep -q 'OWNER="qemu"' "$RULE"; then
  cp -n "$RULE" "$RULE.bak-$(date +%Y%m%d%H%M%S)"
  sed -i -E 's/OWNER="[^"]*"/OWNER="qemu"/' "$RULE"
  echo "==> 已更新 udev 规则：$RULE"
fi
udevadm control --reload-rules
udevadm trigger --subsystem-match=kvmfr --action=add || true

if lsmod | grep -q '^kvmfr'; then
  rmmod kvmfr || true
fi
echo "==> 加载 kvmfr"
modprobe kvmfr
sleep 0.5

if [[ -e /dev/kvmfr0 ]]; then
  chown qemu:kvm /dev/kvmfr0
  chmod 0660 /dev/kvmfr0
  ls -l /dev/kvmfr0
  echo "完成：kvmfr 已就绪，可以启动虚拟机了。"
else
  echo "警告：模块已加载但 /dev/kvmfr0 不存在，请检查 dmesg | grep kvmfr" >&2
  exit 1
fi
