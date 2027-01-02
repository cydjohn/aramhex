"""选牌机制建议的适配层：把 aramhex-strategy（可选的独立项目）接到三选一评估上。

没装、导入失败、缺数据、出错、超时，一律安静退回 recommend.evaluate 的胜率推荐，只记一次日志。
查找顺序：环境变量 ARAMHEX_STRATEGY_DIR 指定的目录（写 off 关闭）→ 已安装的包 → 同级目录 ../aramhex-strategy。

首选只有一个：有策略结果时由它改写同一份 evaluation 的 best_index / verdict / advice，
游戏内标签和主窗口都读这一份。分数、胜率仍是 recommend.evaluate 算的，这里不另算。
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
import threading
import time
from pathlib import Path

from . import recommend

log = logging.getLogger(__name__)
ENV = "ARAMHEX_STRATEGY_DIR"
PACKAGE = "aramhex_strategy"
API_VERSION = 1      # 对应 aramhex_strategy.advice.ADVICE_VERSION
TIMEOUT_S = 0.5      # 一次建议实测不到 1 毫秒；超过这个时间就不等了
MAX_TIMEOUTS = 3     # 超时这么多次后，这次运行不再用它
MAX_ALLIES, MAX_ENEMIES = 4, 5


def _search_dir() -> Path | None:
    """没安装成包时从哪个目录导入。"""
    value = os.environ.get(ENV, "").strip()
    if value:
        return Path(value).expanduser()
    if getattr(sys, "frozen", False):  # 打包版没有同级源码目录
        return None
    return Path(__file__).resolve().parents[2] / "aramhex-strategy"


def _load_advisor():
    """导入并建好建议器；不可用时返回 None。"""
    if os.environ.get(ENV, "").strip().lower() in ("off", "0"):
        return None
    folder = _search_dir()
    has_dir = bool(folder and (folder / PACKAGE / "advice.py").is_file())
    if os.environ.get(ENV, "").strip() and has_dir:
        sys.path.insert(0, str(folder))  # 明确指定的目录优先于已安装的
        added = True
    else:
        added = False
    try:
        try:
            module = importlib.import_module(f"{PACKAGE}.advice")
        except ModuleNotFoundError as e:
            if not (e.name or "").startswith(PACKAGE) or not has_dir or added:
                raise
            sys.path.append(str(folder))  # 放最后：它的 tests、scripts 目录不能盖住别的模块
            importlib.invalidate_caches()
            module = importlib.import_module(f"{PACKAGE}.advice")
    finally:
        if added:
            sys.path.remove(str(folder))
    if getattr(module, "ADVICE_VERSION", None) != API_VERSION:
        raise RuntimeError(f"接口版本不符：{getattr(module, 'ADVICE_VERSION', None)}")
    return module.StrategyAdvisor()


class Strategy:
    """线程安全；load 只真正执行一次，没加载好之前 apply 原样返回。"""

    def __init__(self, loader=None, timeout: float = TIMEOUT_S):
        self._loader = loader or _load_advisor
        self._timeout = timeout
        self._lock = threading.Lock()
        self._loaded = False
        self._advisor = None
        self._timeouts = 0
        self._running: threading.Thread | None = None
        self._warned = False
        self._loading = False

    @property
    def available(self) -> bool:
        return self._advisor is not None

    def status(self) -> str:
        """主窗口里的一句状态：玩家要看得出是不是退回了纯胜率。"""
        if self.available:
            return "已启用，但出过错，部分只按胜率" if self._warned else "已启用"
        if self._loading:
            return "加载中"
        return "出错，只按胜率推荐" if self._warned else "未启用，只按胜率推荐"

    def load(self) -> bool:
        with self._lock:
            if self._loaded:
                return self.available
            self._loading = True
            started = time.monotonic()
            try:
                self._advisor = self._loader()
                if self._advisor is not None:
                    log.info("选牌机制建议：已加载，用时 %.1f 秒", time.monotonic() - started)
            except ModuleNotFoundError as e:
                if (e.name or "").startswith(PACKAGE):
                    log.info("选牌机制建议：没有安装，只按胜率推荐")
                else:
                    self._warn("缺少模块", e)
            except Exception as e:
                self._warn("加载失败", e)
            self._loaded, self._loading = True, False
            return self.available

    def warm_up(self, on_ready=None) -> None:
        """后台加载，不占界面和识别线程；加载好后叫 on_ready 重算一次。"""
        def run():
            if self.load() and on_ready is not None:
                try:
                    on_ready()
                except Exception:
                    log.exception("选牌机制建议加载后重算失败")
        threading.Thread(target=run, name="strategy", daemon=True).start()

    def _warn(self, what: str, e: BaseException | None = None) -> None:
        if not self._warned:
            self._warned = True
            log.warning("选牌机制建议%s，退回胜率推荐%s", what, f"：{e!r}" if e is not None else "")

    def is_dynamic(self, aid: str | None) -> bool:
        """这张牌强化哪个技能要看卡面。"""
        advisor = self._advisor
        try:
            return bool(aid and advisor is not None and advisor.is_dynamic(aid))
        except Exception as e:
            self._warn("出错", e)
            return False

    def _call(self, kwargs: dict) -> dict | None:
        """带时限地算一次。上一次还卡着时不再叠加新的。"""
        advisor = self._advisor
        if advisor is None or (self._running is not None and self._running.is_alive()):
            return None
        box: dict = {}

        def run():
            try:
                box["result"] = advisor.advise(**kwargs)
            except Exception as e:
                box["error"] = e
        worker = threading.Thread(target=run, name="strategy-advise", daemon=True)
        self._running = worker
        worker.start()
        worker.join(self._timeout)
        if worker.is_alive():
            self._timeouts += 1
            self._warn("超时")
            if self._timeouts >= MAX_TIMEOUTS:
                self._advisor = None
            return None
        if "error" in box:
            self._warn("出错", box["error"])
            return None
        return box.get("result")

    def apply(self, ev: dict, *, picks=(), allies=(), enemies=(), binds=None) -> dict:
        """用策略结果改写一份 evaluation；不可用或出错时原样返回传入的那份。"""
        if self._advisor is None:
            return ev
        rows = [r for r in ev["slots"] if r.get("augment_id")]
        ids = {r["augment_id"] for r in rows}
        if not rows or len(ids) != len(rows):
            return ev
        binds = binds or {}
        result = self._call({
            "hero_id": ev.get("hero_id"),
            "candidates": [{"augment_id": r["augment_id"], "bound_slot": binds.get(r["augment_id"]),
                            "score": r.get("score"),
                            # 样本不够的不当首选，和 recommend.evaluate 同一条规则
                            "allow_best": not r.get("thin")} for r in rows],
            # 这一屏里刚点过的那张不算「已有的牌」
            "picks": [{"augment_id": p["augment_id"], "bound_slot": p.get("bound_slot")}
                      for p in picks if p["augment_id"] not in ids],
            "allies": list(allies), "enemies": list(enemies) or None})
        if result is None:
            return ev
        try:
            return self._merge(ev, rows, result, binds)
        except Exception as e:
            self._warn("结果格式不对", e)
            return ev

    def _merge(self, ev: dict, rows: list[dict], result: dict, binds: dict) -> dict:
        cards = {r["index"]: c for r, c in zip(rows, result["cards"], strict=True)}
        slots = [dict(r) for r in ev["slots"]]
        best = None
        if result["best_index"] is not None:
            best = slots[rows[result["best_index"]]["index"]]
            if best.get("thin") == "too_few":  # 局数少一个数量级的胜率不可信：别的都冲突也不推它
                best = None
        for r in slots:
            card = cards.get(r["index"])
            if card is None:
                continue
            r.update(short=card["short"], reason=card["reason"], cost=card["cost"],
                     dynamic=self.is_dynamic(r["augment_id"]), bound_slot=binds.get(r["augment_id"]))
            score = r.get("score")
            if card["verdict"] == "conflict":
                r["verdict"] = "conflict"
            elif score is None:
                pass  # 无数据、未知：沿用原来的说法
            elif r is best:
                r["verdict"] = "best"
            elif (r.get("thin") == "too_few" or card["verdict"] == "reroll" or score < recommend.REROLL_BELOW
                  # 差距大但确认有联动的，不劝玩家刷掉
                  or (best is not None and score <= best["score"] - recommend.REROLL_GAP and not card["reason"])):
                r["verdict"] = "reroll"
            else:
                r["verdict"] = "ok"
        by_win = ev["slots"][ev["best_index"]] if ev.get("best_index") is not None else None
        if best is not None:
            advice = recommend.advice_text(slots, best, ev.get("hero_id"))
            if by_win and by_win["index"] != best["index"]:
                conflict = slots[by_win["index"]]["verdict"] == "conflict"
                advice += (f"；「{by_win.get('name')}」和已选的牌冲突" if conflict
                           else f"；只看胜率是「{by_win.get('name')}」")
        elif any(r["verdict"] == "conflict" for r in slots):
            advice = "没有合适的首选：有牌和已选的冲突，可考虑刷新"
        else:
            advice = ev["advice"]
        return {**ev, "slots": slots, "best_index": best["index"] if best else None, "advice": advice,
                "strategy": {k: list(result[k]) for k in
                             ("switch_if", "next_augments", "next_items", "avoid", "unknown", "notes")}}


_shared: Strategy | None = None
_shared_lock = threading.Lock()


def shared() -> Strategy:
    """整个进程共用一份，规则只加载一次。"""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = Strategy()
        return _shared
