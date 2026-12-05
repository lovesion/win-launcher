"""libvirt 虚拟机操作层（不依赖 GTK，可单独测试）。

负责：调用 virsh（强制英文 locale）、读取域状态、改写域 XML、
      关机 → 写配置 → 启动的完整流程。
所有函数都是阻塞的，调用方负责放到后台线程。
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import lru_cache

DOMAIN = os.environ.get("WINLAUNCHER_DOMAIN", "win11")
CONN = os.environ.get("WINLAUNCHER_CONN", "qemu:///system")

# virsh 的输出必须锁成英文，否则中文 locale 下 domstate 返回「运行/关闭」。
_ENV = dict(os.environ, LC_ALL="C", LANG="C")

STATE_ZH = {
    "running": "运行中",
    "shut off": "已关机",
    "paused": "已暂停",
    "pmsuspended": "已休眠",
    "crashed": "已崩溃",
    "dying": "正在退出",
    "in shutdown": "正在关机",
    "shutdown": "正在关机",
    "blocked": "阻塞",
    "idle": "空闲",
    "unknown": "未知",
}

# 这些状态无法通过 ACPI 正常关机，直接 destroy。
_HARD_OFF_STATES = ("paused", "pmsuspended", "crashed", "dying", "in shutdown")


class VMError(RuntimeError):
    """带人类可读信息的虚拟机操作错误。"""


@dataclass
class DomainInfo:
    state: str          # virsh 原始英文状态，如 "running"
    vcpu: int           # 已配置的 vCPU 数
    memory_gib: float   # 已配置的内存（GiB）


def state_zh(state: str) -> str:
    return STATE_ZH.get((state or "").strip().lower(), state or "未知")


# --------------------------------------------------------------------------- #
# CPU 拓扑（Intel 大小核）
# --------------------------------------------------------------------------- #
def _expand_cpulist(spec: str) -> set[int]:
    """'0-7,16,17' -> {0..7, 16, 17}"""
    cpus: set[int] = set()
    for part in (spec or "").strip().split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            cpus.update(range(int(a), int(b) + 1))
        else:
            cpus.add(int(part))
    return cpus


def _format_cpulist(cpus) -> str:
    """{0,1,16,17} -> '0-1,16-17'"""
    out = []
    ordered = sorted(cpus)
    i = 0
    while i < len(ordered):
        j = i
        while j + 1 < len(ordered) and ordered[j + 1] == ordered[j] + 1:
            j += 1
        out.append(str(ordered[i]) if i == j else f"{ordered[i]}-{ordered[j]}")
        i = j + 1
    return ",".join(out)


def _sysfs_cpus(path: str) -> set[int]:
    try:
        with open(path, encoding="ascii") as fh:
            return _expand_cpulist(fh.read())
    except (OSError, ValueError):
        return set()


@lru_cache(maxsize=1)
def cpu_topology() -> tuple[tuple[tuple[int, ...], ...], tuple[int, ...]]:
    """返回 (大核物理核分组, 小核列表)。

    大核分组按物理核给出：例如 ((0, 1), (2, 3), ...)。
    数据来自 Intel 混合架构的 PMU 设备：
      /sys/devices/cpu_core/cpus   -> 大核逻辑 CPU
      /sys/devices/cpu_atom/cpus   -> 小核逻辑 CPU
    非混合架构（没有 cpu_core）时，把所有 CPU 视作大核。
    可用 WINLAUNCHER_BIG_CPUS=0-15 强制指定大核。
    """
    override = os.environ.get("WINLAUNCHER_BIG_CPUS")
    if override:
        big = _expand_cpulist(override)
    else:
        big = _sysfs_cpus("/sys/devices/cpu_core/cpus")
    if not big:
        big = set(range(os.cpu_count() or 1))

    ecpus = _sysfs_cpus("/sys/devices/cpu_atom/cpus") - big

    groups: dict[tuple[int, ...], None] = {}
    for cpu in sorted(big):
        siblings = _sysfs_cpus(
            f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list")
        group = tuple(sorted(c for c in siblings if c in big)) or (cpu,)
        groups.setdefault(group, None)
    ordered = tuple(sorted(groups.keys(), key=lambda g: g[0]))
    return ordered, tuple(sorted(ecpus))


def is_hybrid_cpu() -> bool:
    _groups, ecpus = cpu_topology()
    return bool(ecpus)


def big_core_groups() -> tuple[tuple[int, ...], ...]:
    return cpu_topology()[0]


def big_physical_core_count() -> int:
    return len(big_core_groups())


def max_big_vcpus() -> int:
    """可分配给 VM 的大核逻辑线程总数（本机为 16）。"""
    return sum(len(g) for g in big_core_groups())


@dataclass
class PinPlan:
    vcpu_cpusets: list[str]
    emulator_cpuset: str | None
    iothread_cpuset: str | None
    used_cores: int = 0          # vCPU 实际占用的物理大核数
    big_cores: int = 0           # 宿主大核总数
    big_cpus: frozenset = field(default_factory=frozenset)
    max_vcpus: int = 0


def build_pin_plan(cores: int) -> PinPlan:
    """生成 CPU 绑定方案：大核全部归 VM，宿主只能待在小核。

    线程逐个填满物理大核：每颗大核的 2 个超线程各给一个 vCPU，
    所以 12 vCPU = 6 颗大核 / 12 线程，8 vCPU = 4 颗大核 / 8 线程。
    奇数 vCPU 时最后一颗核的两个线程都给同一个 vCPU，保证整核不被宿主共用。

    vCPU 没用到的整颗大核，绑给模拟器 / I/O 线程（qemu 线程，不跟 vCPU 抢核）；
    大核全被 vCPU 占满时，模拟器 / I/O 绑到小核 16-17。
    这样配合 libvirt hook 把宿主移出所有 pin 核后，宿主始终只能拿到小核，
    VM 用到的每颗物理大核都是整核独占，不会和宿主产生 SMT 层面的抢占。
    """
    cores = int(cores)
    groups, ecpus = cpu_topology()
    if not groups:
        raise VMError("无法识别 CPU 拓扑，不能生成大核绑定。")

    max_v = sum(len(g) for g in groups)
    if not 1 <= cores <= max_v:
        raise VMError(f"核心数 {cores} 超出大核线程数范围（1 – {max_v}）。")

    thread_order = [cpu for g in groups for cpu in g]
    cpusets = [{thread_order[v]} for v in range(cores)]
    used = set(thread_order[:cores])

    # 奇数 vCPU：最后一颗核只用了半数线程，把兄弟线程也划给同一个 vCPU，
    # 否则宿主可能跑到这颗核的另一个线程上。
    for core in groups:
        core_set = set(core)
        if core_set & used and not core_set <= used:
            missing = core_set - used
            for cpuset in cpusets:
                if cpuset & core_set:
                    cpuset |= missing
                    break
            used |= missing

    spare = [g for g in groups if not (set(g) & used)]
    if spare:
        # 还有整颗空闲大核：留给模拟器 / I/O，宿主依旧拿不到任何大核。
        emulator = _format_cpulist([c for g in spare for c in g])
    elif ecpus:
        # vCPU 已经吃满所有大核：模拟器 / I/O 去小核，避免和 vCPU 抢核。
        emulator = _format_cpulist(sorted(ecpus)[:2])
    else:
        emulator = None

    return PinPlan(
        vcpu_cpusets=[_format_cpulist(cs) for cs in cpusets],
        emulator_cpuset=emulator,
        iothread_cpuset=emulator,
        used_cores=sum(1 for g in groups if set(g) & used),
        big_cores=len(groups),
        big_cpus=frozenset().union(*groups),
        max_vcpus=max_v,
    )


# --------------------------------------------------------------------------- #
# virsh 封装
# --------------------------------------------------------------------------- #
def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    # virsh 常以 "error: " 开头，去掉前缀更干净
    line = lines[-1]
    return line[7:] if line.startswith("error: ") else line


def _virsh(*args: str, timeout: int = 120, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["virsh", "-c", CONN, *args]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, env=_ENV
        )
    except FileNotFoundError as exc:
        raise VMError("找不到 virsh，请先安装 libvirt 客户端（Arch: pacman -S libvirt）。") from exc
    except subprocess.TimeoutExpired as exc:
        raise VMError(f"virsh {' '.join(args)} 执行超时（{timeout} 秒）。") from exc
    if check and proc.returncode != 0:
        raise VMError(_last_line(proc.stderr) or _last_line(proc.stdout)
                      or f"virsh {' '.join(args)} 失败（退出码 {proc.returncode}）")
    return proc


def domstate() -> str:
    """返回英文状态（running / 'shut off' / ...）。"""
    return (_virsh("domstate", DOMAIN, timeout=20).stdout or "").strip() or "unknown"


# --------------------------------------------------------------------------- #
# 状态读取
# --------------------------------------------------------------------------- #
def _memory_kib(node: ET.Element | None) -> int:
    if node is None or not (node.text or "").strip():
        return 0
    value = int(node.text.strip())
    unit = (node.get("unit") or "KiB").lower()
    factor = {
        "b": 1 / 1024,
        "bytes": 1 / 1024,
        "kib": 1,
        "kb": 1,
        "mib": 1024,
        "mb": 1024,
        "gib": 1024 ** 2,
        "gb": 1024 ** 2,
        "tib": 1024 ** 3,
    }.get(unit, 1)
    return int(value * factor)


def read_info() -> DomainInfo:
    """读取当前域状态与已配置的 vCPU / 内存。"""
    state = domstate()
    xml = _virsh("dumpxml", DOMAIN, timeout=20).stdout
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise VMError(f"无法解析虚拟机配置：{exc}") from exc

    vcpu_text = root.findtext("vcpu") or "0"
    try:
        vcpu = int(vcpu_text.strip())
    except ValueError:
        vcpu = 0
    mem_kib = _memory_kib(root.find("currentMemory")) or _memory_kib(root.find("memory"))
    return DomainInfo(state=state, vcpu=vcpu, memory_gib=mem_kib / 1024 / 1024)


def host_isolation_hook_ok() -> bool:
    """本机是否有覆盖当前域的 libvirt hook（宿主 CPU 隔离通常靠它实现）。"""
    try:
        with open("/etc/libvirt/hooks/qemu", "rb") as fh:
            hook = fh.read()
    except OSError:
        return False
    return DOMAIN.encode() in hook


def host_memory_gib() -> tuple[float, float]:
    """返回 (MemTotal, MemAvailable)，单位 GiB。"""
    total = avail = 0
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail = int(line.split()[1])
    except OSError:
        pass
    return total / 1024 / 1024, avail / 1024 / 1024


# --------------------------------------------------------------------------- #
# XML 改写（只动 memory / currentMemory / vcpu / topology / cputune）
# --------------------------------------------------------------------------- #
def _iothread_count(xml: str) -> int:
    m = re.search(r"<iothreads>(\d+)</iothreads>", xml)
    return int(m.group(1)) if m else 0


def _rewrite_cputune(xml: str, plan: PinPlan) -> str:
    """重写 <cputune> 里的 vcpupin / emulatorpin / iothreadpin，其余保持原样。"""
    # 1) 清掉旧的绑定行（保留 shares/quota/vcpusched 等其它 pining 配置）
    xml = re.sub(r"[ \t]*<vcpupin\b[^>]*/>[ \t]*\n?", "", xml)
    if plan.emulator_cpuset:
        # 没有小核可用的非混合平台，保留原有 emulatorpin / iothreadpin
        xml = re.sub(r"[ \t]*<emulatorpin\b[^>]*/>[ \t]*\n?", "", xml)
        xml = re.sub(r"[ \t]*<iothreadpin\b[^>]*/>[ \t]*\n?", "", xml)

    # 2) 生成新的绑定块（顺序符合 libvirt schema：vcpupin* -> emulatorpin? -> iothreadpin*）
    lines = [f"    <vcpupin vcpu='{v}' cpuset='{cs}'/>"
             for v, cs in enumerate(plan.vcpu_cpusets)]
    if plan.emulator_cpuset:
        lines.append(f"    <emulatorpin cpuset='{plan.emulator_cpuset}'/>")
        for i in range(_iothread_count(xml)):
            lines.append(f"    <iothreadpin iothread='{i}' cpuset='{plan.iothread_cpuset}'/>")
    block = "\n".join(lines)

    # 3) 插入到 <cputune> 开头；没有 cputune 就补一个
    if re.search(r"<cputune\s*/>", xml):
        xml = re.sub(r"<cputune\s*/>", f"<cputune>\n{block}\n  </cputune>", xml, count=1)
    elif re.search(r"<cputune>", xml):
        xml = re.sub(r"(<cputune>[ \t]*\n?)", lambda m: m.group(1) + block + "\n", xml, count=1)
    else:
        # 按 libvirt 的输出顺序，cputune 紧跟在 vcpu / iothreads 之后
        anchor = re.search(r"</iothreads>[ \t]*\n", xml) or re.search(r"</vcpu>[ \t]*\n", xml)
        if not anchor:
            raise VMError("域 XML 缺少 <vcpu>，无法写入 CPU 绑定。")
        xml = (xml[:anchor.end()] + f"  <cputune>\n{block}\n  </cputune>\n"
               + xml[anchor.end():])
    return xml


def _verify_pins(xml: str, cores: int, plan: PinPlan) -> None:
    """确认写进去的绑定与方案一致，避免 define 出一个跑错核的 VM。"""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise VMError(f"改写后的配置不是合法 XML，已中止：{exc}") from exc

    pins: dict[int, str] = {}
    for node in root.findall("./cputune/vcpupin"):
        try:
            pins[int(node.get("vcpu"))] = node.get("cpuset")
        except (TypeError, ValueError):
            raise VMError("改写后的 vcpupin 不完整，已中止。")

    expected = {v: cs for v, cs in enumerate(plan.vcpu_cpusets)}
    if pins != expected:
        raise VMError("vCPU 绑定写入结果与预期不一致，已中止（未修改 VM）。")

    if plan.emulator_cpuset:
        emu = root.find("./cputune/emulatorpin")
        if emu is None or emu.get("cpuset") != plan.emulator_cpuset:
            raise VMError("模拟器绑定写入失败，已中止（未修改 VM）。")


def patch_xml(xml: str, cores: int, mem_gib: int,
              plan: PinPlan | None = None) -> str:
    """按核心数与内存改写 libvirt 域 XML，保持其余配置原样。

    - memory / currentMemory：M GiB → KiB
    - vcpu：N
    - topology：1 socket / 1 die / N cores / 1 thread（总数必须等于 vcpu）
    - cputune：vCPU 按线程逐个填满大核（2 vCPU / 核，奇数时整核仍归 VM）；
      模拟器/I/O 绑定 vCPU 没用到的整颗大核，大核占满时改用小核；
      多余的旧 vcpupin 一并清掉。
    """
    cores = int(cores)
    kib = int(mem_gib) * 1024 * 1024
    plan = plan or build_pin_plan(cores)

    # 单位一般就是 KiB；允许其它单位（兼容自定义域），统一写成 KiB。
    xml = re.sub(r"<memory unit='[^']*'>\d+</memory>",
                 f"<memory unit='KiB'>{kib}</memory>", xml, count=1)
    xml = re.sub(r"<currentMemory unit='[^']*'>\d+</currentMemory>",
                 f"<currentMemory unit='KiB'>{kib}</currentMemory>", xml, count=1)
    xml = re.sub(r"(<vcpu[^>]*>)\d+(</vcpu>)", rf"\g<1>{cores}\g<2>", xml, count=1)
    xml = re.sub(r"<topology[^>]*/>",
                 f"<topology sockets='1' dies='1' clusters='1' cores='{cores}' threads='1'/>",
                 xml, count=1)

    xml = _rewrite_cputune(xml, plan)
    _verify_pins(xml, cores, plan)
    return xml


# --------------------------------------------------------------------------- #
# 完整启动流程
# --------------------------------------------------------------------------- #
def _wait_shut_off(seconds: int, log) -> bool:
    start = time.monotonic()
    next_note = 15.0
    while time.monotonic() - start < seconds:
        try:
            if domstate() == "shut off":
                return True
        except VMError as exc:
            log(f"查询状态失败：{exc}", "warn")
        elapsed = time.monotonic() - start
        if elapsed >= next_note:
            log(f"仍在等待关机…（已等待 {int(elapsed)} 秒）")
            next_note += 15.0
        time.sleep(2)
    return False


_KVMFR_RE = re.compile(r"mem-path=(/dev/kvmfr\d*)")


def kvmfr_problem(xml: str) -> str | None:
    """域配置用了 Looking Glass 共享显存、但当前不可用时返回可读错误。

    内核升级后 kvmfr 模块需要重编，/dev/kvmfr0 会消失；此时若照常先关机再启动，
    只会白关一次虚拟机，所以在关机前先检查。
    """
    match = _KVMFR_RE.search(xml)
    if not match:
        return None
    path = match.group(1)
    if not os.path.exists(path):
        return (f"共享显存设备 {path} 不存在：内核升级后 kvmfr 模块未重新编译/加载。"
                f"请先运行 fix-kvmfr.sh（虚拟机未关机）。")
    if not os.access(path, os.R_OK | os.W_OK):
        return (f"共享显存设备 {path} 当前不可读写，qemu 无法打开它"
                f"（虚拟机未关机）。请检查设备权限后重试。")
    return None


def launch(cores: int, mem_gib: int, log, phase) -> None:
    """关机（如需要）→ 写入 vCPU/内存配置 → 启动。

    log(message, level) 和 phase(message) 由调用方提供（UI 会转到主线程）。
    失败时抛出 VMError；异常信息已可直接展示。
    """
    cores = int(cores)
    mem_gib = int(mem_gib)
    log(f"目标配置：{cores} vCPU / {mem_gib} GiB")

    # 先校验 CPU 绑定方案，避免关完机才发现核心数不合法。
    plan = build_pin_plan(cores)
    hybrid = is_hybrid_cpu()
    if hybrid:
        log(f"CPU 绑定：vCPU 0-{cores - 1} → {plan.used_cores} 颗大核 / {cores} 线程"
            f"（整核独占，共 {plan.big_cores} 颗大核可用）")
        emu_cpus = _expand_cpulist(plan.emulator_cpuset) if plan.emulator_cpuset else set()
        if emu_cpus & set(plan.big_cpus):
            log(f"模拟器/I/O → 空闲大核 {plan.emulator_cpuset}（大核全部归 VM）")
        else:
            log(f"模拟器/I/O → 小核 {plan.emulator_cpuset}（大核已被 vCPU 占满）")
        if host_isolation_hook_ok():
            log("宿主进程将在启动后被 libvirt hook 移出大核。")
        else:
            log("未检测到覆盖本域的 CPU 隔离 hook，宿主仍可能使用大核。", "warn")
    else:
        log(f"CPU 绑定：vCPU 0-{cores - 1} → 物理核（本机不是大小核架构）")

    state = domstate()
    log(f"当前状态：{state_zh(state)}")

    # 配置依赖的共享显存设备若不可用，先中止，避免白关一次虚拟机。
    problem = kvmfr_problem(_virsh("dumpxml", DOMAIN, timeout=30).stdout)
    if problem:
        raise VMError(problem)

    if state != "shut off":
        if state in _HARD_OFF_STATES:
            log("虚拟机处于暂停/异常状态，无法响应关机请求，将强制关闭…", "warn")
            phase("正在强制关机…")
            _virsh("destroy", DOMAIN, timeout=60, check=False)
        else:
            phase("正在关机…")
            log("已发送关机请求（ACPI），等待虚拟机关闭…")
            proc = _virsh("shutdown", DOMAIN, timeout=60, check=False)
            if proc.returncode != 0:
                log(f"关机请求返回：{_last_line(proc.stderr) or _last_line(proc.stdout)}", "warn")

        if not _wait_shut_off(90, log):
            log("等待 90 秒仍未关机，执行强制关闭…", "warn")
            phase("正在强制关机…")
            _virsh("destroy", DOMAIN, timeout=60, check=False)
            if not _wait_shut_off(30, log):
                raise VMError("虚拟机无法关闭，已中止操作。")
        log("虚拟机已关机。", "ok")

    # ---- 写入新配置 -------------------------------------------------------
    phase("正在写入配置…")
    log("读取当前域配置…")
    xml = _virsh("dumpxml", DOMAIN, timeout=30).stdout
    new_xml = patch_xml(xml, cores, mem_gib, plan)

    path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", suffix=".xml", prefix="winlauncher-", delete=False
        ) as fh:
            fh.write(new_xml)
            path = fh.name
        _virsh("define", path, timeout=120)
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass
    log(f"已写入配置：{cores} vCPU / {mem_gib} GiB", "ok")

    # ---- 启动 -------------------------------------------------------------
    phase("正在启动…")
    log("正在启动虚拟机…")
    _virsh("start", DOMAIN, timeout=120)
    log("虚拟机已启动 ✅", "ok")


# --------------------------------------------------------------------------- #
# 错误信息人性化
# --------------------------------------------------------------------------- #
def friendly_error(exc: Exception) -> str:
    text = str(exc).strip()
    low = text.lower()

    if isinstance(exc, VMError) and not text:
        return "操作失败，原因未知。"
    if "failed to get domain" in low or "domain not found" in low or "no such domain" in low:
        return f"找不到虚拟机「{DOMAIN}」。请确认域名称，或设置环境变量 WINLAUNCHER_DOMAIN。"
    if "kvmfr" in low:
        return ("启动失败：Linux 内核的 kvmfr 模块不可用（内核升级后未重新编译/加载），"
                "或 /dev/kvmfr0 无法被 qemu 打开。请重新编译并加载 Looking Glass 的 "
                "kvmfr 模块后重试。")
    if "out of memory" in low or "cannot set up guest memory" in low:
        return "内存分配失败：宿主可用内存不足。请降低分配值后重试。"
    if ("polkit" in low or "not authorized" in low or "authentication" in low
            or "access denied" in low or "failed to connect socket" in low):
        return ("权限不足：操作 qemu:///system 需要授权（polkit 弹窗中认证，"
                "或把当前用户加入 libvirt 组后重新登录）。")
    if ("failed to connect" in low or "connection refused" in low
            or "no connection driver" in low or "cannot connect" in low):
        return "无法连接到 libvirt（qemu:///system）。请确认 libvirtd 正在运行。"
    if "timeout" in low and "超时" not in text:
        return f"操作超时：{text}"
    return text or "操作失败，原因未知。"
