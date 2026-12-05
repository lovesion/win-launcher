# 启动Windows (win-launcher)

给 libvirt/KVM 上 Windows 虚拟机做的 GTK4 启动器：填核心数与内存，点一下就改写域配置并启动。

- 界面优先 **libadwaita**（Fluent / Windows 11 风格，自动适配亮暗主题），没有时回退纯 GTK4；
- **vCPU 逐线程填满物理大核**：每颗大核的两个超线程各给一个 vCPU，奇数 vCPU 时整核归 VM；模拟器 / I/O 线程绑定 vCPU 没用到的整颗大核，大核占满才退到小核。配合 libvirt hook 可让宿主始终待在小核；
- 运行中的虚拟机会先优雅关机（90 秒超时强制），再写配置、启动；
- 全程后台线程，界面不冻结，错误转成人类可读的提示；
- 预设芯片：重载多开 / 轻载多开 / 均衡。

## 安装

### Arch（自建源）

```bash
curl -O https://aur.mismiaow.icu/mismiaow.gpg
sudo pacman-key --add mismiaow.gpg
sudo pacman-key --lsign-key <指纹>
```

在 `/etc/pacman.conf` 加：

```ini
[mismiaow]
SigLevel = Required DatabaseOptional
Server = https://aur.mismiaow.icu/x86_64
```

然后：

```bash
sudo pacman -S win-launcher
```

### 源码（AUR 风格）

```bash
git clone https://aur.mismiaow.icu/win-launcher.git
cd win-launcher
makepkg -si
```

### 装到用户目录

```bash
git clone https://github.com/lovesion/win-launcher
cd win-launcher
./install.sh
```

安装到 `~/.local/share/win-launcher/`，并在应用菜单写入「启动Windows」。
之后在应用菜单搜索即可，或命令行运行 `win-launcher`。

## 依赖

- `python` + `python-gobject`
- `gtk4`
- `libvirt`（提供 `virsh`）
- `libadwaita`（推荐，提供现代界面；没有也能跑）

Arch：

```bash
sudo pacman -S python-gobject gtk4 libvirt libadwaita
```

## 运行

```bash
win-launcher
# 或源码目录
python3 win_launcher.py
```

调试回退界面（不使用 libadwaita）：

```bash
WINLAUNCHER_NO_ADW=1 python3 win_launcher.py
```

## 配置

通过环境变量覆盖默认值：

```bash
WINLAUNCHER_DOMAIN=win11 WINLAUNCHER_CONN=qemu:///system win-launcher
```

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WINLAUNCHER_DOMAIN` | `win11` | 要操作的 libvirt 域 |
| `WINLAUNCHER_CONN` | `qemu:///system` | libvirt 连接 |
| `WINLAUNCHER_BIG_CPUS` | 自动 | 强制指定大核逻辑 CPU，如 `0-15` |
| `WINLAUNCHER_NO_ADW` | 未设 | `1` 时强制用纯 GTK4 界面 |

`virsh` 调用统一带 `LC_ALL=C LANG=C`，确保状态判断使用英文
（`running` / `shut off`），不受系统中文 locale 影响。

## 启动时的行为

1. 读取 `virsh domstate`：
   - `shut off` → 直接应用配置并启动；
   - 运行中 / 暂停 / 异常 → 弹确认；暂停或异常状态直接强制关闭，
     运行中的先 `virsh shutdown`，等待 90 秒仍未关机则 `virsh destroy`。
2. `virsh dumpxml` 读取域配置，仅改写：
   - `<memory>` / `<currentMemory>` → 所选内存（KiB）；
   - `<vcpu>` → 所选核心数；
   - `<topology>` → `1 socket / 1 die / 1 cluster / N cores / 1 thread`；
   - `<cputune>`：vCPU 0..N-1 按线程逐个填满大核（每颗核的两个超线程各给一个
     vCPU，如 12 vCPU 占 6 颗大核；奇数 vCPU 时最后一颗核整核归 VM）；
     `emulatorpin` / `iothreadpin` 绑定 vCPU 没用到的空闲大核，大核已占满时
     改绑小核；旧的多余 pin 全部清掉。
3. 校验 XML 合法且 pin 与方案一致后写入临时文件，`virsh define` 持久化并删除临时文件；
4. `virsh start` 启动，刷新状态并提示结果。

> 改内存 / 核心数必须在关机状态生效，因此运行中的虚拟机会被重启。

## CPU 拓扑与宿主隔离

- 大核 / 小核从 `/sys/devices/cpu_core/cpus`、`cpu_atom/cpus` 自动识别；
  非混合架构（没有 `cpu_core`）时把全部 CPU 视作大核；可用
  `WINLAUNCHER_BIG_CPUS=0-15` 覆盖。
- 宿主隔离需要你自己配一个 libvirt hook：VM 启动时读域 XML 里的
  `vcpupin` / `emulatorpin`，把 `user.slice` / `system.slice` 的 cpuset 设为
  这些 pin 的补集。按本工具的绑定策略，VM 用到的每颗大核都是整核独占，
  宿主只能拿到小核。
- 本工具只负责生成 pin，并检查 `/etc/libvirt/hooks/qemu` 里是否已有覆盖
  当前域的 hook；没有时会在日志里明确警告「宿主仍可能使用大核」。

## Looking Glass / kvmfr

如果域配置用了 Looking Glass 的共享显存（`/dev/kvmfr0`），内核升级后旧模块
可能失效、设备节点消失。启动器会在关机前先检查，避免白关一次虚拟机。

可用 `fix-kvmfr.sh` 为当前内核重新编译并加载 `kvmfr`：

```bash
sudo LG_SOURCE_TARBALL=/path/to/looking-glass.tar.gz bash fix-kvmfr.sh
```

脚本会安装模块到 `extramodules`、更新 udev 规则并把 `/dev/kvmfr0` 设为
`qemu:kvm 0660`（LG 客户端用户经 `kvm` 组可读写）。

## 故障排查

- **找不到域**：确认 `WINLAUNCHER_DOMAIN`，或 `virsh list --all` 看域名称。
- **权限不足 / polkit**：操作 `qemu:///system` 需要授权，在 polkit 弹窗认证，
  或把当前用户加入 `libvirt` 组后重新登录。
- **无法连接 libvirt**：确认 `libvirtd` 正在运行。
- **启动报 kvmfr 打不开**：见上一节，重编并加载 `kvmfr`。
- **内存分配失败**：降低分配值；界面里的「宿主可用内存」读自 `/proc/meminfo`。

## 文件

| 文件 | 说明 |
| --- | --- |
| `win_launcher.py` | 入口 |
| `ui.py` | 界面（libadwaita / 纯 GTK4 回退） |
| `vm.py` | virsh 封装、状态读取、XML 改写、启动流程 |
| `win11.svg` | Windows 11 风格四格徽标 |
| `install.sh` | 安装到 `~/.local` |
| `fix-kvmfr.sh` | 内核升级后重编 / 加载 Looking Glass `kvmfr` 模块 |
| `win-launcher.desktop` | 桌面入口 |

自检（构建界面后自动退出，适合 CI / 冒烟测试）：

```bash
WINLAUNCHER_SELFTEST=1 python3 win_launcher.py
```

## 许可

MIT。详见 [LICENSE](LICENSE)。
