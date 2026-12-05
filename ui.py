"""界面层：libadwaita 优先，无 Adw 时回退到纯 GTK4。

视觉方向：Windows 11 Fluent（圆角、留白、克制的蓝色强调、清晰的层级），
同时全程使用 Adwaita 语义色，保证亮/暗主题都正常。
"""
from __future__ import annotations

import os
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

import vm  # noqa: E402

try:  # libadwaita 可用则优先使用；否则回退纯 GTK4
    gi.require_version("Adw", "1")
    from gi.repository import Adw  # noqa: E402

    HAVE_ADW = True
except (ValueError, ImportError):
    Adw = None
    HAVE_ADW = False

# 环境变量可强制测试回退界面：WINLAUNCHER_NO_ADW=1
FORCE_GTK = os.environ.get("WINLAUNCHER_NO_ADW") == "1"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOGO = os.path.join(BASE_DIR, "win11.svg")
APP_ID = "com.local.winlauncher"

# (名称, vCPU, 内存 GiB)
PRESETS = (
    ("重载多开", 8, 32),
    ("轻载多开", 12, 22),
    ("均衡", 12, 24),
)

MAX_VCPU = max(1, vm.max_big_vcpus())          # 大核逻辑线程数（本机 16）
BIG_CORES = max(1, vm.big_physical_core_count())  # 大核物理核数（本机 8）
HYBRID = vm.is_hybrid_cpu()
DEFAULT_CPU = min(12, MAX_VCPU)


def cpu_plan_text(cores: int) -> str:
    """把 vCPU 数翻译成「几颗大核 / 几线程」，让用户一眼看懂绑定方式。"""
    cores = int(cores)
    if not HYBRID:
        return f"{cores} vCPU"
    try:
        plan = vm.build_pin_plan(cores)
    except Exception:  # noqa: BLE001
        return f"{cores} vCPU"
    return f"{plan.used_cores} 颗大核 / {cores} 线程"

# --------------------------------------------------------------------------- #
# 样式
# --------------------------------------------------------------------------- #
CSS_ADW = """
/* 品牌强调色：Win11 蓝（启动按钮独立写死，避免被系统强调色覆盖） */
.hero-title { font-size: 25px; font-weight: 800; }
.hero-sub { font-size: 13px; color: alpha(@window_fg_color, 0.60); }

.section-label { font-size: 12px; font-weight: 700; color: alpha(@window_fg_color, 0.55); }

.status-title { font-size: 15px; font-weight: 700; }
.status-detail { font-size: 12.5px; color: alpha(@window_fg_color, 0.58); }

.dot {
  min-width: 10px; min-height: 10px; border-radius: 99px;
  background-color: alpha(@window_fg_color, 0.32);
  box-shadow: 0 0 0 4px alpha(@window_fg_color, 0.07);
}
.dot.running { background-color: @success_color; box-shadow: 0 0 0 4px alpha(@success_color, 0.16); }
.dot.paused  { background-color: @warning_color; box-shadow: 0 0 0 4px alpha(@warning_color, 0.16); }
.dot.error   { background-color: @error_color;   box-shadow: 0 0 0 4px alpha(@error_color, 0.16); }

button.refresh { min-width: 32px; min-height: 32px; padding: 0; border-radius: 99px; }

/* 预设 chips：分段式胶囊，选中时淡淡的强调色 */
button.preset {
  border-radius: 10px;
  padding: 7px 6px;
  font-size: 12.5px;
  font-weight: 600;
  background-color: alpha(@window_fg_color, 0.055);
  background-image: none;
  border: none;
  box-shadow: none;
  color: alpha(@window_fg_color, 0.82);
  transition: background-color 120ms ease, color 120ms ease;
}
button.preset:hover { background-color: alpha(@window_fg_color, 0.10); }
button.preset:active { background-color: alpha(@window_fg_color, 0.14); }
button.preset.selected { background-color: alpha(@accent_bg_color, 0.16); color: @accent_color; }
button.preset.selected:hover { background-color: alpha(@accent_bg_color, 0.21); }

.hint { font-size: 12px; color: alpha(@window_fg_color, 0.55); }
.hint.warning { color: @warning_color; }

/* 主操作：Win11 蓝、48px 高、圆角、悬停变亮 */
button.launch {
  min-height: 48px;
  border-radius: 12px;
  padding: 0 18px;
  background-color: #0078d4;
  background-image: none;
  color: #ffffff;
  border: none;
  box-shadow: none;
  font-size: 15px;
  font-weight: 700;
  transition: background-color 120ms ease;
}
button.launch:hover { background-color: #0a86e6; }
button.launch:active { background-color: #006cbe; }
button.launch:focus-visible { outline: 2px solid alpha(#0078d4, 0.65); outline-offset: 3px; }
button.launch:disabled { background-color: alpha(#0078d4, 0.72); }
button.launch label { color: #ffffff; }

progressbar.launch-progress trough {
  min-height: 3px; border-radius: 99px;
  background-color: alpha(@window_fg_color, 0.10);
}
progressbar.launch-progress progress {
  min-height: 3px; border-radius: 99px;
  background-color: #0078d4;
}

button.log-toggle { padding: 6px 8px; border-radius: 9px; }
button.log-toggle label { font-size: 12.5px; font-weight: 600; color: alpha(@window_fg_color, 0.72); }
.log-count { font-size: 12px; color: alpha(@window_fg_color, 0.42); }

.log-panel { background-color: alpha(@window_fg_color, 0.05); border-radius: 12px; }
textview.log-view { background-color: transparent; }
textview.log-view text { background-color: transparent; color: alpha(@window_fg_color, 0.88); }
"""

CSS_GTK = """
.hero-title { font-size: 24px; font-weight: 800; }
.hero-sub { font-size: 12px; }
.section-label { font-size: 12px; font-weight: 700; }
.status-title { font-size: 15px; font-weight: 700; }
.status-detail { font-size: 12px; }

.dot { min-width: 10px; min-height: 10px; border-radius: 99px; background-color: #9a9996; }
.dot.running { background-color: #2ec27e; }
.dot.paused { background-color: #e5a50a; }
.dot.error { background-color: #e01b24; }

button.preset { border-radius: 10px; padding: 7px 6px; font-size: 12px; font-weight: 600; }
button.preset.selected { background-color: #0078d4; color: #ffffff; }

.hint { font-size: 12px; }
.hint.warning { color: #e5a50a; }

button.launch {
  min-height: 44px; border-radius: 11px; padding: 0 18px;
  background-color: #0078d4; background-image: none;
  color: #ffffff; border: none; box-shadow: none;
  font-size: 15px; font-weight: 700;
}
button.launch:hover { background-color: #0a86e6; }
button.launch label { color: #ffffff; }

progressbar.launch-progress trough { min-height: 3px; border-radius: 99px; }

.fb-card { border-radius: 12px; padding: 12px 14px; background-color: rgba(128, 128, 128, 0.10); }
.log-panel { border-radius: 12px; padding: 0; background-color: rgba(128, 128, 128, 0.10); }
.log-count { font-size: 12px; }
"""


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #
def fmt_gib(value: float) -> str:
    return f"{value:.0f}" if abs(value - round(value)) < 0.05 else f"{value:.1f}"


def _icon_available(name: str) -> bool:
    display = Gdk.Display.get_default()
    if display is None:
        return False
    return Gtk.IconTheme.get_for_display(display).has_icon(name)


def _first_icon(*names: str) -> str | None:
    for name in names:
        if _icon_available(name):
            return name
    return None


def _dot_class(state: str) -> str:
    if state == "running":
        return "running"
    if state in ("paused", "pmsuspended"):
        return "paused"
    if state == "crashed":
        return "error"
    return ""


# --------------------------------------------------------------------------- #
# 行为（与具体 UI 无关，两个窗口共用）
# --------------------------------------------------------------------------- #
class LauncherBehaviour:
    """混入类：所有按钮/线程/状态逻辑。

    子类负责构建控件并暴露这些属性：
      cores_adj, mem_adj, start_btn, start_icon, start_label, start_spinner,
      progress, form_box, hint, presets(list[dict(btn/cores/mem)]),
      refresh_btn, status_dot, status_title, status_detail,
      logbuf, log_view, log_toggle, log_chevron, log_revealer, log_count
    并实现 _toast(message, error=False) 与 _ask_confirm(heading, body, on_ok)。
    """

    # ---- 初始化 ---------------------------------------------------------
    def _init_behaviour(self) -> None:
        self.busy = False
        self.alive = True
        self._querying = False
        self._pulse_id = 0
        self._syncing = False
        self._info = None
        self._log_count = 0

        self.cores_adj.connect("value-changed", self._on_value_changed)
        self.mem_adj.connect("value-changed", self._on_value_changed)
        self.start_btn.connect("clicked", lambda *_: self._on_start_clicked())
        self.refresh_btn.connect("clicked", lambda *_: self._refresh())
        self.log_toggle.connect("toggled", lambda *_: self._on_log_toggled())

        self.set_default_widget(self.start_btn)

        shortcuts = Gtk.ShortcutController()
        shortcuts.set_scope(Gtk.ShortcutScope.LOCAL)
        shortcuts.add_shortcut(Gtk.Shortcut.new(
            Gtk.ShortcutTrigger.parse_string("Escape"),
            Gtk.CallbackAction.new(lambda *_: (self.close(), True)[1])))
        self.add_controller(shortcuts)

        self._update_hint()
        self._sync_preset_selection()
        self._append_log("启动器已就绪，正在读取虚拟机状态…")

    # ---- 状态刷新 -------------------------------------------------------
    def _update_refresh_sensitivity(self) -> None:
        self.refresh_btn.set_sensitive(not self.busy and not self._querying)

    def _refresh(self) -> None:
        if self._querying or self.busy:
            return
        self._querying = True
        self._update_refresh_sensitivity()
        if self._info is None:
            self.status_title.set_text("正在读取状态…")
            self.status_detail.set_text("正在查询 virtual machine")
        threading.Thread(target=self._query_worker, daemon=True).start()

    def _query_worker(self) -> None:
        try:
            info = vm.read_info()
        except Exception as exc:  # noqa: BLE001
            GLib.idle_add(self._apply_status_error, vm.friendly_error(exc))
        else:
            GLib.idle_add(self._apply_info, info)

    def _apply_info(self, info) -> bool:
        if not self.alive:
            return False
        self._querying = False
        self._info = info
        self.status_dot.remove_css_class("running")
        self.status_dot.remove_css_class("paused")
        self.status_dot.remove_css_class("error")
        cls = _dot_class(info.state)
        if cls:
            self.status_dot.add_css_class(cls)

        self.status_title.set_text(vm.state_zh(info.state))
        if info.vcpu or info.memory_gib:
            self.status_detail.set_text(
                f"当前配置 {info.vcpu} vCPU · {fmt_gib(info.memory_gib)} GiB")
        else:
            self.status_detail.set_text("当前配置未知")
        self._update_refresh_sensitivity()
        self._update_hint()
        return False

    def _apply_status_error(self, message: str) -> bool:
        if not self.alive:
            return False
        self._querying = False
        self._info = None
        self.status_dot.remove_css_class("running")
        self.status_dot.remove_css_class("paused")
        self.status_dot.add_css_class("error")
        self.status_title.set_text("无法读取状态")
        self.status_detail.set_text(message)
        self._update_refresh_sensitivity()
        return False

    # ---- 表单联动 -------------------------------------------------------
    def _on_value_changed(self, _adj) -> None:
        self._update_hint()
        if not self._syncing:
            self._sync_preset_selection()

    def _on_preset_clicked(self, _btn, index: int) -> None:
        if self.busy:
            return
        _name, cores, mem = PRESETS[index]
        self._syncing = True
        self.cores_adj.set_value(cores)
        self.mem_adj.set_value(mem)
        self._syncing = False
        self._update_hint()
        self._sync_preset_selection()

    def _sync_preset_selection(self) -> None:
        cores = int(self.cores_adj.get_value())
        mem = int(self.mem_adj.get_value())
        match = None
        for i, (_n, c, m) in enumerate(PRESETS):
            if c == cores and m == mem:
                match = i
                break
        self._syncing = True
        for i, preset in enumerate(self.presets):
            preset["btn"].remove_css_class("selected")
            if i == match:
                preset["btn"].add_css_class("selected")
        self._syncing = False

    def _update_hint(self) -> None:
        mem = int(self.mem_adj.get_value())
        cores = int(self.cores_adj.get_value())
        cpu_prefix = f"CPU：{cores} vCPU → {cpu_plan_text(cores)}，大核整核独占、宿主只用小核。\n" if HYBRID else ""
        try:
            _total, avail = vm.host_memory_gib()
        except Exception:  # noqa: BLE001
            self.hint.set_text(f"{cpu_prefix}将为 VM 分配 {mem} GiB。")
            return

        remaining = avail - mem
        running = bool(self._info and self._info.state == "running")
        if remaining >= 0:
            text = (f"{cpu_prefix}将为 VM 分配 {mem} GiB；宿主当前可用约 {avail:.1f} GiB，"
                    f"分配后预计剩 ~{remaining:.1f} GiB")
            warn = False
        else:
            text = (f"{cpu_prefix}将为 VM 分配 {mem} GiB；宿主当前可用约 {avail:.1f} GiB，"
                    f"已超出当前可用约 {abs(remaining):.1f} GiB")
            warn = True
            if running:
                text += "（虚拟机正在运行，关机后会释放其内存）"
        self.hint.set_text(text)
        if warn:
            self.hint.add_css_class("warning")
        else:
            self.hint.remove_css_class("warning")

    # ---- 启动流程 -------------------------------------------------------
    def _on_start_clicked(self) -> None:
        if self.busy:
            return
        if self._info is None:
            self._toast("还没有读到虚拟机状态，请稍候或点右上角刷新", error=True)
            self._refresh()
            return
        if self._info.state == "shut off":
            self._begin()
            return

        heading = "虚拟机正在运行" if self._info.state == "running" \
            else f"虚拟机{vm.state_zh(self._info.state)}"
        body = ("将先关机、应用新的核心数与内存，再重新启动。"
                "如果虚拟机未响应关机请求，会在 90 秒后强制关闭。继续吗？")
        self._ask_confirm(heading, body, self._begin)

    def _begin(self) -> None:
        cores = int(self.cores_adj.get_value())
        mem = int(self.mem_adj.get_value())
        self._expand_log(True)
        self._append_log(f"—— 开始：{cores} vCPU / {mem} GiB ——")
        self._set_busy(True, "准备中…")
        threading.Thread(target=self._worker, args=(cores, mem), daemon=True).start()

    def _worker(self, cores: int, mem: int) -> None:
        def log(message: str, level: str = "info") -> None:
            GLib.idle_add(self._append_log, message, level)

        def phase(message: str) -> None:
            GLib.idle_add(self._set_phase, message)

        try:
            vm.launch(cores, mem, log, phase)
        except Exception as exc:  # noqa: BLE001
            message = vm.friendly_error(exc)
            raw = str(exc).strip()
            if raw and raw != message:
                log(f"详细错误：{raw}", "error")
            log(message, "error")
            GLib.idle_add(self._finish, False, message)
        else:
            GLib.idle_add(self._finish, True, "虚拟机已启动 ✅")

    def _finish(self, ok: bool, message: str) -> bool:
        if not self.alive:
            return False
        self._set_busy(False)
        self._append_log("完成。" if ok else "已中止。", "ok" if ok else "error")
        self._toast(message if ok else f"启动失败：{message}", error=not ok)
        self._refresh()
        return False

    def _set_phase(self, phase: str) -> bool:
        if not self.alive:
            return False
        if self.busy:
            self.start_label.set_text(phase)
        return False

    def _set_busy(self, busy: bool, phase: str | None = None) -> None:
        self.busy = busy
        self.start_btn.set_sensitive(not busy)
        self.start_label.set_text(phase or "启动")
        self.start_spinner.set_visible(busy)
        if hasattr(self.start_spinner, "start"):
            if busy:
                self.start_spinner.start()
            else:
                self.start_spinner.stop()
        if self.start_icon is not None:
            self.start_icon.set_visible(not busy)
        self.form_box.set_sensitive(not busy)
        self.progress.set_visible(busy)
        if busy:
            self.progress.pulse()
            if not self._pulse_id:
                self._pulse_id = GLib.timeout_add(120, self._pulse_step)
        elif self._pulse_id:
            GLib.source_remove(self._pulse_id)
            self._pulse_id = 0
        self._update_refresh_sensitivity()

    def focus_start(self) -> None:
        """窗口显示后把焦点放到主按钮（Enter 即可启动）。"""
        def _focus():
            if self.alive:
                self.start_btn.grab_focus()
            return False

        GLib.idle_add(_focus)

    def _pulse_step(self) -> bool:
        if not self.busy:
            self._pulse_id = 0
            return False
        self.progress.pulse()
        return True

    # ---- 日志 -----------------------------------------------------------
    def _on_log_toggled(self) -> None:
        expanded = self.log_toggle.get_active()
        self.log_revealer.set_reveal_child(expanded)
        self.log_chevron.set_from_icon_name(
            "pan-down-symbolic" if expanded else "pan-end-symbolic")

    def _expand_log(self, expand: bool) -> None:
        if self.log_toggle.get_active() != expand:
            self.log_toggle.set_active(expand)
        else:
            self._on_log_toggled()

    def _append_log(self, message: str, level: str = "info") -> bool:
        if not self.alive:
            return False
        prefix = {"ok": "✓ ", "warn": "⚠ ", "error": "✕ "}.get(level, "› ")
        line = f"{time.strftime('%H:%M:%S')}  {prefix}{message}\n"
        end = self.logbuf.get_end_iter()
        if level == "error":
            self.logbuf.insert_with_tags_by_name(end, line, "strong")
        else:
            self.logbuf.insert(end, line)
        self._log_count += 1
        self.log_count.set_text(f"{self._log_count} 条")
        try:
            self.log_view.scroll_to_iter(self.logbuf.get_end_iter(), 0.0, False, 0.0, 0.0)
        except Exception:  # noqa: BLE001  # 尚未 realize 时忽略
            pass
        return False

    # ---- 通用小部件构造 -------------------------------------------------
    def _make_hero(self, picture_size: int):
        """Logo + 标题 + 副标题。"""
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)

        if os.path.exists(LOGO):
            picture = Gtk.Picture.new_for_filename(LOGO)
            picture.set_content_fit(Gtk.ContentFit.CONTAIN)
            picture.set_can_shrink(True)
        else:
            picture = Gtk.Image.new_from_icon_name("computer-symbolic")
            picture.set_pixel_size(picture_size)
        picture.set_size_request(picture_size, picture_size)
        picture.set_valign(Gtk.Align.CENTER)
        hero.append(picture)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        texts.set_valign(Gtk.Align.CENTER)

        title = Gtk.Label(label="启动Windows")
        title.set_xalign(0)
        title.add_css_class("hero-title")

        subtitle = Gtk.Label(label=f"Windows 虚拟机 · {vm.DOMAIN}")
        subtitle.set_xalign(0)
        subtitle.add_css_class("hero-sub")

        texts.append(title)
        texts.append(subtitle)
        hero.append(texts)
        return hero

    def _make_presets(self):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.presets = []
        for index, (name, cores, mem) in enumerate(PRESETS):
            btn = Gtk.Button(label=name)
            btn.add_css_class("preset")
            btn.set_hexpand(True)
            btn.set_tooltip_text(f"{cores} vCPU · {cpu_plan_text(cores)} / {mem} GiB")
            btn.connect("clicked", self._on_preset_clicked, index)
            row.append(btn)
            self.presets.append({"btn": btn, "cores": cores, "mem": mem})
        return row

    def _make_launch(self, spinner_is_adw: bool):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        self.start_btn = Gtk.Button()
        self.start_btn.add_css_class("launch")
        self.start_btn.set_hexpand(True)
        self.start_btn.update_property([Gtk.AccessibleProperty.LABEL], ["启动虚拟机"])

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        content.set_halign(Gtk.Align.CENTER)
        content.set_valign(Gtk.Align.CENTER)

        icon_name = _first_icon("media-playback-start-symbolic", "system-run-symbolic")
        self.start_icon = Gtk.Image.new_from_icon_name(icon_name) if icon_name else None
        if self.start_icon is not None:
            self.start_icon.set_pixel_size(17)

        if spinner_is_adw and HAVE_ADW:
            self.start_spinner = Adw.Spinner()
            self.start_spinner.set_size_request(18, 18)
        else:
            self.start_spinner = Gtk.Spinner()
        self.start_spinner.set_visible(False)

        self.start_label = Gtk.Label(label="启动")
        if self.start_icon is not None:
            content.append(self.start_icon)
        content.append(self.start_spinner)
        content.append(self.start_label)

        self.start_btn.set_child(content)
        box.append(self.start_btn)

        self.progress = Gtk.ProgressBar()
        self.progress.add_css_class("launch-progress")
        self.progress.set_visible(False)
        box.append(self.progress)
        return box

    def _make_log(self):
        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self.log_toggle = Gtk.ToggleButton()
        self.log_toggle.add_css_class("flat")
        self.log_toggle.add_css_class("log-toggle")
        self.log_toggle.set_hexpand(True)
        self.log_toggle.update_property([Gtk.AccessibleProperty.LABEL], ["运行日志"])

        toggle_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.log_chevron = Gtk.Image.new_from_icon_name("pan-end-symbolic")
        label = Gtk.Label(label="运行日志")
        self.log_count = Gtk.Label(label="")
        self.log_count.add_css_class("log-count")
        self.log_count.set_hexpand(True)
        self.log_count.set_xalign(1)
        toggle_box.append(self.log_chevron)
        toggle_box.append(label)
        toggle_box.append(self.log_count)
        self.log_toggle.set_child(toggle_box)

        self.log_revealer = Gtk.Revealer()
        self.log_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.log_revealer.set_transition_duration(180)
        self.log_revealer.set_reveal_child(False)

        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        panel.add_css_class("log-panel")
        panel.set_margin_top(8)

        self.logbuf = Gtk.TextBuffer()
        self.logbuf.create_tag("strong", weight=Pango.Weight.BOLD)

        self.log_view = Gtk.TextView(buffer=self.logbuf)
        self.log_view.add_css_class("log-view")
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_monospace(True)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.set_top_margin(10)
        self.log_view.set_bottom_margin(10)
        self.log_view.set_left_margin(12)
        self.log_view.set_right_margin(10)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_size_request(-1, 160)
        scroller.set_child(self.log_view)
        panel.append(scroller)
        self.log_revealer.set_child(panel)

        container.append(self.log_toggle)
        container.append(self.log_revealer)
        return container

    def _make_status_row(self):
        """状态圆点 + 状态/配置文字 + 刷新按钮。"""
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)

        self.status_dot = Gtk.Box()
        self.status_dot.add_css_class("dot")
        self.status_dot.set_valign(Gtk.Align.START)
        self.status_dot.set_margin_top(6)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        texts.set_hexpand(True)
        self.status_title = Gtk.Label(label="正在读取状态…")
        self.status_title.set_xalign(0)
        self.status_title.add_css_class("status-title")
        self.status_detail = Gtk.Label(label=vm.DOMAIN)
        self.status_detail.set_xalign(0)
        self.status_detail.set_wrap(True)
        self.status_detail.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.status_detail.add_css_class("status-detail")
        texts.append(self.status_title)
        texts.append(self.status_detail)

        icon = _first_icon("view-refresh-symbolic", "emblem-synchronizing-symbolic")
        self.refresh_btn = Gtk.Button()
        if icon:
            self.refresh_btn.set_child(Gtk.Image.new_from_icon_name(icon))
        else:
            self.refresh_btn.set_label("刷新")
        self.refresh_btn.add_css_class("flat")
        self.refresh_btn.add_css_class("refresh")
        self.refresh_btn.set_tooltip_text("刷新虚拟机状态")
        self.refresh_btn.update_property([Gtk.AccessibleProperty.LABEL], ["刷新虚拟机状态"])
        self.refresh_btn.set_valign(Gtk.Align.CENTER)

        box.append(self.status_dot)
        box.append(texts)
        box.append(self.refresh_btn)
        return box


# --------------------------------------------------------------------------- #
# libadwaita 窗口
# --------------------------------------------------------------------------- #
class AdwLauncherWindow(Adw.ApplicationWindow, LauncherBehaviour):
    def __init__(self, application):
        super().__init__(application=application)
        self.use_adw = True
        self._build()
        self._init_behaviour()
        self.connect("destroy", self._on_destroy)
        self._refresh()

    def _on_destroy(self, *_args):
        self.alive = False
        if self._pulse_id:
            GLib.source_remove(self._pulse_id)
            self._pulse_id = 0

    def _build(self):
        self.set_title("启动Windows")
        self.set_default_size(492, 660)
        self.set_size_request(420, -1)

        self.toast_overlay = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(self._make_headerbar())
        self.toast_overlay.set_child(toolbar)
        self.set_content(self.toast_overlay)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        toolbar.set_content(scroller)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(560)
        clamp.set_tightening_threshold(480)
        scroller.set_child(clamp)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        root.set_margin_top(12)
        root.set_margin_bottom(24)
        root.set_margin_start(22)
        root.set_margin_end(22)
        clamp.set_child(root)

        # 品牌头部
        root.append(self._make_hero(72))

        # 状态卡片
        status_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        status_card.add_css_class("card")
        status_inner = self._make_status_row()
        status_inner.set_margin_top(13)
        status_inner.set_margin_bottom(13)
        status_inner.set_margin_start(16)
        status_inner.set_margin_end(12)
        status_card.append(status_inner)
        root.append(status_card)

        # 快速配置
        preset_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preset_label = Gtk.Label(label="快速配置")
        preset_label.set_xalign(0)
        preset_label.add_css_class("section-label")
        preset_label.set_margin_start(2)
        preset_box.append(preset_label)
        preset_box.append(self._make_presets())

        # 资源分配（Adw 设置卡片）
        config_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        group = Adw.PreferencesGroup()
        group.set_title("资源分配")

        self.cores_adj = Gtk.Adjustment(
            value=DEFAULT_CPU, lower=1, upper=MAX_VCPU, step_increment=1, page_increment=2)
        self.cores_row = Adw.SpinRow.new(self.cores_adj, 1, 0)
        self.cores_row.set_title("核心数")
        if HYBRID:
            self.cores_row.set_subtitle(
                f"1 – {MAX_VCPU} vCPU · 每 2 vCPU 占 1 颗大核（整核独占）")
        else:
            self.cores_row.set_subtitle(f"1 – {MAX_VCPU} vCPU")

        self.mem_adj = Gtk.Adjustment(
            value=32, lower=4, upper=128, step_increment=1, page_increment=4)
        self.mem_row = Adw.SpinRow.new(self.mem_adj, 1, 0)
        self.mem_row.set_title("内存")
        self.mem_row.set_subtitle("4 – 128 GiB")

        group.add(self.cores_row)
        group.add(self.mem_row)
        config_area.append(group)

        self.hint = Gtk.Label(label="")
        self.hint.set_xalign(0)
        self.hint.set_wrap(True)
        self.hint.add_css_class("hint")
        self.hint.set_margin_start(4)
        self.hint.set_margin_top(2)
        config_area.append(self.hint)

        # 表单区（忙碌时整体禁用）
        self.form_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.form_box.append(preset_box)
        self.form_box.append(config_area)
        root.append(self.form_box)

        # 主操作
        root.append(self._make_launch(spinner_is_adw=True))

        # 日志
        root.append(self._make_log())

    def _make_headerbar(self):
        header = Adw.HeaderBar()
        header.add_css_class("flat")
        title = Gtk.Label(label="启动Windows")
        title.add_css_class("title")
        header.set_title_widget(title)
        return header

    # ---- 对话框 / 提示 ---------------------------------------------------
    def _toast(self, message: str, error: bool = False):
        toast = Adw.Toast.new(message)
        toast.set_timeout(6 if error else 4)
        if error:
            toast.set_priority(Adw.ToastPriority.HIGH)
        self.toast_overlay.add_toast(toast)

    def _ask_confirm(self, heading: str, body: str, on_ok):
        dialog = Adw.MessageDialog(transient_for=self, heading=heading, body=body)
        dialog.add_response("cancel", "取消")
        dialog.add_response("go", "关机并启动")
        dialog.set_response_appearance("go", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("go")
        dialog.set_close_response("cancel")

        def _on_response(_dialog, response):
            if response == "go":
                on_ok()

        dialog.connect("response", _on_response)
        dialog.present()


# --------------------------------------------------------------------------- #
# 纯 GTK4 回退窗口（无 libadwaita 时）
# --------------------------------------------------------------------------- #
class FallbackLauncherWindow(Gtk.ApplicationWindow, LauncherBehaviour):
    def __init__(self, application):
        super().__init__(application=application)
        self.use_adw = False
        self._build()
        self._init_behaviour()
        self.connect("destroy", self._on_destroy)
        self._refresh()

    def _on_destroy(self, *_args):
        self.alive = False
        if self._pulse_id:
            GLib.source_remove(self._pulse_id)
            self._pulse_id = 0

    def _build(self):
        self.set_title("启动Windows")
        self.set_default_size(480, 680)
        self.set_size_request(420, -1)

        header = Gtk.HeaderBar()
        title = Gtk.Label(label="启动Windows")
        title.add_css_class("title")
        header.set_title_widget(title)
        self.set_titlebar(header)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(10)
        outer.set_margin_bottom(18)
        outer.set_margin_start(18)
        outer.set_margin_end(18)
        self.set_child(outer)

        self.toast_revealer = Gtk.Revealer()
        self.toast_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        self.toast_label = Gtk.Label()
        self.toast_label.set_wrap(True)
        self.toast_label.set_xalign(0)
        self.toast_label.set_margin_top(6)
        self.toast_label.set_margin_bottom(2)
        self.toast_revealer.set_child(self.toast_label)
        outer.append(self.toast_revealer)

        outer.append(self._make_hero(64))

        status_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        status_card.add_css_class("fb-card")
        status_inner = self._make_status_row()
        status_card.append(status_inner)
        outer.append(status_card)

        preset_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preset_label = Gtk.Label(label="快速配置")
        preset_label.set_xalign(0)
        preset_label.add_css_class("section-label")
        preset_box.append(preset_label)
        preset_box.append(self._make_presets())

        config_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        frame = Gtk.Frame(label="资源分配")
        frame_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        frame_box.set_margin_top(10)
        frame_box.set_margin_bottom(10)
        frame_box.set_margin_start(12)
        frame_box.set_margin_end(12)

        self.cores_adj = Gtk.Adjustment(
            value=DEFAULT_CPU, lower=1, upper=MAX_VCPU, step_increment=1, page_increment=2)
        self.mem_adj = Gtk.Adjustment(
            value=32, lower=4, upper=128, step_increment=1, page_increment=4)

        for text, adj, suffix in (
            ("核心数 (vCPU)", self.cores_adj, f"1 – {MAX_VCPU}"),
            ("内存 (GiB)", self.mem_adj, "4 – 128"),
        ):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            label = Gtk.Label(label=text)
            label.set_xalign(0)
            label.set_hexpand(True)
            spin = Gtk.SpinButton.new(adj, 1, 0)
            spin.set_numeric(True)
            spin.update_property([Gtk.AccessibleProperty.LABEL], [text])
            spin.set_valign(Gtk.Align.CENTER)
            row.append(label)
            row.append(spin)
            frame_box.append(row)

        frame.set_child(frame_box)
        config_area.append(frame)

        self.hint = Gtk.Label(label="")
        self.hint.set_xalign(0)
        self.hint.set_wrap(True)
        self.hint.add_css_class("hint")
        config_area.append(self.hint)

        self.form_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.form_box.append(preset_box)
        self.form_box.append(config_area)
        outer.append(self.form_box)

        outer.append(self._make_launch(spinner_is_adw=False))
        outer.append(self._make_log())

    def _toast(self, message: str, error: bool = False):
        self.toast_label.set_text(("✕ " if error else "✓ ") + message)
        self.toast_revealer.set_reveal_child(True)
        if getattr(self, "_toast_id", 0):
            GLib.source_remove(self._toast_id)
        self._toast_id = GLib.timeout_add(
            6000 if error else 4000, self._hide_toast)

    def _hide_toast(self):
        self._toast_id = 0
        self.toast_revealer.set_reveal_child(False)
        return False

    def _ask_confirm(self, heading: str, body: str, on_ok):
        dialog = Gtk.AlertDialog()
        dialog.set_message(heading)
        dialog.set_detail(body)
        dialog.set_buttons(["取消", "关机并启动"])
        dialog.set_cancel_button(0)
        dialog.set_default_button(1)

        def _on_choose(dlg, result):
            try:
                index = dlg.choose_finish(result)
            except GLib.Error:
                return
            if index == 1:
                on_ok()

        dialog.choose(self, None, _on_choose)


# --------------------------------------------------------------------------- #
# 应用
# --------------------------------------------------------------------------- #
_AppBase = Adw.Application if (HAVE_ADW and not FORCE_GTK) else Gtk.Application


class LauncherApplication(_AppBase):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window = None
        self._css_loaded = False

    def _load_css(self):
        if self._css_loaded:
            return
        self._css_loaded = True
        provider = Gtk.CssProvider()

        def _on_error(_provider, section, error):
            print(f"[css] {error.message} @ {section.to_string()}", flush=True)

        provider.connect("parsing-error", _on_error)
        provider.load_from_string(CSS_ADW if (HAVE_ADW and not FORCE_GTK) else CSS_GTK)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def do_activate(self):
        self._load_css()
        if self.window is None:
            if HAVE_ADW and not FORCE_GTK:
                self.window = AdwLauncherWindow(self)
            else:
                self.window = FallbackLauncherWindow(self)
        self.window.present()
        self.window.focus_start()

        # 自动化自检：启动后自动退出（用于编译/冒烟测试）
        if os.environ.get("WINLAUNCHER_SELFTEST") == "1":
            delay = int(os.environ.get("WINLAUNCHER_SELFTEST_MS", "1200"))
            GLib.timeout_add(delay, self._selftest_quit)

    def _selftest_quit(self):
        if self.window is not None:
            self.window.destroy()
            self.window = None
        self.quit()
        return False


def run(argv):
    return LauncherApplication().run(argv)
