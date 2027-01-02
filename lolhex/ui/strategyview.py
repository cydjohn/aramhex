"""主窗口「海克斯选择」页里的具体建议：为什么、什么时候改选、代价、后续目标，以及已选海克斯和敌方阵容。

只在装了策略模块（strategy.py）时显示。主窗口每秒刷新一次，这里内容没变就不动控件：
不重建按钮，不打断正在输入的搜索框。
"""

from __future__ import annotations

from html import escape

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from ..strategy import MAX_ENEMIES
from . import theme
from .herosearch import hero_completer

SLOTS = ("Q", "W", "E", "R")


class FlowLayout(QLayout):
    """一行放不下就换行。"""

    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for it in self._items:
            size = size.expandedTo(it.minimumSize())
        return size

    def _arrange(self, rect, move):
        x, y, line = rect.x(), rect.y(), 0
        for it in self._items:
            hint = it.sizeHint()
            if line and x + hint.width() > rect.right() + 1:
                x, y, line = rect.x(), y + line + self.spacing(), 0
            if move:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self.spacing()
            line = max(line, hint.height())
        return y + line - rect.y()


def _slot_button(text: str) -> QPushButton:
    b = theme.mark(QPushButton(text), slot=True)
    b.setCheckable(True)
    return b


class Chips(QWidget):
    """一排可换行的按钮；内容（key）变了才重建。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("page")
        self._flow = FlowLayout(self)
        self._key = None
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def fill(self, key, build) -> None:
        if key == self._key:
            return
        self._key = key
        while (it := self._flow.takeAt(0)) is not None:
            it.widget().hide()
            it.widget().deleteLater()
        for w in build():
            self._flow.addWidget(w)
        self.updateGeometry()


class SlotRow(QWidget):
    """卡片里的「强化哪个技能」：识别不到，由玩家照卡面点。"""

    def __init__(self, on_pick):
        super().__init__()
        self.setObjectName("page")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addWidget(theme.mark(QLabel("卡面写的是哪个技能？"), muted=True))
        row = QHBoxLayout()
        row.setSpacing(4)
        self.buttons = {}
        for s in SLOTS:
            b = self.buttons[s] = _slot_button(s)
            b.clicked.connect(lambda on, s=s: self._aid and on_pick(self._aid, s if on else None))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self._aid = None
        self.hide()

    def show_for(self, slot: dict | None) -> None:
        on = bool(slot and slot.get("dynamic"))
        self._aid = slot["augment_id"] if on else None
        if on:
            for s, b in self.buttons.items():
                b.setChecked(s == slot.get("bound_slot"))
        self.setVisible(on)


class StrategyPanel(QWidget):
    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self.setObjectName("page")
        self._names: dict[str, str] = {}
        self._enemies: list[str] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        # 首选下面那句理由由主窗口放在三张卡上方
        self.reason = QLabel()
        self.reason.setWordWrap(True)
        self.reason.hide()

        self.details = QWidget()
        self.details.setObjectName("page")
        grid = QGridLayout(self.details)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        self.rows = {}
        for i, title in enumerate(("别拿", "什么时候改选", "代价", "后续目标")):
            head = theme.mark(QLabel(title), muted=True)
            text = QLabel()
            text.setWordWrap(True)
            text.setTextFormat(Qt.RichText)
            grid.addWidget(head, i, 0, Qt.AlignTop)
            grid.addWidget(text, i, 1)
            self.rows[title] = (head, text)
        lay.addWidget(self.details)

        self.offer_title, self.offer = QLabel("<b>这一轮拿了哪张？</b>"), Chips()
        self.picks_title, self.picks = QLabel("<b>已选海克斯</b>（点一下删掉）"), Chips()
        self.enemy_title, self.enemies = QLabel("<b>敌方阵容</b>（手动选，可不填；点一下删掉）"), Chips()
        for title, chips in ((self.offer_title, self.offer), (self.picks_title, self.picks),
                             (self.enemy_title, self.enemies)):
            box = QVBoxLayout()
            box.setSpacing(5)
            box.addWidget(title)
            box.addWidget(chips)
            lay.addLayout(box)
        self.search = QLineEdit()
        self.search.setPlaceholderText("添加敌方英雄")
        self.search.setMaximumWidth(260)
        self.search.returnPressed.connect(self._enter)
        box.addWidget(self.search)

        self.unknown = theme.mark(QLabel(), muted=True)
        self.unknown.setWordWrap(True)
        lay.addWidget(self.unknown)

    # ---------- 敌方阵容 ----------

    def _ensure_completer(self) -> None:
        if self._names or not self.engine.store.heroes:
            return
        comp, self._names = hero_completer(self.engine.store, self)
        comp.popup().setObjectName("heroPopup")
        comp.activated.connect(self._add)
        self.search.setCompleter(comp)

    def _enter(self) -> None:
        text = self.search.text().strip()
        if text:
            self._add(text)

    def _add(self, text: str) -> None:
        hid = self._names.get(text) or self.engine.store.resolve_hero(text)
        if not hid:
            return  # 认不出就留着文字让玩家改
        self.engine.set_enemies([*self._enemies, hid])
        # 补全器选中后还会把那行字填回输入框，等它填完再清
        QTimer.singleShot(0, self.search.clear)
        self.update_from(self.engine.snapshot())

    # ---------- 刷新 ----------

    def _act(self, fn, *args):
        """点一下就生效，不等下一次定时刷新。"""
        def run(*_):
            fn(*args)
            self.update_from(self.engine.snapshot())
        return run

    def update_from(self, snap: dict) -> None:
        ready = bool(snap.get("strategy_ready"))
        self.setVisible(ready)
        if not ready:
            self.reason.hide()
            return
        self._ensure_completer()
        offer = snap.get("offer") or {}
        waiting = any(offer.get("pending_columns") or ())
        ev = snap.get("evaluation") if not waiting else None  # 换牌待确认时旧理由不能留着
        self._render_advice(ev if ev and ev.get("strategy") else None)
        self._render_offer(snap.get("last_offer"), snap.get("picks") or [], waiting)
        self._render_picks(snap.get("picks") or [])
        self._render_enemies(snap.get("enemies") or [])

    def _render_advice(self, ev) -> None:
        best = ev["slots"][ev["best_index"]] if ev and ev.get("best_index") is not None else None
        reason = (best or {}).get("reason") or ""
        self.reason.setText(escape(reason))
        self.reason.setVisible(bool(reason))
        s = (ev or {}).get("strategy") or {}

        def named(rows, key):
            return [f"{escape(r.get('name') or '')}：{escape(r[key])}" for r in rows if r.get(key)]
        slots = ev["slots"] if ev else []
        conflict = [r for r in slots if r.get("verdict") == "conflict"]
        # 首选的代价放最前
        costs = sorted((r for r in slots if r.get("verdict") != "conflict"), key=lambda r: r is not best)
        later = []
        if s.get("next_items"):
            later.append("装备先看" + "、".join(s["next_items"]))
        if s.get("next_augments"):
            later.append("海克斯留意" + "、".join(s["next_augments"]))
        if s.get("avoid"):
            later.append("避开" + "、".join(s["avoid"]))
        content = {"别拿": named(conflict, "reason"), "什么时候改选": [escape(x) for x in s.get("switch_if") or ()],
                   "代价": named(costs, "cost"), "后续目标": [escape("；".join(later) + "。")] if later else []}
        for title, (head, text) in self.rows.items():
            lines = content[title]
            text.setText("<br>".join(f"<span style='color:{theme.BAD}'>{x}</span>" if title == "别拿" else x
                                     for x in lines))
            head.setVisible(bool(lines))
            text.setVisible(bool(lines))
        self.details.setVisible(any(content.values()))
        notes = []
        if s.get("unknown"):
            notes.append("未确认：" + "、".join(s["unknown"]) + "。没填的不会当成已知。")
        notes += s.get("notes") or []
        self.unknown.setText("\n".join(notes))
        self.unknown.setVisible(bool(notes))

    def _render_offer(self, last, picks, waiting) -> None:
        aids = [a for a in (last or {}).get("slots") or () if a]
        picked = next((p["augment_id"] for p in picks if last and p["id"] == last.get("pick")), None)
        self.offer_title.setVisible(bool(aids))
        self.offer.setVisible(bool(aids))

        def build():
            for a in aids:
                b = QPushButton(last["names"].get(a) or a)
                b.setCheckable(True)
                b.setChecked(a == picked)
                theme.mark(b, picked=a == picked)
                b.setEnabled(not waiting)
                b.clicked.connect(self._act(self.engine.record_pick, a))
                yield b
        # 点已经选中的那张会自己弹起来，所以每次都按状态摆正
        self.offer.fill((tuple((a, last["names"].get(a)) for a in aids), picked, waiting), build)
        for i, a in enumerate(aids):
            self.offer.layout().itemAt(i).widget().setChecked(a == picked)

    def _render_picks(self, picks) -> None:
        self.picks_title.setVisible(bool(picks))
        self.picks.setVisible(bool(picks))

        def build():
            for p in picks:
                slot = f"（{p['bound_slot']}）" if p.get("bound_slot") else ""
                b = QPushButton(f"{p['name']}{slot}  ×")
                b.clicked.connect(self._act(self.engine.remove_pick, p["id"]))
                yield b
                if p.get("dynamic") and not p.get("bound_slot"):
                    ask = theme.mark(QLabel("是哪个技能？"), muted=True)
                    ask.setFixedHeight(b.sizeHint().height())  # 和两边按钮的文字对齐
                    yield ask
                    for s in SLOTS:
                        k = _slot_button(s)
                        k.clicked.connect(self._act(self.engine.set_pick_slot, p["id"], s))
                        yield k
        self.picks.fill(tuple((p["id"], p["augment_id"], p.get("bound_slot")) for p in picks), build)

    def _render_enemies(self, enemies) -> None:
        self._enemies = list(enemies)
        self.enemies.setVisible(bool(enemies))
        self.search.setVisible(len(enemies) < MAX_ENEMIES)
        heroes = self.engine.store.heroes

        def build():
            for h in enemies:
                b = QPushButton(f"{(heroes.get(h) or {}).get('name') or h}  ×")
                b.clicked.connect(self._act(self.engine.set_enemies, [x for x in enemies if x != h]))
                yield b
        self.enemies.fill(tuple(enemies), build)
