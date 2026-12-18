"""Secondary Diem views: 整理, 回声, and 线索."""

from __future__ import annotations

from datetime import date
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from .dates import last_year_today, weekday_name
from .store import DiaryStore
from .style import clear


def _label(
    text: str,
    css_class: str,
    *,
    xalign: float = 0.0,
    wrap: bool = False,
) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=xalign)
    label.add_css_class(css_class)
    if wrap:
        label.set_wrap(True)
        label.set_hexpand(True)
    return label


def _principle(title: str, text: str) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    box.add_css_class("diem-principle")
    box.set_hexpand(True)
    title_label = _label(f"{title} ·", "diem-principle-title")
    title_label.set_valign(Gtk.Align.START)
    text_label = _label(text, "diem-principle-text", wrap=True)
    box.append(title_label)
    box.append(text_label)
    return box


def _view_head(
    kicker: str,
    title: str,
    description: str,
    *,
    principle: tuple[str, str] | None = None,
) -> Gtk.Box:
    head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
    head.add_css_class("diem-view-head")
    head.set_hexpand(True)
    head.append(_label(kicker, "diem-kicker"))
    head.append(_label(title, "diem-view-title"))
    head.append(_label(description, "diem-view-desc", wrap=True))
    if principle is not None:
        head.append(_principle(*principle))
    return head


def _empty_card(title: str, text: str) -> Gtk.Box:
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
    card.add_css_class("diem-empty-card")
    card.append(_label(title, "diem-empty-title", wrap=True))
    card.append(_label(text, "diem-empty-text", wrap=True))
    return card


def _open_button(handler: Callable[[], None]) -> Gtk.Button:
    button = Gtk.Button(label="打开原文")
    button.add_css_class("diem-button")
    button.set_halign(Gtk.Align.START)
    button.connect("clicked", lambda _button: handler())
    return button


class TidyView(Gtk.Box):
    """The global queue of generated candidates waiting for confirmation."""

    def __init__(
        self,
        store: DiaryStore,
        host: Any,
        open_source: Callable[[date], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.store = store
        self.host = host
        self._open_source = open_source
        self.add_css_class("diem-view-content")
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self._content)

    def refresh(self) -> None:
        clear(self._content)
        self._content.append(
            _view_head(
                "AFTER SAVE · 写后整理",
                "AI 做了什么",
                "只呈现等待你确认的候选词与总结词；点开每条，可以看到数据库中记录的判定依据。",
                principle=("渐进式披露", "结果可见 · 依据可展开 · 不提供闲聊入口"),
            )
        )
        try:
            entries = self.store.pending_entries()
        except Exception as exc:
            self.host.notify(f"读取待确认队列失败：{exc}")
            self._content.append(_empty_card("待确认队列读取失败", str(exc)))
            return

        self._content.append(_flow_box())
        if not entries:
            self._content.append(
                _empty_card(
                    "还没有待确认的内容",
                    "候选词和总结词会先在这里等你确认，确认之前不会写进词库或回声。",
                )
            )
            self._content.append(_no_chat())
            return

        for entry in entries:
            self._content.append(self._build_entry(entry))
        self._content.append(_no_chat())

    def _build_entry(self, entry: dict[str, object]) -> Gtk.Widget:
        day = entry["day"]
        assert isinstance(day, date)
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        group.add_css_class("diem-date-group")

        heading = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = _label(
            f"{day.year}年{day.month}月{day.day}日 {weekday_name(day)}",
            "diem-date-heading",
        )
        title.set_hexpand(True)
        heading.append(title)
        heading.append(_open_button(lambda target=day: self._open_source(target)))
        group.append(heading)

        tags = entry.get("tags")
        if isinstance(tags, list):
            for tag in tags:
                group.append(self._build_tag_card(tag))

        if entry.get("summary_state") == "pending":
            group.append(self._build_summary_card(entry))
        return group

    def _build_tag_card(self, tag: object) -> Gtk.Widget:
        assert isinstance(tag, dict)
        expander = Gtk.Expander()
        expander.add_css_class("diem-tag-card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header.add_css_class("diem-tag-header")
        header.set_hexpand(True)
        name = _label(str(tag.get("name", "未命名标签")), "diem-tag-name")
        name.set_hexpand(True)
        header.append(name)
        header.append(_label("待确认", "diem-badge"))
        similarity = tag.get("similarity")
        if similarity is not None:
            header.append(
                _label(f"{float(similarity):.2f}", "diem-tag-score", xalign=1.0)
            )
        expander.set_label_widget(header)

        evidence = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        evidence.add_css_class("diem-evidence")
        evidence.set_margin_start(14)
        evidence.set_margin_end(14)
        evidence.set_margin_bottom(14)
        evidence.append(_label("判定依据", "diem-date-meta"))
        similarity = tag.get("similarity")
        if similarity is None:
            text = "这条候选词由后台整理写入待确认队列，尚未合并进词库。"
        else:
            text = (
                f"与词库中已有标签的相似度为 {float(similarity):.2f}；"
                "后台整理把它作为候选词留在待确认队列里。"
            )
        evidence.append(_label(text, "diem-empty-text", wrap=True))
        expander.set_child(evidence)
        expander.set_expanded(False)
        return expander

    def _build_summary_card(self, entry: dict[str, object]) -> Gtk.Widget:
        day = entry["day"]
        assert isinstance(day, date)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        card.add_css_class("diem-summary-card")

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.append(_label("本篇总结词", "diem-summary-title"))
        head.append(_label("待确认", "diem-badge"))
        card.append(head)
        card.append(
            _label(
                f"只绑定 {day.isoformat()} 这一天，确认后才会被回声与线索使用。",
                "diem-summary-source",
                wrap=True,
            )
        )
        summary = str(entry.get("summary", "")).strip() or "（尚未生成总结词）"
        card.append(_label(summary, "diem-summary-line", wrap=True))
        return card


def _flow_box() -> Gtk.FlowBox:
    flow = Gtk.FlowBox()
    flow.add_css_class("diem-flow")
    flow.set_selection_mode(Gtk.SelectionMode.NONE)
    flow.set_column_spacing(5)
    flow.set_row_spacing(5)
    flow.set_max_children_per_line(6)
    flow.set_valign(Gtk.Align.START)
    steps = [
        "写后异步触发",
        "生成 ≤10 候选词",
        "向量检索收敛",
        "三档判定",
        "凝练本篇总结词",
        "待确认",
    ]
    for index, text in enumerate(steps, start=1):
        step = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        step.add_css_class("diem-flow-step")
        if index == len(steps):
            step.add_css_class("diem-flow-current")
        number = _label(str(index), "diem-flow-num", xalign=0.5)
        number.set_size_request(22, 22)
        step.append(number)
        step.append(_label(text, "diem-flow-text"))
        flow.append(step)
    return flow


def _no_chat() -> Gtk.Label:
    label = _label(
        "这里没有对话入口。AI 是后台整理者，不是聊天对象。",
        "diem-nochat",
        wrap=True,
    )
    label.set_margin_top(20)
    return label


class EchoView(Gtk.Box):
    """Show only the echo actually triggered for today's date."""

    def __init__(
        self,
        store: DiaryStore,
        host: Any,
        open_source: Callable[[date], None],
        today: Callable[[], date],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.store = store
        self.host = host
        self._open_source = open_source
        self._today = today
        self.add_css_class("diem-view-content")
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self._content)

    def refresh(self) -> None:
        clear(self._content)
        self._content.append(
            _view_head(
                "RECALL · 合适的时机",
                "回声",
                "不主动推送，只在被触发时浮现；这里只展示当下真实命中的回声。",
                principle=("被触发才出现", "不设可浏览的历史回声目录"),
            )
        )
        day = last_year_today(self._today())
        try:
            exists = self.store.is_day_nonempty(day)
            summary = self.store.summary_for(day)
        except Exception as exc:
            self.host.notify(f"读取回声失败：{exc}")
            self._content.append(_empty_card("回声读取失败", str(exc)))
            return
        if not exists:
            self._content.append(
                _empty_card(
                    "去年今天没有留下日记",
                    "时间触发会在合适的日期自己出现；语义与关系触发将在后续接入。",
                )
            )
            return
        if summary is None or summary[1] != "confirmed" or not summary[0].strip():
            card = _empty_card(
                "去年的今天有一篇日记",
                "它还没有经过确认的总结词，所以此刻不会生成回声。你可以先打开那天的原文。",
            )
            card.append(_open_button(lambda target=day: self._open_source(target)))
            self._content.append(card)
            return
        self._content.append(self._echo_card(day, summary[0]))

    def _echo_card(self, day: date, summary: str) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        card.add_css_class("diem-echo-card")
        card.append(_label("时间触发 · 去年今天", "diem-kicker"))
        card.append(_label(summary, "diem-echo-quote", wrap=True))
        card.append(_label(f"来自 {day.isoformat()}", "diem-echo-meta"))
        card.append(_open_button(lambda target=day: self._open_source(target)))
        card.append(
            _label("纯日期调度，不依赖模型。", "diem-echo-foot", wrap=True)
        )
        return card


class ThreadView(Gtk.Box):
    """The line view is populated only after a real trigger."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("diem-view-content")
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self._content)
        self.refresh()

    def refresh(self) -> None:
        clear(self._content)
        self._content.append(
            _view_head(
                "THREAD · 草蛇灰线",
                "线索",
                "把散落在多篇日记里的同一主题串成一条线；没有触发时，这里不提前列出线索目录。",
                principle=("被触发才浮现", "线上是回声，点开是原件"),
            )
        )
        self._content.append(
            _empty_card(
                "此刻没有线索",
                "当某篇日记命中一个旧主题，或在时间与关系上被某个节点带出时，"
                "这条线才会在这里出现一次。",
            )
        )


__all__ = ["EchoView", "ThreadView", "TidyView"]
