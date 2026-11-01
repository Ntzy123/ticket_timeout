"""第二层：部门人员选择与管理（含 CRUD）"""

import threading

from textual.app import ComposeResult
from textual.screen import ModalScreen
from textual.widgets import Header, Footer, Static, DataTable, Input
from textual.containers import Horizontal, Vertical
from textual.binding import Binding
from rich.text import Text

from lib.config_manager import write_assign_config
from lib.auto_assigner import lookup_staff_by_phone


class PersonEditScreen(ModalScreen):
    """部门人员选择与管理弹窗"""

    CSS = """
    Screen {
        layout: vertical;
        background: $surface;
    }

    #pe-header {
        background: $primary-background;
        color: $text;
        padding: 0 1;
        border-bottom: tall $border;
        text-style: bold;
        width: 100%;
        text-align: center;
    }

    #pe-table {
        height: 1fr;
    }

    #pe-form {
        layout: horizontal;
        height: 5;
        padding: 0 1;
        background: $panel;
        border-top: tall $border;
        display: none;
    }

    #pe-form > Vertical {
        margin: 0 1;
    }

    #pe-form Input {
        width: 20;
    }

    #pe-form-buttons {
        width: auto;
        height: 100%;
        align: center middle;
    }

    Header {
        background: $primary-background;
    }

    Footer {
        background: $primary-background;
    }
    """

    BINDINGS = [
        Binding("a", "add_person", "增加", key_display="A"),
        Binding("c", "copy_person", "复制", key_display="C"),
        Binding("e", "edit_person", "修改", key_display="E"),
        Binding("d", "delete_person", "删除", key_display="D"),
        Binding("up", "nav_up", "上移", show=False),
        Binding("down", "nav_down", "下移", show=False),
        Binding("q", "close", "返回", key_display="Q"),
        Binding("escape", "close", "返回"),
    ]

    def __init__(self, config: dict, department: str, plot: str) -> None:
        super().__init__()
        self._config = config
        self._department = department
        self._plot = plot
        self._dept_cfg = config.get(department, {})
        self._persons: list[dict] = []
        self._row_keys: list = []
        self._editing_index: int | None = None  # None = 新增, int = 编辑索引
        self._copy_data: dict | None = None
        self._manual_mode = False  # 接口查不到手机号 → 姓名/ID 改为手动输入
        self._looking_up = False  # 后台查询进行中，避免重复提交

    # ── 人员收集 ─────────────────────────────────
    def _collect_persons(self) -> None:
        """收集该部门所有人员（去重），填入 self._persons"""
        raw = {}
        assignees = self._dept_cfg.get("assignees", {})

        def _ensure(name: str) -> dict:
            if name not in raw:
                raw[name] = {"name": name, "mobile": "", "userId": "", "plots": [], "roles": {}}
            return raw[name]

        for plot, person in assignees.items():
            entry = _ensure(person["name"])
            entry["mobile"] = person.get("mobile", "")
            entry["userId"] = person.get("userId", "")
            if plot not in entry["plots"]:
                entry["plots"].append(plot)
            entry["roles"][plot] = "current"

        # 部门级备份人员（不绑定具体地块）
        for b in self._dept_cfg.get("backups", []):
            if isinstance(b, dict) and b.get("name"):
                bentry = _ensure(b["name"])
                bentry["mobile"] = b.get("mobile", "")
                bentry["userId"] = b.get("userId", "")

        self._persons = list(raw.values())

    # ── 界面 ─────────────────────────────────────
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static(id="pe-header")
        yield DataTable(id="pe-table")
        with Horizontal(id="pe-form"):
            with Vertical():
                yield Input(placeholder="姓名", id="pe-input-name")
            with Vertical():
                yield Input(placeholder="电话", id="pe-input-mobile")
            with Vertical():
                yield Input(placeholder="userId", id="pe-input-userid")
            with Vertical(id="pe-form-buttons"):
                yield Static("[bold]Enter 保存  Esc 取消[/bold]")
        yield Footer()

    def on_mount(self) -> None:
        self._collect_persons()
        header_text = f"═ {self._department} · {self._plot}  — 人员选择 ═"
        self.query_one("#pe-header", Static).update(header_text)
        table = self.query_one("#pe-table", DataTable)
        table.add_column("姓名", key="name", width=10)
        table.add_column("电话", key="mobile", width=13)
        table.add_column("当前所属地块", key="plots", width=20)
        table.cursor_type = "row"
        self._rebuild_table()

    def _rebuild_table(self) -> None:
        table = self.query_one("#pe-table", DataTable)
        table.clear()
        self._row_keys.clear()
        for p in self._persons:
            if p["roles"].get(self._plot) == "current":
                plots_cell = Text(f"◀ {self._plot}", style="bold green")
            elif "current" in p["roles"].values():
                current_plots = [pl for pl, r in p["roles"].items() if r == "current"]
                plots_cell = Text("，".join(current_plots), style="green")
            else:
                plots_cell = Text("无", style="dim")
            row = table.add_row(
                Text(p["name"], style="bold" if p["roles"].get(self._plot) == "current" else ""),
                p["mobile"],
                plots_cell,
            )
            self._row_keys.append(row)

    def _update_actions(self) -> None:
        pass  # 已移除屏幕内置提示，统一由 Footer 显示快捷键

    # ── 替换 ─────────────────────────────────────
    def _replace_assignee(self, person: dict) -> None:
        """将 person 设为 self._plot 的当前接单人"""
        assignees = self._dept_cfg.setdefault("assignees", {})
        current = assignees.get(self._plot)
        if current and current["name"] == person["name"]:
            self.notify(f"{person['name']} 已是当前接单人", severity="information")
            return

        # 旧接单人 → 部门级备份
        old_name = current["name"] if current else None
        if current:
            assignees[self._plot] = {
                "name": person["name"],
                "mobile": person.get("mobile", ""),
                "userId": person.get("userId", ""),
                "enabled": current.get("enabled", True),
            }
            # 旧人加入部门级备份（如果不在备份中）
            dept_backups = self._dept_cfg.setdefault("backups", [])
            if not any(b["name"] == old_name for b in dept_backups):
                dept_backups.append({
                    "name": current["name"],
                    "mobile": current.get("mobile", ""),
                    "userId": current.get("userId", ""),
                })
        else:
            assignees[self._plot] = {
                "name": person["name"],
                "mobile": person.get("mobile", ""),
                "userId": person.get("userId", ""),
            }

        write_assign_config(self._config)
        self._collect_persons()
        self._rebuild_table()
        self.notify(f"{person['name']} 已替换为 {self._plot} 的当前接单人", severity="information")

    # ── CRUD ─────────────────────────────────────
    def _enter_form(self, index: int | None, copy_data: dict | None = None) -> None:
        """进入编辑/新增表单"""
        self._editing_index = index
        self._copy_data = copy_data
        form = self.query_one("#pe-form")
        form.styles.display = "block"

        name_input = self.query_one("#pe-input-name", Input)
        mobile_input = self.query_one("#pe-input-mobile", Input)
        userid_input = self.query_one("#pe-input-userid", Input)

        if index is not None and copy_data is None:
            p = self._persons[index]
            name_input.value = p["name"]
            mobile_input.value = p["mobile"]
            userid_input.value = p["userId"]
        else:
            data = copy_data or {}
            name_input.value = data.get("name", "")
            mobile_input.value = data.get("mobile", "")
            userid_input.value = data.get("userId", "")

        self._manual_mode = False
        # 新增/复制：只需手机号，姓名和 userId 由接口带出；修改：姓名只读
        is_edit = index is not None and copy_data is None
        if is_edit:
            name_input.read_only = True
            userid_input.read_only = False
            self.set_focus(name_input)
        else:
            name_input.read_only = True
            userid_input.read_only = True
            self.set_focus(mobile_input)

    def _hide_form(self) -> None:
        form = self.query_one("#pe-form")
        form.styles.display = "none"
        self._editing_index = None
        self._copy_data = None
        self._manual_mode = False
        self._looking_up = False
        self.set_focus(self.query_one("#pe-table"))

    def _save_form(self) -> None:
        is_edit = self._editing_index is not None and self._copy_data is None

        # 新增/复制：只输手机号 → 后台查人，界面不阻塞
        if not is_edit and not self._manual_mode:
            if self._looking_up:
                self.notify("查询中，请稍候…", severity="warning")
                return
            phone = self.query_one("#pe-input-mobile", Input).value.strip()
            if not phone:
                self.notify("请先输入手机号", severity="warning")
                return
            self._looking_up = True
            self.notify(f"正在查询 {phone} …", severity="information")
            threading.Thread(target=self._lookup_worker, args=(phone,), daemon=True).start()
            return

        self._persist(is_edit)

    # ── 按手机号后台查人 ─────────────────────────
    def _lookup_worker(self, phone: str) -> None:
        staff = lookup_staff_by_phone(phone)
        self.app.call_from_thread(self._on_lookup_done, phone, staff)

    def _on_lookup_done(self, phone: str, staff: dict | None) -> None:
        self._looking_up = False
        # 查询期间用户可能已取消、离开界面或改了号码
        if not self.is_mounted or self.query_one("#pe-form").styles.display != "block":
            return
        if self.query_one("#pe-input-mobile", Input).value.strip() != phone:
            return

        if not staff or not staff["userId"]:
            self._manual_mode = True
            name_input = self.query_one("#pe-input-name", Input)
            self.query_one("#pe-input-userid", Input).read_only = False
            name_input.read_only = False
            self.set_focus(name_input)
            self.notify("未查到该手机号，请手动填写姓名和用户 ID", severity="warning")
            return

        self.query_one("#pe-input-mobile", Input).value = staff["mobile"]
        self.query_one("#pe-input-name", Input).value = staff["name"]
        self.query_one("#pe-input-userid", Input).value = staff["userId"]
        self._persist(False)

    def _persist(self, is_edit: bool) -> None:
        name = self.query_one("#pe-input-name", Input).value.strip()
        mobile = self.query_one("#pe-input-mobile", Input).value.strip()
        userid = self.query_one("#pe-input-userid", Input).value.strip()
        if not name:
            self.notify("姓名不能为空", severity="warning")
            return

        if is_edit:
            # 修改：更新该人在岗位接单人和部门级备份中的信息
            old_name = self._persons[self._editing_index]["name"]
            assignees = self._dept_cfg.setdefault("assignees", {})
            for plot, p in assignees.items():
                if p["name"] == old_name:
                    p["mobile"] = mobile
                    p["userId"] = userid
            for b in self._dept_cfg.get("backups", []):
                if b["name"] == old_name:
                    b["mobile"] = mobile
                    b["userId"] = userid
        else:
            # 新增/复制 → 加入部门级备份
            dept_backups = self._dept_cfg.setdefault("backups", [])
            if any(b["name"] == name for b in dept_backups):
                self.notify(f"部门备份中已存在 {name}", severity="warning")
                return
            dept_backups.append({"name": name, "mobile": mobile, "userId": userid})

        write_assign_config(self._config)
        self._hide_form()
        self._collect_persons()
        self._rebuild_table()
        self.notify("已保存", severity="information")

    # ── 动作 ─────────────────────────────────────
    def action_close(self) -> None:
        self.dismiss()

    def action_add_person(self) -> None:
        self._enter_form(index=None)

    def action_copy_person(self) -> None:
        coord = self.query_one("#pe-table", DataTable).cursor_coordinate
        if coord is None or coord[0] >= len(self._persons):
            self.notify("请先选择一个人员", severity="warning")
            return
        p = self._persons[coord[0]]
        self._enter_form(index=None, copy_data=p)

    def action_edit_person(self) -> None:
        coord = self.query_one("#pe-table", DataTable).cursor_coordinate
        if coord is None or coord[0] >= len(self._persons):
            self.notify("请先选择一个人员", severity="warning")
            return
        self._enter_form(index=coord[0])

    def action_delete_person(self) -> None:
        coord = self.query_one("#pe-table", DataTable).cursor_coordinate
        if coord is None or coord[0] >= len(self._persons):
            self.notify("请先选择一个人员", severity="warning")
            return
        p = self._persons[coord[0]]
        name = p["name"]

        # 检查是否是当前岗位的接单人
        assignees = self._dept_cfg.setdefault("assignees", {})
        current = assignees.get(self._plot, {})
        if current and current.get("name") == name:
            self.notify(f"{name} 是当前接单人，无法直接删除，请先替换", severity="error")
            return

        # 删除：从部门级备份中移除
        dept_backups = self._dept_cfg.get("backups", [])
        before = len(dept_backups)
        self._dept_cfg["backups"] = [b for b in dept_backups if b["name"] != name]
        if len(self._dept_cfg["backups"]) >= before:
            self.notify(f"未找到 {name}", severity="warning")
            return

        write_assign_config(self._config)
        self._collect_persons()
        self._rebuild_table()
        self.notify(f"已删除 {name}", severity="information")

    # ── 键盘事件（表单输入处理） ──────────────────
    def on_key(self, event) -> None:
        form = self.query_one("#pe-form")
        if form.styles.display == "block":
            if event.key == "escape":
                event.stop()
                self._hide_form()
            elif event.key in ("enter",):
                event.stop()
                self._save_form()

    # ── 循环滚动（Binding 拦截） ─────────────────
    def _wrap_cursor(self, direction: str) -> None:
        focused = self.focused
        if not isinstance(focused, DataTable) or focused.id != "pe-table":
            return
        coord = focused.cursor_coordinate
        if coord is None or focused.row_count <= 1:
            return
        r = coord[0]
        if direction == "up":
            target = focused.row_count - 1 if r == 0 else r - 1
        else:
            target = 0 if r == focused.row_count - 1 else r + 1
        focused.move_cursor(row=target, column=0)

    def action_nav_up(self) -> None:
        self._wrap_cursor("up")

    def action_nav_down(self) -> None:
        self._wrap_cursor("down")

    # ── Enter 替换 ───────────────────────────────
    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.control.id != "pe-table":
            return
        coord = event.control.cursor_coordinate
        if coord is None or coord[0] >= len(self._persons):
            return
        self._replace_assignee(self._persons[coord[0]])
