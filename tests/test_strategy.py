"""选牌机制建议的接入：回退、唯一首选、样本保护、本局状态、窗口和游戏内标签。"""

import logging
import threading
import time
from pathlib import Path

import pytest

from lolhex import recommend, strategy
from lolhex.config import Settings
from lolhex.engine import Engine
from lolhex.vision.detector import Offer

IDS = ["2128", "1029", "1373"]  # 提莫：首选是胜率最高的 1029
BOXES = [(430, 430, 690, 470), (830, 430, 1090, 470), (1230, 430, 1490, 470)]
SIBLING = Path(__file__).resolve().parents[2] / "aramhex-strategy"


class FakeAdvisor:
    """按给定的结论出结果，并记下收到的参数。"""

    def __init__(self, best=None, conflict=(), dynamic=(), short="短理由", reason="理由", cost="代价"):
        self.best, self.conflict, self.dynamic = best, conflict, dynamic
        self.text = {"short": short, "reason": reason, "cost": cost}
        self.calls = []

    def is_dynamic(self, aid):
        return aid in self.dynamic

    def advise(self, **kw):
        self.calls.append(kw)
        ids = [c["augment_id"] for c in kw["candidates"]]
        return {"best_index": ids.index(self.best) if self.best in ids else None,
                "cards": [{"augment_id": a, "verdict": "conflict" if a in self.conflict else
                           "best" if a == self.best else "ok", **self.text} for a in ids],
                "switch_if": ["改选条件。"], "next_augments": ["秘术冲拳"], "next_items": ["纳什之牙"],
                "avoid": [], "unknown": ["装备"], "notes": []}


def ready(advisor, **kw):
    s = strategy.Strategy(loader=lambda: advisor, **kw)
    s.load()
    return s


@pytest.fixture
def engine(store, tmp_path, monkeypatch):
    monkeypatch.setattr(Engine, "_prefetch_hero", lambda *a: None)
    eng = Engine(Settings(), home=tmp_path, store=store)
    eng.advisor = FakeAdvisor(best="1029")
    eng.strategy = ready(eng.advisor)
    eng._set(phase="ingame", hero_id="17")
    return eng


def show(eng, ids=IDS):
    eng._on_offer(Offer(list(ids), [""] * len(ids), [100.0] * len(ids), BOXES[:len(ids)], padded=True, source="strip"))


# ---------- 适配层 ----------

def test_disabled_returns_the_same_evaluation(store):
    ev = recommend.evaluate(store, "17", IDS)
    s = strategy.Strategy()  # conftest 里关掉了
    assert not s.load() and s.apply(ev) is ev and "未启用" in s.status()
    assert not any(k in r for r in ev["slots"] for k in ("short", "reason", "cost")) and "strategy" not in ev


def test_load_failure_logs_once_and_falls_back(store, caplog):
    def broken():
        raise RuntimeError("坏了")
    ev = recommend.evaluate(store, "17", IDS)
    s = strategy.Strategy(loader=broken)
    with caplog.at_level(logging.INFO, logger="lolhex.strategy"):
        for _ in range(3):
            s.load()
            assert s.apply(ev) is ev
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1 and "出错" in s.status()


@pytest.mark.parametrize("bad", ["raise", "format"])
def test_runtime_error_falls_back(store, caplog, bad):
    a = FakeAdvisor(best="1029")
    a.advise = (lambda **k: 1 / 0) if bad == "raise" else (lambda **k: {"cards": []})
    s = ready(a)
    ev = recommend.evaluate(store, "17", IDS)
    with caplog.at_level(logging.WARNING, logger="lolhex.strategy"):
        assert s.apply(ev) is ev and s.apply(ev) is ev
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1


def test_timeout_falls_back_and_does_not_pile_up(store):
    gate, started = threading.Event(), []
    a = FakeAdvisor(best="1029")
    a.advise = lambda **k: (started.append(1), gate.wait(5))
    s = ready(a, timeout=0.02)
    ev = recommend.evaluate(store, "17", IDS)
    try:
        t = time.monotonic()
        assert s.apply(ev) is ev and s.apply(ev) is ev
        assert time.monotonic() - t < 1 and len(started) == 1
    finally:
        gate.set()


def test_warm_up_runs_in_background_and_notifies():
    done, seen = threading.Event(), []
    s = strategy.Strategy(loader=lambda: seen.append(threading.current_thread()) or FakeAdvisor())
    s.warm_up(done.set)
    assert done.wait(5) and seen[0] is not threading.current_thread() and s.status() == "已启用"


def test_default_folder_is_the_sibling(monkeypatch):
    monkeypatch.delenv(strategy.ENV)
    assert strategy._search_dir() == SIBLING


def test_strategy_decides_the_only_best(store):
    ev = recommend.evaluate(store, "17", IDS)
    out = ready(FakeAdvisor(best="1373")).apply(ev)
    assert out["best_index"] == 2 and [r["verdict"] for r in out["slots"]].count("best") == 1
    assert out["advice"].startswith("首选「") and "只看胜率是「虚幻武器」" in out["advice"]
    assert ev["best_index"] == 1 and "short" not in ev["slots"][0]  # 原来那份不改
    for a, b in zip(ev["slots"], out["slots"]):  # 分数、胜率还是同一套
        assert (a["score"], a["win"], a["games"]) == (b["score"], b["win"], b["games"])


def test_conflict_marks_card_and_explains(store):
    out = ready(FakeAdvisor(best="1373", conflict=["1029"])).apply(recommend.evaluate(store, "17", IDS))
    assert out["slots"][1]["verdict"] == "conflict" and "「虚幻武器」和已选的牌冲突" in out["advice"]
    none = ready(FakeAdvisor(conflict=IDS)).apply(recommend.evaluate(store, "17", IDS))
    assert none["best_index"] is None and "冲突" in none["advice"]


def test_unreliable_sample_is_never_promoted(store):
    from test_sample_warning import IDS as SAMPLE_IDS, evaluate
    ev = evaluate(store, [97, 5000, 729])
    a = FakeAdvisor(best=SAMPLE_IDS[0])
    out = ready(a).apply(ev)
    assert [c["allow_best"] for c in a.calls[0]["candidates"]] == [False, True, False]
    assert ev["slots"][0]["thin"] == "too_few"
    assert out["best_index"] is None and out["slots"][0]["verdict"] == "reroll"


def test_duplicate_or_unread_cards(store):
    s = ready(FakeAdvisor(best="1029"))
    ev = recommend.evaluate(store, "17", ["1029", "1029", None])
    assert s.apply(ev) is ev
    out = s.apply(recommend.evaluate(store, "17", [None, "1029", None]))
    assert out["best_index"] == 1 and out["slots"][0]["verdict"] == "unknown"


# ---------- 本局状态 ----------

def test_pick_after_offer_closed(engine):
    show(engine)
    engine._on_offer(None)
    assert engine.state["offer"] is None
    engine.record_pick("1029")
    assert [p["augment_id"] for p in engine.state["picks"]] == ["1029"]
    engine.record_pick("1373")  # 点错了改一张，不会变成两张
    assert [p["augment_id"] for p in engine.state["picks"]] == ["1373"]
    engine.record_pick("9999")  # 不在这一屏的不收
    assert len(engine.state["picks"]) == 1
    show(engine, ["2128", "1029", None])
    assert [p["augment_id"] for p in engine.advisor.calls[-1]["picks"]] == ["1373"]


def test_rerolls_do_not_add_picks(engine):
    show(engine)
    show(engine, ["2128", "1029", None])
    show(engine, ["2128", None, "1373"])
    assert engine.state["picks"] == []
    engine.record_pick("1373")
    show(engine, ["1029", None, "1373"])  # 点早了又刷新别的：还是这一轮
    engine.record_pick("1029")
    assert [p["augment_id"] for p in engine.state["picks"]] == ["1029"]


def test_picked_card_on_screen_is_not_context(engine):
    show(engine)
    engine.record_pick("1029")
    assert engine.advisor.calls[-1]["picks"] == []


def test_slot_is_only_what_the_player_chose(engine):
    engine.advisor.dynamic = ("1029",)
    show(engine)
    assert engine.advisor.calls[-1]["candidates"][1]["bound_slot"] is None
    assert engine.state["evaluation"]["slots"][1]["dynamic"]
    engine.set_offer_slot("1029", "W")
    assert engine.advisor.calls[-1]["candidates"][1]["bound_slot"] == "W"
    engine.record_pick("1029")
    pick = engine.state["picks"][0]
    assert pick["bound_slot"] == "W" and pick["dynamic"]
    engine.set_pick_slot(pick["id"], "X")
    assert engine.state["picks"][0]["bound_slot"] is None
    engine.remove_pick(pick["id"])
    assert engine.state["picks"] == [] and engine.state["last_offer"]["pick"] is None


def test_allies_exclude_self_and_stay_unknown_when_unsure(engine):
    engine._apply_champ_select({"bench": [], "team": [{"hero_id": h} for h in ("17", "1")], "mine": "17"})
    engine._apply_champ_select({"bench": [], "team": [], "mine": None, "cards": [1]})  # 什么都没认出：留着上次的
    assert engine._allies() == ["1"]
    engine._set(team=["2", "3", "4", "5", "6"], team_mine=None)  # 五个里分不出自己
    assert engine._allies() == []


def test_enemies_are_resolved_and_limited(engine):
    engine.set_enemies(["提莫", "17", "不存在的英雄", "1"])
    assert engine.state["enemies"] == ["17", "1"]
    show(engine)
    assert engine.advisor.calls[-1]["enemies"] == ["17", "1"]


def test_new_match_clears_everything(engine):
    show(engine)
    engine.record_pick("1029")
    engine.set_enemies(["1"])
    engine._set(team=["17", "1"])
    engine._on_game_end()
    s = engine.snapshot()
    assert not s["picks"] and not s["enemies"] and not s["team"] and s["last_offer"] is None


def test_game_end_during_advice_does_not_restore_state(engine):
    original = engine.advisor.advise

    def ending(**kw):
        engine._on_game_end()
        return original(**kw)
    engine.advisor.advise = ending
    show(engine)
    assert engine.state["offer"] is None and engine.state["last_offer"] is None


def test_advice_runs_without_holding_locks(engine):
    free = []
    original = engine.advisor.advise

    def probe(**kw):  # 在另一条线程里跑：拿得到锁才说明识别、界面没被挡住
        for lock in (engine._lock, engine.store._lock):
            got = lock.acquire(timeout=0.2)
            free.append(got)
            if got:
                lock.release()
        return original(**kw)
    engine.advisor.advise = probe
    show(engine)
    assert free == [True, True]


# ---------- 界面 ----------

@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture
def window(engine, app):
    from types import SimpleNamespace
    from lolhex.ui.mainwindow import MainWindow
    w = MainWindow(engine, SimpleNamespace())
    for t in (w.timer, w._update_timer, w._notify_timer):
        t.stop()
    w.tabs.setCurrentIndex(1)
    w.show()
    yield w
    w.hide()
    w.deleteLater()


def chips(c):
    return [c.layout().itemAt(i).widget() for i in range(c.layout().count())]


def test_window_shows_details_and_keeps_widgets(engine, window):
    show(engine)
    window.refresh()
    p = window.strategy_panel
    assert p.isVisible() and p.reason.text() == "理由" and "已启用" in window.strategy_state.text()
    assert "改选条件" in p.rows["什么时候改选"][1].text() and "纳什之牙" in p.rows["后续目标"][1].text()
    assert not p.rows["别拿"][1].isVisible() and "装备" in p.unknown.text()
    buttons = chips(p.offer)
    p.search.setText("半截字")
    window.refresh()
    assert chips(p.offer) == buttons and p.search.text() == "半截字"  # 每秒刷新不重建、不打断输入
    buttons[1].click()
    assert engine.state["picks"][0]["augment_id"] == "1029"
    chips(p.picks)[0].click()
    assert engine.state["picks"] == []


def test_window_enemy_input(engine, window, app):
    p = window.strategy_panel
    window.refresh()
    p.search.setText("提莫")
    p.search.returnPressed.emit()
    app.processEvents()
    assert engine.state["enemies"] == ["17"] and p.search.text() == ""
    p.search.setText("没有这个英雄")
    p.search.returnPressed.emit()
    assert p.search.text() == "没有这个英雄"
    chips(p.enemies)[0].click()
    assert engine.state["enemies"] == []


def test_window_hides_stale_advice_while_pending(engine, window):
    show(engine)
    engine.state["offer"]["pending_columns"] = (False, True, False)
    window.refresh()
    p = window.strategy_panel
    assert not p.reason.isVisible() and not p.details.isVisible()
    assert all(not b.isEnabled() for b in chips(p.offer))


def test_window_without_strategy(engine, window):
    engine.strategy = strategy.Strategy(loader=lambda: None)
    show(engine)
    window.refresh()
    assert not window.strategy_panel.isVisible() and not window.strategy_panel.reason.isVisible()
    assert not any(r.isVisible() for r in window.offer_slots)
    assert "只按胜率" in window.strategy_state.text()


def layout(eng, **settings):
    from lolhex.ui.overlay import BadgeLayer
    from lolhex.vision import window as win
    layer = BadgeLayer()
    snap = eng.snapshot()
    snap["settings"].update(settings)
    layer.update_from(snap, win.Rect(0, 0, 1920, 1080))
    return layer._badge_layout(snap)


@pytest.mark.parametrize("position", ["top", "bottom"])
@pytest.mark.parametrize("show_win", [True, False])
def test_badge_short_replaces_rank_without_growing(engine, app, position, show_win):
    on, engine.strategy = engine.strategy, strategy.Strategy(loader=lambda: None)
    show(engine)
    kw = {"badge_position": position, "show_winrate": show_win}
    before = layout(engine, **kw)
    assert "胜率第" in before[1][3][1]
    engine.strategy = on
    engine._reevaluate()
    after = layout(engine, **kw)
    assert after[1][3][1] == "短理由" and after[1][3][0] == before[1][3][0]
    assert [x[4].height() for x in after] == [x[4].height() for x in before]
    engine.advisor.text["short"] = ""
    engine._reevaluate()
    assert [x[3] for x in layout(engine, **kw)] == [x[3] for x in before]


def test_badge_notes_win_over_short(engine, app):
    engine.advisor.text["short"] = "这是一句十一个字的短理由"
    engine._set(hero_id=None)
    show(engine)
    assert layout(engine)[1][3][1].startswith("未识别英雄")
    engine.state["evaluation"]["slots"][1]["sample_warning"] = True
    assert layout(engine)[1][3][1] == "未识别英雄 · 按全英雄数据 · 样本偏少"


def test_badge_conflict_is_prominent(engine, app):
    engine.advisor.conflict = ("1029",)
    engine.advisor.best = "1373"
    show(engine)
    item = layout(engine)[1]
    assert item[1] == "有冲突，别拿" and item[3][-1].startswith("短理由")


# ---------- 真的策略模块（开发机同级目录有才测） ----------

@pytest.mark.skipif(not (SIBLING / "aramhex_strategy" / "advice.py").is_file(), reason="没有 aramhex-strategy")
def test_real_strategy_teemo(store, monkeypatch):
    monkeypatch.setenv(strategy.ENV, str(SIBLING))
    s = strategy.Strategy()
    assert s.load()
    out = s.apply(recommend.evaluate(store, "17", IDS), enemies=["23"])
    assert out["best_index"] == 1 and out["slots"][1]["short"] == "Q、R 触发 E 特效"
    assert "纳什之牙" in out["strategy"]["next_items"]
