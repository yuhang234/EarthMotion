# -*- coding: utf-8 -*-
"""
地球此刻 · 禅意任务栏地球运动刻度 (Zen Taskbar Earth Motion)
直接在 Windows 任务栏时钟位置展示地球自转与公转运动画面，彻底替代系统时间显示。
"""

import ctypes
import ctypes.wintypes
import json
import math
import sys
import time
import winreg
from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
    QSystemTrayIcon,
    QWidget,
)

# ── 天文周期常数 ─────────────────────────────────────────────────────────────
SOLAR_DAY_SECONDS = 86400.0            # 本地自然太阳日 (24h = 86400s)
SIDEREAL_DAY_SECONDS = 86164.0905      # 地球自转恒星日 (23h 56m 4.09s)
ROTATION_SECONDS = SIDEREAL_DAY_SECONDS
ORBIT_SECONDS = 365.24219 * 86400.0    # 地球公转回归年 (365.24219d)
ORBIT_EPOCH = datetime(2000, 3, 20, 7, 35, tzinfo=timezone.utc)  # J2000 春分点为公转 0° 参考
J2000_EPOCH = datetime(2000, 1, 1, 12, 0, tzinfo=timezone.utc)

EXPLORER_ADV_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
THEME_PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"

# ── 禅意东方星象配色 (Zen Oriental Astronomy Palette) ────────────────────────
ZEN_BG_DARK = QColor(20, 22, 26, 248)        # 玄墨底
ZEN_TASKBAR_DARK = QColor(28, 28, 28, 255)   # Win11 深色任务栏同色
ZEN_TASKBAR_LIGHT = QColor(243, 243, 243, 255)
ZEN_TEXT_MAIN = QColor(236, 238, 242)        # 宣纸白
ZEN_TEXT_SUB = QColor(148, 156, 170)         # 苍灰
ZEN_TEXT_DIM = QColor(98, 106, 120)          # 远山灰
ZEN_CYAN = QColor(118, 198, 224)             # 天青 · 自转
ZEN_AMBER = QColor(234, 188, 118)            # 琥珀金 · 公转 / 日曜
ZEN_JADE = QColor(126, 196, 158)             # 翠微 · 陆地
ZEN_OCEAN_HI = QColor(68, 138, 188)          # 沧海亮部
ZEN_OCEAN_LO = QColor(22, 48, 78)            # 深海夜侧

SOLAR_TERMS = [
    "春分", "清明", "谷雨", "立夏", "小满", "芒种",
    "夏至", "小暑", "大暑", "立秋", "处暑", "白露",
    "秋分", "寒露", "霜降", "立冬", "小雪", "大雪",
    "冬至", "小寒", "大寒", "立春", "雨水", "惊蛰",
]


def earth_progress(now: datetime | None = None, spin_mode: str = "local_solar") -> tuple[float, float, float]:
    """返回 (自转进度 0..1, 公转进度 0..1, J2000 至今恒星日圈数).

    spin_mode:
    - "local_solar"（默认）：按用户本地时区当日 00:00 起点、24 小时（86400 秒自然太阳日）计算，
      如本地 16:00 显示 66.7%，避免恒星日每天 23:56 提前归零两次的反直觉现象；
    - "utc_sidereal"：按当日 UTC 00:00 起点与恒星日（86164.0905 秒）计算。
    """
    if now is None:
        now_utc = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now_utc = now.astimezone().astimezone(timezone.utc)
    else:
        now_utc = now.astimezone(timezone.utc)

    if spin_mode == "utc_sidereal":
        midnight_utc = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        spin = ((now_utc - midnight_utc).total_seconds() / SIDEREAL_DAY_SECONDS) % 1.0
    else:
        now_local = now_utc.astimezone()
        midnight_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        spin = max(0.0, min(1.0, (now_local - midnight_local).total_seconds() / SOLAR_DAY_SECONDS))

    orbit = ((now_utc - ORBIT_EPOCH).total_seconds() / ORBIT_SECONDS) % 1.0
    total_rotations = (now_utc - J2000_EPOCH).total_seconds() / SIDEREAL_DAY_SECONDS
    return spin, orbit, total_rotations


def current_solar_term(orbit_ratio: float) -> str:
    idx = int((orbit_ratio * 24.0) % 24)
    return SOLAR_TERMS[idx]


# ── 64-bit 安全 Win32 API 封装 (无任何 WNDPROC 回调指针转换) ─────────────────
class Win32TaskbarHelper:
    def __init__(self):
        self.user32 = ctypes.windll.user32
        self._setup_signatures()

    def _setup_signatures(self):
        u = self.user32
        u.FindWindowW.argtypes = [ctypes.wintypes.LPCWSTR, ctypes.wintypes.LPCWSTR]
        u.FindWindowW.restype = ctypes.wintypes.HWND

        u.FindWindowExW.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.HWND,
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.LPCWSTR,
        ]
        u.FindWindowExW.restype = ctypes.wintypes.HWND

        u.GetWindowRect.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.POINTER(ctypes.wintypes.RECT),
        ]
        u.GetWindowRect.restype = ctypes.wintypes.BOOL

        u.IsWindowVisible.argtypes = [ctypes.wintypes.HWND]
        u.IsWindowVisible.restype = ctypes.wintypes.BOOL

        u.SetWindowPos.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        u.SetWindowPos.restype = ctypes.wintypes.BOOL

        u.SendMessageTimeoutW.argtypes = [
            ctypes.wintypes.HWND,
            ctypes.wintypes.UINT,
            ctypes.wintypes.WPARAM,
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.UINT,
            ctypes.wintypes.UINT,
            ctypes.POINTER(ctypes.wintypes.DWORD),
        ]
        u.SendMessageTimeoutW.restype = ctypes.c_ssize_t

        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = ctypes.wintypes.HWND

        u.GetCursorPos.argtypes = [ctypes.POINTER(ctypes.wintypes.POINT)]
        u.GetCursorPos.restype = ctypes.wintypes.BOOL

        u.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u.GetAsyncKeyState.restype = ctypes.c_short

    def get_cursor_pos(self) -> tuple[int, int]:
        pt = ctypes.wintypes.POINT()
        if self.user32.GetCursorPos(ctypes.byref(pt)):
            return (pt.x, pt.y)
        return (0, 0)

    def is_left_button_down(self) -> bool:
        VK_LBUTTON = 0x01
        return bool(self.user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000)

    def get_rect(self, hwnd) -> tuple[int, int, int, int] | None:
        if not hwnd:
            return None
        r = ctypes.wintypes.RECT()
        if self.user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return (r.left, r.top, r.right, r.bottom)
        return None

    def get_taskbar_geometry(self) -> dict | None:
        tb = self.user32.FindWindowW("Shell_TrayWnd", None)
        if not tb:
            return None
        tb_rect = self.get_rect(tb)
        if not tb_rect:
            return None
        tn = self.user32.FindWindowExW(tb, None, "TrayNotifyWnd", None)
        tn_rect = self.get_rect(tn) if tn else None

        # 检测当前前台窗口是否真正独占覆盖整个屏幕（排除通知中心、开始菜单、弹出面板及桌面）
        fg = self.user32.GetForegroundWindow()
        is_fullscreen = False
        if fg and fg != tb:
            fg_rect = self.get_rect(fg)
            if fg_rect:
                tb_w = tb_rect[2] - tb_rect[0]
                tb_h = max(32, tb_rect[3] - tb_rect[1])
                # 仅当前台窗口宽度覆盖全屏且高度 >= 屏幕总高度（即连任务栏本身都被该全屏游戏/视频遮住）时才避让
                # 若任务栏仍在屏幕可见高度之外（常规最大化窗口或系统通知浮窗），绝不隐藏任务栏挂件！
                screen_h = self.user32.GetSystemMetrics(1)
                if (
                    fg_rect[0] <= tb_rect[0]
                    and fg_rect[1] <= 0
                    and (fg_rect[2] - fg_rect[0]) >= tb_w
                    and (fg_rect[3] - fg_rect[1]) >= max(screen_h, tb_h * 15)
                ):
                    cls_buf = ctypes.create_unicode_buffer(128)
                    self.user32.GetClassNameW(fg, cls_buf, 128)
                    ignore_classes = (
                        "Progman",
                        "WorkerW",
                        "Shell_TrayWnd",
                        "Shell_SecondaryTrayWnd",
                        "Windows.UI.Core.CoreWindow",
                        "XamlExplorerHostIslandWindow",
                        "TopLevelWindowForOverflowXamlIsland",
                    )
                    if cls_buf.value not in ignore_classes:
                        GWL_STYLE = -16
                        WS_CAPTION = 0x00C00000
                        self.user32.GetWindowLongW.argtypes = [ctypes.wintypes.HWND, ctypes.c_int]
                        self.user32.GetWindowLongW.restype = ctypes.c_long
                        style = self.user32.GetWindowLongW(fg, GWL_STYLE)
                        if not (style & WS_CAPTION):
                            is_fullscreen = True

        return {
            "taskbar_hwnd": tb,
            "taskbar_rect": tb_rect,
            "notify_rect": tn_rect,
            "fullscreen": is_fullscreen,
        }

    def move_topmost_physical(self, hwnd: int, x: int, y: int, w: int, h: int):
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        HWND_TOPMOST = ctypes.wintypes.HWND(-1)
        self.user32.SetWindowPos(
            ctypes.wintypes.HWND(hwnd),
            HWND_TOPMOST,
            int(x),
            int(y),
            int(w),
            int(h),
            SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )

    def broadcast_tray_settings(self):
        HWND_BROADCAST = ctypes.wintypes.HWND(0xFFFF)
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        res = ctypes.wintypes.DWORD(0)
        self.user32.SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SETTINGCHANGE,
            0,
            "TraySettings",
            SMTO_ABORTIFHUNG,
            1000,
            ctypes.byref(res),
        )


# ── 系统注册表时钟与主题读取/切换 ───────────────────────────────────────────
def is_system_dark_taskbar() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, THEME_PERSONALIZE_KEY) as k:
            val, _ = winreg.QueryValueEx(k, "SystemUsesLightTheme")
            return int(val) == 0
    except OSError:
        return True


def get_system_clock_state() -> tuple[int, int]:
    """返回 (ShowSystrayDateTimeValueName, ShowSecondsInSystemClock)."""
    show_dt = 0
    show_sec = 0
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, EXPLORER_ADV_KEY) as k:
            try:
                v, _ = winreg.QueryValueEx(k, "ShowSystrayDateTimeValueName")
                show_dt = int(v)
            except OSError:
                show_dt = 1
            try:
                s, _ = winreg.QueryValueEx(k, "ShowSecondsInSystemClock")
                show_sec = int(s)
            except OSError:
                show_sec = 0
    except OSError:
        pass
    return show_dt, show_sec


def set_system_clock_state(show_clock: int, show_seconds: int | None = None, helper: Win32TaskbarHelper | None = None):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, EXPLORER_ADV_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "ShowSystrayDateTimeValueName", 0, winreg.REG_DWORD, int(show_clock))
            if show_seconds is not None:
                winreg.SetValueEx(k, "ShowSecondsInSystemClock", 0, winreg.REG_DWORD, int(show_seconds))
        if helper:
            helper.broadcast_tray_settings()
    except OSError:
        pass


# ── 禅意地球矢量绘制核心 (用于任务栏挂件、浮窗与托盘动态图标) ────────────────
def draw_zen_earth(
    painter: QPainter,
    center: QPointF,
    radius: float,
    spin_phase: float,
    orbit_ratio: float,
    show_orbit_ring: bool = True,
):
    """
    绘制高抗锯齿禅意地球与公转金环：
    - 外圈极细轨道环 + 公转进度弧 + 太阳微光点
    - 内球自转海洋光影、流动大陆剪影、晨昏线 (Terminator) 与黄赤交角 23.44° 倾轴
    """
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)

    # 1. 外层公转轨道禅意圆环 (Enso-inspired Orbit Ring)
    if show_orbit_ring:
        orbit_r = radius * 1.30
        orbit_rect = QRectF(center.x() - orbit_r, center.y() - orbit_r, orbit_r * 2, orbit_r * 2)

        # 轨道底环
        track_pen = QPen(QColor(255, 255, 255, 34), max(1.0, radius * 0.085))
        painter.setPen(track_pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(orbit_rect)

        # 公转走过的金色圆弧 (从正上方 90° 顺时针行进)
        arc_pen = QPen(ZEN_AMBER, max(1.25, radius * 0.115))
        arc_pen.setCapStyle(Qt.RoundCap)
        painter.setPen(arc_pen)
        start_angle_16 = int(90 * 16)
        span_angle_16 = -int(max(6.0, orbit_ratio * 360.0) * 16)
        painter.drawArc(orbit_rect, start_angle_16, span_angle_16)

        # 轨道当前位置曜点
        ang = -math.pi / 2.0 + orbit_ratio * math.tau
        dot_x = center.x() + orbit_r * math.cos(ang)
        dot_y = center.y() + orbit_r * math.sin(ang)
        dot_r = max(1.5, radius * 0.16)

        glow = QRadialGradient(QPointF(dot_x, dot_y), dot_r * 2.4)
        glow.setColorAt(0.0, QColor(255, 216, 148, 235))
        glow.setColorAt(0.5, QColor(234, 188, 118, 110))
        glow.setColorAt(1.0, QColor(234, 188, 118, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QPointF(dot_x, dot_y), dot_r * 2.4, dot_r * 2.4)

        painter.setBrush(QColor(255, 238, 198))
        painter.drawEllipse(QPointF(dot_x, dot_y), dot_r * 0.85, dot_r * 0.85)

    # 2. 地球大气微光晕
    atmo = QRadialGradient(center, radius * 1.14)
    atmo.setColorAt(0.75, QColor(118, 198, 224, 38))
    atmo.setColorAt(1.0, QColor(118, 198, 224, 0))
    painter.setPen(Qt.NoPen)
    painter.setBrush(atmo)
    painter.drawEllipse(center, radius * 1.14, radius * 1.14)

    # 3. 地球球体裁剪与黄赤交角 (23.44°)
    painter.save()
    painter.translate(center)
    painter.rotate(23.44)

    earth_rect = QRectF(-radius, -radius, radius * 2, radius * 2)
    clip_path = QPainterPath()
    clip_path.addEllipse(earth_rect)
    painter.setClipPath(clip_path)

    # 海洋球面渐变
    ocean_grad = QRadialGradient(QPointF(-radius * 0.32, -radius * 0.32), radius * 1.45)
    ocean_grad.setColorAt(0.0, QColor(92, 178, 222))
    ocean_grad.setColorAt(0.55, ZEN_OCEAN_HI)
    ocean_grad.setColorAt(1.0, ZEN_OCEAN_LO)
    painter.setBrush(ocean_grad)
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(earth_rect)

    # 流动大陆剪影 (随 spin_phase 球面正弦投影平滑东移)
    continents = [
        # (经度偏移, 纬度比例 -1..1, 经度半宽, 纬度半高)
        (0.05, -0.22, 0.38, 0.24),   # 欧亚主陆
        (0.22, 0.18, 0.22, 0.26),    # 非洲
        (0.58, -0.18, 0.24, 0.25),   # 北美
        (0.66, 0.28, 0.17, 0.26),    # 南美
        (0.86, 0.34, 0.16, 0.13),    # 澳洲
    ]
    painter.setBrush(QColor(124, 198, 156, 205))
    for lon0, lat, w_lon, h_lat in continents:
        rel = ((lon0 + spin_phase) % 1.0) * math.tau - math.pi  # -pi .. pi
        # 仅绘制面向观察者半球 (-pi/2 .. pi/2)
        if abs(rel) < 1.72:
            proj_x = math.sin(rel) * radius * 0.92
            foreshorten = max(0.18, math.cos(rel * 0.9))
            proj_w = radius * w_lon * 1.55 * foreshorten
            proj_h = radius * h_lat * 1.35
            proj_y = lat * radius * 0.78
            painter.drawEllipse(QPointF(proj_x, proj_y), proj_w, proj_h)

    # 极地微白冰冠
    painter.setBrush(QColor(235, 248, 255, 130))
    painter.drawEllipse(QPointF(0, -radius * 0.92), radius * 0.52, radius * 0.16)
    painter.drawEllipse(QPointF(0, radius * 0.94), radius * 0.46, radius * 0.14)

    # 经纬禅意细丝线 (随自转缓动)
    meridian_pen = QPen(QColor(255, 255, 255, 36), max(0.7, radius * 0.05))
    painter.setPen(meridian_pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawLine(QPointF(-radius, 0), QPointF(radius, 0))  # 赤道
    for k in range(3):
        m_ang = ((spin_phase + k / 3.0) % 1.0) * math.pi - math.pi / 2.0
        mx = math.sin(m_ang) * radius
        if abs(mx) < radius * 0.96:
            m_rect = QRectF(-abs(mx), -radius, abs(mx) * 2.0, radius * 2.0)
            painter.drawEllipse(m_rect)

    # 昼夜晨昏线柔和阴影 (右侧夜半球柔化)
    night_grad = QLinearGradient(QPointF(-radius * 0.25, 0), QPointF(radius * 0.95, 0))
    night_grad.setColorAt(0.0, QColor(8, 14, 24, 0))
    night_grad.setColorAt(0.45, QColor(8, 14, 24, 45))
    night_grad.setColorAt(1.0, QColor(6, 10, 18, 175))
    painter.setPen(Qt.NoPen)
    painter.setBrush(night_grad)
    painter.drawRect(earth_rect)

    painter.restore()  # 结束球体裁剪

    # 球体边缘清透高光描边
    rim_pen = QPen(QColor(186, 230, 252, 95), max(0.8, radius * 0.07))
    painter.setPen(rim_pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawEllipse(center, radius, radius)

    painter.restore()


# ── 禅意展开浮窗 (点击任务栏地球挂件弹出/收起) ───────────────────────────────
class ZenPopupPanel(QWidget):
    def __init__(self, controller):
        super().__init__(
            None,
            Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint,
        )
        self.controller = controller
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.resize(356, 412)
        self.visual_phase = 0.0

    def show_near_widget(self, anchor_phys_rect: tuple[int, int, int, int]):
        screen = QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio() if screen else 1.0
        avail = screen.availableGeometry() if screen else QRectF(0, 0, 1600, 900)

        ax1, ay1, ax2, ay2 = anchor_phys_rect
        anchor_cx = (ax1 + ax2) / 2.0 / dpr
        anchor_top = ay1 / dpr
        anchor_bottom = ay2 / dpr

        w, h = self.width(), self.height()
        x = int(anchor_cx - w + 36)
        x = max(avail.left() + 8, min(x, avail.right() - w - 8))

        # 若任务栏在顶部，则在任务栏下方展开；若任务栏在底部，则在上方展开
        if anchor_top < avail.height() * 0.3:
            y = int(anchor_bottom + 8)
        else:
            y = int(anchor_top - h - 8)

        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.hide()

    def mousePressEvent(self, event):
        # 点击右上角收起区
        if event.position().x() > self.width() - 42 and event.position().y() < 42:
            self.hide()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        rect = QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)
        path = QPainterPath()
        path.addRoundedRect(rect, 18, 18)

        # 玄墨不透明底板（杜绝底层白色网页文字透出干扰禅意视觉）
        bg_grad = QLinearGradient(0, 0, 0, self.height())
        bg_grad.setColorAt(0.0, QColor(22, 25, 31, 255))
        bg_grad.setColorAt(1.0, QColor(14, 17, 22, 255))
        p.fillPath(path, bg_grad)

        # 细微宣纸白描边
        p.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
        p.drawPath(path)

        now_utc = datetime.now(timezone.utc)
        now_local = now_utc.astimezone()
        spin_mode = getattr(self.controller, "spin_mode", "local_solar")
        spin_r, orbit_r, total_rot = earth_progress(now_utc, spin_mode=spin_mode)
        term = current_solar_term(orbit_r)

        # 标题与节气状态
        title_font = QFont("Microsoft YaHei UI", 13, QFont.DemiBold)
        p.setFont(title_font)
        p.setPen(ZEN_TEXT_MAIN)
        p.drawText(QRectF(24, 20, 200, 26), Qt.AlignLeft | Qt.AlignVCenter, "地球此刻")

        badge_font = QFont("Microsoft YaHei UI", 8)
        p.setFont(badge_font)
        p.setPen(ZEN_AMBER)
        p.drawText(
            QRectF(24, 46, 260, 18),
            Qt.AlignLeft | Qt.AlignVCenter,
            f"天地不息 · 万物皆流   |   节律近「{term}」",
        )

        # 右上角极简关闭符
        p.setPen(QPen(ZEN_TEXT_DIM, 1.4))
        cx, cy = self.width() - 26, 28
        p.drawLine(QPointF(cx - 4.5, cy - 4.5), QPointF(cx + 4.5, cy + 4.5))
        p.drawLine(QPointF(cx + 4.5, cy - 4.5), QPointF(cx - 4.5, cy + 4.5))

        # 中央禅意日地运行罗盘 (Solar-Earth Astrolabe)
        arena_cx = self.width() / 2.0
        arena_cy = 156.0
        orbit_rx = 112.0
        orbit_ry = 64.0

        # 远星微尘
        p.setPen(Qt.NoPen)
        for sx, sy, sa in [(52, 92, 55), (302, 102, 45), (68, 212, 40), (294, 208, 65), (186, 82, 35)]:
            p.setBrush(QColor(210, 226, 245, sa))
            p.drawEllipse(QPointF(sx, sy), 1.2, 1.2)

        # 椭圆公转轨道与已行进弧段
        orbit_rect = QRectF(arena_cx - orbit_rx, arena_cy - orbit_ry, orbit_rx * 2, orbit_ry * 2)
        p.setPen(QPen(QColor(255, 255, 255, 24), 1.1, Qt.DotLine))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(orbit_rect)

        arc_pen = QPen(QColor(234, 188, 118, 175), 1.8)
        arc_pen.setCapStyle(Qt.RoundCap)
        p.setPen(arc_pen)
        p.drawArc(orbit_rect, 90 * 16, -int(max(4.0, orbit_r * 360.0) * 16))

        # 四季方位微刻度（外扩间距，防止动态地球经过时压字）
        season_font = QFont("Microsoft YaHei UI", 7)
        p.setFont(season_font)
        p.setPen(QColor(150, 158, 172, 115))
        p.drawText(QRectF(arena_cx - 22, arena_cy - orbit_ry - 22, 44, 14), Qt.AlignCenter, "春分 0°")
        p.drawText(QRectF(arena_cx + orbit_rx + 15, arena_cy - 7, 30, 14), Qt.AlignLeft | Qt.AlignVCenter, "夏至")
        p.drawText(QRectF(arena_cx - 22, arena_cy + orbit_ry + 9, 44, 14), Qt.AlignCenter, "秋分")
        p.drawText(QRectF(arena_cx - orbit_rx - 45, arena_cy - 7, 30, 14), Qt.AlignRight | Qt.AlignVCenter, "冬至")

        # 中心日曜 (Sun)
        sun_glow = QRadialGradient(QPointF(arena_cx, arena_cy), 28)
        sun_glow.setColorAt(0.0, QColor(255, 224, 156, 230))
        sun_glow.setColorAt(0.35, QColor(234, 188, 118, 115))
        sun_glow.setColorAt(1.0, QColor(234, 188, 118, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(sun_glow)
        p.drawEllipse(QPointF(arena_cx, arena_cy), 28, 28)
        p.setBrush(QColor(255, 236, 192))
        p.drawEllipse(QPointF(arena_cx, arena_cy), 7.5, 7.5)

        # 轨道上的动态地球
        ang = -math.pi / 2.0 + orbit_r * math.tau
        ex = arena_cx + orbit_rx * math.cos(ang)
        ey = arena_cy + orbit_ry * math.sin(ang)

        # 日地连线微光丝
        p.setPen(QPen(QColor(234, 188, 118, 38), 0.9))
        p.drawLine(QPointF(arena_cx, arena_cy), QPointF(ex, ey))

        draw_zen_earth(
            p,
            QPointF(ex, ey),
            radius=13.5,
            spin_phase=(spin_r + self.visual_phase) % 1.0,
            orbit_ratio=orbit_r,
            show_orbit_ring=False,
        )

        # 双指标极简进度条卡片 (自转 & 公转)
        spin_label = "自转 · 本地太阳日" if spin_mode != "utc_sidereal" else "自转 · UTC 恒星日"
        self._draw_metric_row(
            p,
            y=252,
            label=spin_label,
            sub=f"{spin_r * 360.0:05.1f}°  ·  约 465 m/s 赤道线速",
            pct=spin_r,
            accent=ZEN_CYAN,
        )
        self._draw_metric_row(
            p,
            y=310,
            label="公转 · 回归年",
            sub=f"{orbit_r * 360.0:05.1f}°  ·  约 29.78 km/s 绕日巡行",
            pct=orbit_r,
            accent=ZEN_AMBER,
        )

        # 底部禅意注脚 (弱化传统时钟，仅在底部淡雅备查，左右严格分区不重叠)
        foot_font = QFont("Microsoft YaHei UI", 7)
        p.setFont(foot_font)
        p.setPen(ZEN_TEXT_DIM)
        p.drawLine(QPointF(24, 368), QPointF(self.width() - 24, 368))
        p.drawText(
            QRectF(24, 376, 206, 22),
            Qt.AlignLeft | Qt.AlignVCenter,
            f"J2000 至今自转 {total_rot:,.1f} 圈",
        )
        p.drawText(
            QRectF(232, 376, self.width() - 256, 22),
            Qt.AlignRight | Qt.AlignVCenter,
            f"民用参考 {now_local:%H:%M}",
        )

    def _draw_metric_row(self, p: QPainter, y: float, label: str, sub: str, pct: float, accent: QColor):
        x = 24.0
        w = self.width() - 48.0

        lbl_font = QFont("Microsoft YaHei UI", 9, QFont.Medium)
        p.setFont(lbl_font)
        p.setPen(ZEN_TEXT_MAIN)
        p.drawText(QRectF(x, y, 130, 20), Qt.AlignLeft | Qt.AlignVCenter, label)

        val_font = QFont("Cascadia Mono", 11, QFont.DemiBold)
        if not val_font.exactMatch():
            val_font = QFont("Consolas", 11, QFont.DemiBold)
        p.setFont(val_font)
        p.setPen(accent)
        p.drawText(QRectF(x + w - 110, y - 1, 110, 22), Qt.AlignRight | Qt.AlignVCenter, f"{pct * 100.0:06.3f}%")

        sub_font = QFont("Microsoft YaHei UI", 7)
        p.setFont(sub_font)
        p.setPen(ZEN_TEXT_SUB)
        p.drawText(QRectF(x, y + 19, w, 16), Qt.AlignLeft | Qt.AlignVCenter, sub)

        # 无边框禅意细轨进度条
        bar_y = y + 39.0
        bar_h = 3.2
        track_path = QPainterPath()
        track_path.addRoundedRect(QRectF(x, bar_y, w, bar_h), 1.6, 1.6)
        p.fillPath(track_path, QColor(255, 255, 255, 22))

        fill_w = max(4.0, w * pct)
        fill_path = QPainterPath()
        fill_path.addRoundedRect(QRectF(x, bar_y, fill_w, bar_h), 1.6, 1.6)
        p.fillPath(fill_path, accent)


# ── 任务栏时钟槽位地球运动挂件 (核心界面：直接嵌入系统时钟区域) ──────────────
class TaskbarEarthClockWidget(QWidget):
    """
    直接锚定在 Windows 任务栏右侧原系统时钟位置的置顶无边框组件：
    - 在【替代系统时钟模式】下，自动将系统原生时间设为隐藏，并将系统右侧腾出的时钟槽位接管为地球运动画面 + 自转/公转百分比。
    - 支持紧凑槽位模式（完美装入系统时钟预留宽度，零遮挡铃铛/电池图标）与宽屏禅意模式。
    """

    def __init__(self):
        super().__init__(
            None,
            Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)

        self.win32 = Win32TaskbarHelper()
        if getattr(sys, "frozen", False):
            app_dir = Path(sys.executable).resolve().parent
        else:
            app_dir = Path(__file__).resolve().parent
        self.config_path = app_dir / "earth_motion_config.json"

        # 记录启动前用户的原始系统时钟状态，以便随时一键恢复或退出还原
        orig_clock, orig_sec = get_system_clock_state()
        self.saved_orig_clock = orig_clock
        self.saved_orig_sec = orig_sec

        cfg = self._load_config()
        self.replace_clock_mode: bool = cfg.get("replace_clock_mode", True)
        # "clock_slot"：原位占据最右侧原生时钟槽；"tray_left"：停靠托盘左缘；"custom"：用户在任务栏/托盘内自由拖拽的位置
        self.layout_style: str = cfg.get("layout_style", "clock_slot")
        self.custom_x_ratio: float | None = cfg.get("custom_x_ratio", None)
        self.custom_compact: bool = cfg.get("custom_compact", True)
        self.lock_position: bool = cfg.get("lock_position", False)
        self.restore_on_exit: bool = cfg.get("restore_on_exit", False)
        # 自转口径："local_solar" 本地太阳日（默认，本地 00:00 起点，24h=86400s） / "utc_sidereal" UTC 恒星日
        self.spin_mode: str = cfg.get("spin_mode", "local_solar")
        if self.spin_mode not in ("local_solar", "utc_sidereal"):
            self.spin_mode = "local_solar"

        # 鼠标按住左右拖拽状态
        self._drag_pressed = False
        self._is_dragging = False
        self._drag_start_cursor = (0, 0)
        self._drag_offset_x = 0

        self.hovered = False
        self.visual_spin_phase = 0.0
        self.last_phys_rect = (0, 0, 92, 56)
        self.dark_taskbar = is_system_dark_taskbar()

        # 应用系统时钟隐藏以彻底替代时间显示
        if self.replace_clock_mode:
            self._apply_clock_replacement(True)

        self.popup = ZenPopupPanel(self)
        self._init_context_menu()
        self._init_tray_icon()

        # 鼠标按住左右拖拽全局轮询定时器 (16ms ~ 60FPS，确保即使鼠标快速移出无边框小窗口范围也能丝滑跟手不中断！)
        self.drag_timer = QTimer(self)
        self.drag_timer.setInterval(16)
        self.drag_timer.timeout.connect(self._poll_drag_move)

        # 动画帧定时器 (20 FPS，平滑展示地球自转大陆流转与轨道呼吸感，CPU 占用 <0.3%)
        self.anim_timer = QTimer(self)
        self.anim_timer.timeout.connect(self._on_animate)
        self.anim_timer.start(50)

        # 任务栏位置与全屏状态巡检定时器
        self.pos_timer = QTimer(self)
        self.pos_timer.timeout.connect(self.sync_with_taskbar)
        self.pos_timer.start(600)

        # 托盘动态图标与悬停提示更新定时器
        self.tray_timer = QTimer(self)
        self.tray_timer.timeout.connect(self._update_tray_status)
        self.tray_timer.start(1000)

        self.show()
        self.sync_with_taskbar()
        self._update_tray_status()

    def _load_config(self) -> dict:
        try:
            if self.config_path.exists():
                return json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}

    def _save_config(self):
        try:
            data = {
                "replace_clock_mode": self.replace_clock_mode,
                "layout_style": self.layout_style,
                "custom_x_ratio": self.custom_x_ratio,
                "custom_compact": self.custom_compact,
                "lock_position": self.lock_position,
                "restore_on_exit": self.restore_on_exit,
                "spin_mode": self.spin_mode,
            }
            self.config_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _apply_clock_replacement(self, replace: bool):
        self.replace_clock_mode = replace
        if hasattr(self, "act_replace"):
            self.act_replace.setChecked(replace)
        if replace:
            if self.layout_style == "clock_slot":
                # 开启系统秒级时钟槽位（让 Windows 11 自动把电池/音量向左推开留出 90px 原生时钟专属槽位），
                # 随后由本挂件以任务栏同色无边框层 100% 严丝合缝接管该槽位
                set_system_clock_state(1, 1, helper=self.win32)
            else:
                # 自由拖动位置或托盘左缘模式下，直接彻底关闭原生时钟显示，避免原时钟位留下多余文字
                set_system_clock_state(0, 0, helper=self.win32)
        else:
            # 恢复系统原生时钟显示
            set_system_clock_state(1, self.saved_orig_sec, helper=self.win32)
        self._save_config()
        QTimer.singleShot(350, self.sync_with_taskbar)

    def _init_context_menu(self):
        self.menu = QMenu()
        self.menu.setStyleSheet(
            """
            QMenu {
                background-color: #181B20;
                color: #ECEEF2;
                border: 1px solid #2C313A;
                border-radius: 8px;
                padding: 6px 4px;
                font-family: "Microsoft YaHei UI";
                font-size: 9pt;
            }
            QMenu::item {
                padding: 6px 22px 6px 14px;
                border-radius: 5px;
            }
            QMenu::item:selected {
                background-color: #28303D;
                color: #FFFFFF;
            }
            QMenu::separator {
                height: 1px;
                background: #2A2F38;
                margin: 5px 10px;
            }
            """
        )

        act_open = QAction("展开「地球此刻」禅意星盘", self)
        act_open.triggered.connect(self.toggle_popup)
        self.menu.addAction(act_open)

        self.menu.addSeparator()

        self.act_replace = QAction("彻底替代系统时间显示（隐藏原生时钟）", self)
        self.act_replace.setCheckable(True)
        self.act_replace.setChecked(self.replace_clock_mode)
        self.act_replace.triggered.connect(self._apply_clock_replacement)
        self.menu.addAction(self.act_replace)

        style_group = QActionGroup(self)
        self.act_slot = QAction("原位接管最右侧系统时钟槽（默认磁吸位）", self)
        self.act_slot.setCheckable(True)
        self.act_slot.setChecked(self.layout_style == "clock_slot")
        self.act_slot.triggered.connect(lambda: self._set_layout_style("clock_slot"))
        style_group.addAction(self.act_slot)
        self.menu.addAction(self.act_slot)

        self.act_wide = QAction("停靠系统托盘左缘（舒展节气横幅）", self)
        self.act_wide.setCheckable(True)
        self.act_wide.setChecked(self.layout_style == "tray_left")
        self.act_wide.triggered.connect(lambda: self._set_layout_style("tray_left"))
        style_group.addAction(self.act_wide)
        self.menu.addAction(self.act_wide)

        self.act_custom = QAction("自由位置（按住左键左右拖动任意摆放）", self)
        self.act_custom.setCheckable(True)
        self.act_custom.setChecked(self.layout_style == "custom")
        self.act_custom.triggered.connect(self._enable_free_custom_position)
        style_group.addAction(self.act_custom)
        self.menu.addAction(self.act_custom)

        self.act_compact_toggle = QAction("自由位置下使用紧凑外观（否则显示舒展节气横幅）", self)
        self.act_compact_toggle.setCheckable(True)
        self.act_compact_toggle.setChecked(self.custom_compact)
        self.act_compact_toggle.triggered.connect(self._toggle_custom_compact)
        self.menu.addAction(self.act_compact_toggle)

        self.act_lock = QAction("锁定当前任务栏位置（防止误触拖动）", self)
        self.act_lock.setCheckable(True)
        self.act_lock.setChecked(self.lock_position)
        self.act_lock.triggered.connect(self._toggle_lock_position)
        self.menu.addAction(self.act_lock)

        self.menu.addSeparator()

        spin_group = QActionGroup(self)
        self.act_spin_local = QAction("自转口径：本地时间太阳日（本地 00:00 起点 · 24h，默认）", self)
        self.act_spin_local.setCheckable(True)
        self.act_spin_local.setChecked(self.spin_mode == "local_solar")
        self.act_spin_local.triggered.connect(lambda: self._set_spin_mode("local_solar"))
        spin_group.addAction(self.act_spin_local)
        self.menu.addAction(self.act_spin_local)

        self.act_spin_utc = QAction("自转口径：UTC 恒星日（UTC 00:00 起点 · 23h56m04s）", self)
        self.act_spin_utc.setCheckable(True)
        self.act_spin_utc.setChecked(self.spin_mode == "utc_sidereal")
        self.act_spin_utc.triggered.connect(lambda: self._set_spin_mode("utc_sidereal"))
        spin_group.addAction(self.act_spin_utc)
        self.menu.addAction(self.act_spin_utc)

        self.menu.addSeparator()

        self.act_restore_exit = QAction("退出程序时恢复系统时间显示", self)
        self.act_restore_exit.setCheckable(True)
        self.act_restore_exit.setChecked(self.restore_on_exit)
        self.act_restore_exit.triggered.connect(self._toggle_restore_on_exit)
        self.menu.addAction(self.act_restore_exit)

        act_restore_now = QAction("立即恢复系统原生时钟并退出", self)
        act_restore_now.triggered.connect(lambda: self.quit_app(force_restore_clock=True))
        self.menu.addAction(act_restore_now)

        act_quit = QAction("退出「地球此刻」", self)
        act_quit.triggered.connect(lambda: self.quit_app(force_restore_clock=False))
        self.menu.addAction(act_quit)

    def _sync_menu_checks(self):
        self.act_slot.setChecked(self.layout_style == "clock_slot")
        self.act_wide.setChecked(self.layout_style == "tray_left")
        self.act_custom.setChecked(self.layout_style == "custom")
        self.act_compact_toggle.setChecked(self.custom_compact)
        self.act_lock.setChecked(self.lock_position)
        self.act_spin_local.setChecked(self.spin_mode == "local_solar")
        self.act_spin_utc.setChecked(self.spin_mode == "utc_sidereal")

    def _set_spin_mode(self, mode: str):
        if mode not in ("local_solar", "utc_sidereal"):
            return
        self.spin_mode = mode
        self._sync_menu_checks()
        self._save_config()
        self._update_tray_status()
        self.update()
        if self.popup.isVisible():
            self.popup.update()

    def _set_layout_style(self, style: str):
        self.layout_style = style
        self._sync_menu_checks()
        self._apply_clock_replacement(self.replace_clock_mode)
        self.update()

    def _enable_free_custom_position(self):
        if self.custom_x_ratio is None:
            geo = self.win32.get_taskbar_geometry()
            if geo:
                tb_l, _, tb_r, _ = geo["taskbar_rect"]
                tb_w = max(1, tb_r - tb_l)
                self.custom_x_ratio = max(0.0, min(1.0, (self.last_phys_rect[0] - tb_l) / tb_w))
            else:
                self.custom_x_ratio = 0.85
        self._set_layout_style("custom")

    def _toggle_custom_compact(self, checked: bool):
        self.custom_compact = checked
        self._save_config()
        self.sync_with_taskbar()
        self.update()

    def _toggle_lock_position(self, checked: bool):
        self.lock_position = checked
        self._save_config()
        self.setCursor(Qt.ArrowCursor if checked else Qt.OpenHandCursor)

    def _toggle_restore_on_exit(self, checked: bool):
        self.restore_on_exit = checked
        self._save_config()

    def _init_tray_icon(self):
        self.tray = QSystemTrayIcon(self)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.setIcon(self._render_tray_qicon(0.0, 0.0))
        self.tray.show()

    def _render_tray_qicon(self, spin_phase: float, orbit_ratio: float) -> QIcon:
        pm = QPixmap(64, 64)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        draw_zen_earth(p, QPointF(32, 32), 21.5, spin_phase, orbit_ratio, show_orbit_ring=True)
        p.end()
        return QIcon(pm)

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.toggle_popup()

    def _is_compact_appearance(self) -> bool:
        if self.layout_style == "clock_slot":
            return True
        if self.layout_style == "tray_left":
            return False
        return self.custom_compact

    def _target_phys_size(self, tb_h: int, dpr: float) -> tuple[int, int]:
        phys_h = max(32, tb_h - 2)
        if self._is_compact_appearance():
            phys_w = int(round(54.5 * dpr))
        else:
            phys_w = int(round(128.0 * dpr))
        return phys_w, phys_h

    def sync_with_taskbar(self):
        """将地球运动挂件精确锚定到任务栏目标位置（支持自由拖拽自定义位置、顶部/底部任务栏及任意 DPI）."""
        if self._is_dragging:
            return

        self.dark_taskbar = is_system_dark_taskbar()
        geo = self.win32.get_taskbar_geometry()
        if not geo:
            return

        if geo["fullscreen"]:
            if self.isVisible():
                self.hide()
            return
        elif not self.isVisible():
            self.show()

        tb_left, tb_top, tb_right, tb_bottom = geo["taskbar_rect"]
        tb_w = max(200, tb_right - tb_left)
        tb_h = max(36, tb_bottom - tb_top)
        notify_rect = geo["notify_rect"]

        screen = QGuiApplication.primaryScreen()
        dpr = screen.devicePixelRatio() if screen else 1.75
        phys_w, phys_h = self._target_phys_size(tb_h, dpr)
        phys_y = tb_top

        if self.layout_style == "custom" and self.custom_x_ratio is not None:
            raw_x = tb_left + int(round(self.custom_x_ratio * tb_w))
            max_x = tb_right - phys_w - int(round(12 * dpr))  # 右侧仅避开最右端“显示桌面”窄缝
            phys_x = max(tb_left + 4, min(raw_x, max_x))
        elif self.layout_style == "clock_slot" and self.replace_clock_mode:
            # 原位接管最右侧原生时钟专属槽位（电池右侧 ↔ 通知铃铛左侧）
            right_reserved = int(round(31.0 * dpr))
            phys_x = tb_right - right_reserved - phys_w
        else:
            # 舒展禅意横幅，停靠在系统托盘左缘空白区
            if notify_rect and notify_rect[0] > tb_left + phys_w:
                phys_x = notify_rect[0] - phys_w - int(round(4 * dpr))
            else:
                phys_x = tb_right - phys_w - int(round(60 * dpr))

        self.last_phys_rect = (phys_x, phys_y, phys_x + phys_w, phys_y + phys_h)
        self.win32.move_topmost_physical(int(self.winId()), phys_x, phys_y, phys_w, phys_h)

    def _on_animate(self):
        # 地球在恒星日内真实自转极慢，叠加柔和的禅意流转角速度（每 9 秒自转一圈视觉示意），让运动生生不息清晰可见
        self.visual_spin_phase = (self.visual_spin_phase + 0.0055) % 1.0
        self.update()
        if self.popup.isVisible():
            self.popup.visual_phase = self.visual_spin_phase
            self.popup.update()

    def _update_tray_status(self):
        now_utc = datetime.now(timezone.utc)
        spin_r, orbit_r, _ = earth_progress(now_utc, spin_mode=self.spin_mode)
        term = current_solar_term(orbit_r)
        mode_tag = "本地太阳日" if self.spin_mode == "local_solar" else "UTC 恒星日"
        self.tray.setIcon(self._render_tray_qicon((spin_r + self.visual_spin_phase) % 1.0, orbit_r))
        self.tray.setToolTip(
            f"地球此刻 · 节律近{term}\n自转（{mode_tag}） {spin_r * 100:.2f}%  |  公转 {orbit_r * 100:.2f}%"
        )

    def toggle_popup(self):
        if self.popup.isVisible():
            self.popup.hide()
        else:
            self.popup.visual_phase = self.visual_spin_phase
            self.popup.show_near_widget(self.last_phys_rect)

    def enterEvent(self, event):
        self.hovered = True
        self.setCursor(Qt.ArrowCursor if self.lock_position else Qt.OpenHandCursor)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.hovered = False
        if not self._is_dragging:
            self.unsetCursor()
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            cx, cy = self.win32.get_cursor_pos()
            self._drag_pressed = True
            self._is_dragging = False
            self._drag_start_cursor = (cx, cy)
            self._drag_offset_x = cx - self.last_phys_rect[0]
            if not self.lock_position:
                self.drag_timer.start()
        elif event.button() == Qt.RightButton:
            self._sync_menu_checks()
            self.menu.popup(QCursor.pos())

    def _poll_drag_move(self):
        if not self._drag_pressed:
            self.drag_timer.stop()
            return

        # 若物理左键已松开，立即结算收尾（无论此时光标是否在挂件内部）
        if not self.win32.is_left_button_down():
            self.drag_timer.stop()
            self._finish_left_press_or_drag()
            return

        if self.lock_position:
            return

        cx, cy = self.win32.get_cursor_pos()
        dx = cx - self._drag_start_cursor[0]
        if not self._is_dragging and abs(dx) >= 5:
            self._is_dragging = True
            self.setCursor(Qt.ClosedHandCursor)
            if self.popup.isVisible():
                self.popup.hide()
            self.update()

        if self._is_dragging:
            geo = self.win32.get_taskbar_geometry()
            if geo:
                tb_left, tb_top, tb_right, tb_bottom = geo["taskbar_rect"]
                tb_w = max(200, tb_right - tb_left)
                tb_h = max(36, tb_bottom - tb_top)
                screen = QGuiApplication.primaryScreen()
                dpr = screen.devicePixelRatio() if screen else 1.75
                phys_w, phys_h = self._target_phys_size(tb_h, dpr)

                max_x = tb_right - phys_w - int(round(12 * dpr))
                new_x = max(tb_left + 4, min(cx - self._drag_offset_x, max_x))
                phys_y = tb_top
                self.last_phys_rect = (new_x, phys_y, new_x + phys_w, phys_y + phys_h)
                self.win32.move_topmost_physical(int(self.winId()), new_x, phys_y, phys_w, phys_h)
                self.custom_x_ratio = (new_x - tb_left) / tb_w

    def _finish_left_press_or_drag(self):
        if not self._drag_pressed:
            return
        was_dragging = self._is_dragging
        self._drag_pressed = False
        self._is_dragging = False
        self.setCursor(Qt.ArrowCursor if self.lock_position else Qt.OpenHandCursor)

        if was_dragging:
            # 检查是否拖回了最右侧原系统时钟槽附近（智能磁吸范围 ~21 物理 px）
            geo = self.win32.get_taskbar_geometry()
            snapped_to_clock = False
            if geo and self.replace_clock_mode:
                tb_left, _, tb_right, _ = geo["taskbar_rect"]
                screen = QGuiApplication.primaryScreen()
                dpr = screen.devicePixelRatio() if screen else 1.75
                slot_x = tb_right - int(round(31.0 * dpr)) - (self.last_phys_rect[2] - self.last_phys_rect[0])
                if abs(self.last_phys_rect[0] - slot_x) <= int(round(12 * dpr)):
                    snapped_to_clock = True

            if snapped_to_clock:
                self.layout_style = "clock_slot"
                self._apply_clock_replacement(self.replace_clock_mode)
            else:
                # 用户自由摆放到托盘/任务栏任意新位置：隐藏右侧系统原生时钟以免露出数字，并持久化保存位置
                self.layout_style = "custom"
                if self.replace_clock_mode:
                    set_system_clock_state(0, 0, helper=self.win32)
                self._save_config()
                self.sync_with_taskbar()
            self._sync_menu_checks()
            self.update()
        else:
            # 轻点未拖动 → 展开/收起禅意星盘
            self.toggle_popup()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._drag_pressed:
            self.drag_timer.stop()
            self._finish_left_press_or_drag()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        w, h = float(self.width()), float(self.height())
        now_utc = datetime.now(timezone.utc)
        spin_r, orbit_r, _ = earth_progress(now_utc, spin_mode=self.spin_mode)

        is_compact_slot = self._is_compact_appearance()

        # 原位接管时钟槽或拖动中/托盘区内填充与系统任务栏完全一致的底色（#1C1C1C / #F3F3F3），干净利落不透底字
        if (self.layout_style in ("clock_slot", "custom")) and self.replace_clock_mode:
            tb_bg = ZEN_TASKBAR_DARK if self.dark_taskbar else ZEN_TASKBAR_LIGHT
            p.fillRect(QRectF(0, 0, w, h), tb_bg)

        # 任务栏悬停或拖拽微高亮胶囊（拖拽时呈现琥珀金细描边反馈）
        pill_rect = QRectF(1.0, 2.5, w - 2.0, h - 5.0)
        pill_path = QPainterPath()
        pill_path.addRoundedRect(pill_rect, 5.0, 5.0)

        if self._is_dragging:
            drag_col = QColor(234, 188, 118, 34) if self.dark_taskbar else QColor(234, 188, 118, 28)
            p.fillPath(pill_path, drag_col)
            p.setPen(QPen(QColor(234, 188, 118, 165), 1.0))
            p.drawPath(pill_path)
        elif self.hovered or self.popup.isVisible():
            hover_col = QColor(255, 255, 255, 24) if self.dark_taskbar else QColor(0, 0, 0, 16)
            p.fillPath(pill_path, hover_col)
            p.setPen(QPen(QColor(255, 255, 255, 26) if self.dark_taskbar else QColor(0, 0, 0, 18), 0.8))
            p.drawPath(pill_path)

        # 左侧：动态禅意地球 + 外层公转轨道金弧（留足边距防裁剪）
        earth_cy = h / 2.0
        earth_r = 6.9 if is_compact_slot else min(h * 0.27, 8.6)
        earth_cx = 11.4 if is_compact_slot else 16.5

        draw_zen_earth(
            p,
            QPointF(earth_cx, earth_cy),
            radius=earth_r,
            spin_phase=(spin_r + self.visual_spin_phase) % 1.0,
            orbit_ratio=orbit_r,
            show_orbit_ring=True,
        )

        # 右侧：极简双行自转 / 公转状态排版（彻底替代传统 HH:MM 与 YYYY/MM/DD 两行结构！）
        txt_main = QColor(238, 241, 246) if self.dark_taskbar else QColor(28, 32, 38)
        txt_sub = QColor(172, 182, 196) if self.dark_taskbar else QColor(86, 94, 106)

        if is_compact_slot:
            # 紧凑 54.5 逻辑像素槽位：左侧地球 (0..21px)，右侧两行精致百分比 + 天青/琥珀呼吸圆点，完整展示不裁切
            dot_x = 23.0
            text_x = 26.0
            avail_w = w - text_x - 1.5

            num_font = QFont("Segoe UI Variable Small", 7, QFont.DemiBold)
            if not num_font.exactMatch():
                num_font = QFont("Segoe UI", 7, QFont.DemiBold)
            num_font.setPixelSize(9)

            row1_y = 3.5
            row_h = (h - 7.0) / 2.0

            # 第一行：天青圆点 + 自转百分比
            p.setPen(Qt.NoPen)
            p.setBrush(ZEN_CYAN)
            p.drawEllipse(QPointF(dot_x, row1_y + row_h / 2.0), 1.5, 1.5)

            p.setFont(num_font)
            p.setPen(txt_main)
            p.drawText(
                QRectF(text_x, row1_y, avail_w, row_h),
                Qt.AlignLeft | Qt.AlignVCenter,
                f"{spin_r * 100.0:04.1f}%",
            )

            # 第二行：琥珀圆点 + 公转百分比
            row2_y = row1_y + row_h - 0.5
            p.setPen(Qt.NoPen)
            p.setBrush(ZEN_AMBER)
            p.drawEllipse(QPointF(dot_x, row2_y + row_h / 2.0), 1.5, 1.5)

            p.setFont(num_font)
            p.setPen(txt_sub)
            p.drawText(
                QRectF(text_x, row2_y, avail_w, row_h),
                Qt.AlignLeft | Qt.AlignVCenter,
                f"{orbit_r * 100.0:04.1f}%",
            )
        else:
            # 舒展横幅模式（停靠在系统托盘左侧空白区，含“自/公”汉字与节气微印章）
            text_x = 31.5
            avail_w = w - text_x - 5.0

            num_font = QFont("Cascadia Mono", 8, QFont.DemiBold)
            if not num_font.exactMatch():
                num_font = QFont("Consolas", 8, QFont.DemiBold)
            tag_font = QFont("Microsoft YaHei UI", 7)

            row1_y = 3.5
            row_h = (h - 7.0) / 2.0

            p.setFont(tag_font)
            p.setPen(ZEN_CYAN)
            p.drawText(QRectF(text_x, row1_y, 14, row_h), Qt.AlignLeft | Qt.AlignVCenter, "自")

            p.setFont(num_font)
            p.setPen(txt_main)
            p.drawText(
                QRectF(text_x + 13, row1_y, avail_w - 13, row_h),
                Qt.AlignLeft | Qt.AlignVCenter,
                f"{spin_r * 100.0:05.2f}%",
            )

            row2_y = row1_y + row_h - 0.5
            p.setFont(tag_font)
            p.setPen(ZEN_AMBER)
            p.drawText(QRectF(text_x, row2_y, 14, row_h), Qt.AlignLeft | Qt.AlignVCenter, "公")

            p.setFont(num_font)
            p.setPen(txt_sub)
            p.drawText(
                QRectF(text_x + 13, row2_y, avail_w - 13, row_h),
                Qt.AlignLeft | Qt.AlignVCenter,
                f"{orbit_r * 100.0:05.2f}%",
            )

            if avail_w > 78:
                term = current_solar_term(orbit_r)
                seal_rect = QRectF(w - 28.0, (h - 15.0) / 2.0, 22.0, 15.0)
                seal_path = QPainterPath()
                seal_path.addRoundedRect(seal_rect, 3.5, 3.5)
                p.fillPath(seal_path, QColor(234, 188, 118, 28))
                p.setPen(QPen(QColor(234, 188, 118, 90), 0.7))
                p.drawPath(seal_path)

                seal_font = QFont("Microsoft YaHei UI", 6, QFont.Medium)
                p.setFont(seal_font)
                p.setPen(ZEN_AMBER)
                p.drawText(seal_rect, Qt.AlignCenter, term)

    def quit_app(self, force_restore_clock: bool = False):
        if force_restore_clock or self.restore_on_exit:
            set_system_clock_state(1, self.saved_orig_sec, helper=self.win32)
        self.anim_timer.stop()
        self.pos_timer.stop()
        self.tray_timer.stop()
        self.popup.close()
        self.tray.hide()
        self.close()
        QApplication.quit()


def acquire_single_instance():
    """防止重复启动多个挂件重叠."""
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.wintypes.BOOL, ctypes.wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = ctypes.wintypes.HANDLE
    kernel32.GetLastError.restype = ctypes.wintypes.DWORD
    mutex = kernel32.CreateMutexW(None, False, "Local\\EarthMotionZenTaskbarMutex_v2")
    ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        return None
    return mutex


def main():
    if sys.platform != "win32":
        raise SystemExit("此工具仅支持 Windows 系统。")

    mutex = acquire_single_instance()
    if not mutex:
        return

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("地球此刻")

    widget = TaskbarEarthClockWidget()
    # 保持引用直到事件循环结束
    app._earth_widget = widget
    app._instance_mutex = mutex
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
