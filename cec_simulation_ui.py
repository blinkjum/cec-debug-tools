"""Role-rule GUI and native reply scheduling using the shared libCEC connection."""
from dataclasses import replace
import tkinter as tk
from tkinter import ttk

from cec_parameters import ARC_STATES, physical_bytes
from cec_simulation import (SimulationConfig, SimulationRule, SimulationRuntime,
                            SimulationSender, SimulationState, legacy_rules)


class SimulationMixin:
    def _sim_init(self):
        self.sim_arc_var = tk.StringVar(value=self.settings.get("sim_arc", "terminated"))
        self.sim_active_source_var = tk.BooleanVar(value=bool(self.settings.get("sim_active_source", False)))
        self._sim_menu_active = bool(self.settings.get("sim_menu_active", True))
        self._sim_rules = []
        self._sim_load_error = ""
        stored = self.settings.get("simulation_rules", [])
        if not isinstance(stored, list):
            stored = []
            self._sim_load_error = "增强规则配置格式错误，未加载"
        for data in stored:
            try:
                self._sim_rules.append(SimulationRule.from_dict(data))
            except (ValueError, TypeError, AttributeError) as exc:
                self._sim_load_error = f"部分规则未加载：{exc}"
        self._sim_runtime = SimulationRuntime()
        self._sim_active_config = None
        self._sim_sender = None
        self._sim_rules_window = None
        self._sim_summary = tk.StringVar(value=self._sim_load_error or f"已保存 {len(self._sim_rules)} 条增强规则；旧规则继续兼容")

    def _sim_configuration(self):
        return SimulationConfig(own=int(self.sim_source_var.get(), 16), role=self.sim_role_var.get(),
            physical=int.from_bytes(bytes(physical_bytes(self.sim_physical_var.get())), "big"),
            vendor=int(self.sim_vendor_var.get(), 16), version=int(self.sim_version_var.get(), 16),
            language=self.sim_language_var.get(), osd=self.sim_osd_var.get(), auto_reply=self.sim_auto_reply_var.get())

    def _sim_state(self):
        power, volume = int(self.sim_power_var.get(), 10), int(self.sim_volume_var.get(), 10)
        if not 0 <= power <= 3 or not 0 <= volume <= 100:
            raise ValueError("电源状态应为0–3，音量应为0–100")
        return SimulationState(power=power, volume=volume,
            mute=self.sim_mute_var.get(), audio_mode=self.sim_audio_mode_var.get(), arc=self.sim_arc_var.get(),
            active_source=self.sim_active_source_var.get(), menu_active=self._sim_menu_active)

    def _sim_update_state(self, state):
        self.sim_power_var.set(str(state.power))
        self.sim_volume_var.set(str(state.volume))
        self.sim_mute_var.set(state.mute)
        self.sim_audio_mode_var.set(state.audio_mode)
        self.sim_arc_var.set(state.arc)
        self.sim_active_source_var.set(state.active_source)
        self._sim_menu_active = state.menu_active

    def _sim_compile_rules(self):
        return [*self._sim_rules, *legacy_rules(self.sim_rule_text.get("1.0", "end-1c"))]

    def _sim_activate(self):
        rules = self._sim_compile_rules()
        config = self._sim_configuration()
        self._sim_cancel_pending()
        self._sim_runtime = SimulationRuntime(rules)
        self._sim_active_config = config
        if self._sim_sender is None:
            self._sim_sender = SimulationSender(self.backend.transmit_guarded,
                lambda tag, frames, results, error: self.output_queue.put(("sim_replies_done", (tag, frames, results, error))))
        self._sim_summary.set(f"运行中：{len(rules)} 条规则；配置已应用，命中计数已重置")

    def _sim_cancel_pending(self):
        if self._sim_sender is not None:
            for item in self._sim_sender.cancel():
                if self.sim_events.exists(item):
                    self.sim_events.set(item, "response", "已取消排队回复")

    def _sim_handle_frame(self, frame):
        if not frame or not self.simulation_active or self._sim_active_config is None:
            return
        try:
            state = self._sim_state()
            config = replace(self._sim_active_config, auto_reply=self.sim_auto_reply_var.get())
            decision = self._sim_runtime.evaluate(frame, config, state)
            self._sim_update_state(state)
            response = "; ".join(self._format_frame(list(values)) for values in decision.frames)
            description = decision.label + (f"；排队 {decision.delay_ms}ms → {response}" if response else "")
        except (ValueError, OverflowError) as exc:
            decision = None
            description = f"规则错误，未发送：{exc}"
        self.simulation_frame_count += 1
        source, destination = frame[0] >> 4, frame[0] & 15
        opcode = f"0x{frame[1]:02X} {self._opcode_name(frame[1])}" if len(frame) > 1 else "POLL"
        item = self.sim_events.insert("", "end", values=(self._format_ui_time_ms(), self._format_frame(frame),
            f"{source:X}", f"{destination:X}", opcode, description))
        if decision and decision.frames and self._sim_sender is not None:
            self._sim_sender.submit(decision.frames, decision.delay_ms, self.backend.session_generation, item)
        children = self.sim_events.get_children()
        if len(children) > 500:
            self.sim_events.delete(children[0])

    def _sim_handle_output(self, kind, value):
        if kind != "sim_replies_done":
            return False
        item, frames, results, error = value
        text = f"发送错误：{error}" if error else "; ".join(
            f"{self._format_frame(list(frame))} → {result.text}" for frame, result in zip(frames, results))
        if self.sim_events.exists(item):
            self.sim_events.set(item, "response", text)
        self._append_output(f"SIMULATOR: {text}\n")
        return True

    def _sim_controls(self, controls, config, combo_class, opcode_options):
        self._sim_combo_class, self._sim_opcode_options = combo_class, opcode_options
        ttk.Button(controls, text="响应规则…", command=self._sim_show_rules).pack(side="left", padx=5)
        ttk.Label(config, text="ARC 状态").grid(row=6, column=0, sticky="w", padx=4, pady=3)
        combo_class(config, raw_variable=self.sim_arc_var, options=ARC_STATES, width=18, state="readonly").grid(row=6, column=1, sticky="w", padx=4)
        ttk.Checkbutton(config, text="本设备为 Active Source", variable=self.sim_active_source_var).grid(row=6, column=2, columnspan=2, sticky="w")
        ttk.Label(config, textvariable=self._sim_summary, foreground="#555555", wraplength=400).grid(row=6, column=4, columnspan=2, sticky="w")

    def _sim_show_rules(self):
        if self._sim_rules_window is not None and self._sim_rules_window.winfo_exists():
            self._sim_rules_window.deiconify()
            self._sim_rules_window.lift()
            return
        window = self._sim_rules_window = tk.Toplevel(self)
        window.title("角色模拟响应规则")
        window.transient(self)
        window.geometry("940x760")
        window.minsize(800, 700)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(1, weight=1)
        ttk.Label(window, text="规则按列表顺序优先匹配；增强规则优先于旧规则与内置回复。第N次：0=每次；未到指定次数也会拦截内置回复。",
                  wraplength=880, padding=8).grid(row=0, column=0, sticky="ew")
        body = ttk.Frame(window, padding=(8, 0))
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self._sim_rule_tree = ttk.Treeview(body, columns=("enabled", "name", "match", "action"), show="headings", height=6)
        for key, label, width in (("enabled", "启用", 45), ("name", "名称", 160), ("match", "条件", 370), ("action", "动作", 230)):
            self._sim_rule_tree.heading(key, text=label)
            self._sim_rule_tree.column(key, width=width, stretch=key in {"match", "action"})
        self._sim_rule_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(body, command=self._sim_rule_tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self._sim_rule_tree.configure(yscrollcommand=scroll.set)
        self._sim_rule_tree.bind("<<TreeviewSelect>>", self._sim_rule_selected)
        tools = ttk.Frame(window, padding=8)
        tools.grid(row=2, column=0, sticky="ew")
        for text, command in (("新增", self._sim_new_rule), ("删除", self._sim_delete_rule),
                ("上移", lambda: self._sim_move_rule(-1)), ("下移", lambda: self._sim_move_rule(1)),
                ("重置命中计数", self._sim_reset_counts)):
            ttk.Button(tools, text=text, command=command).pack(side="left", padx=(0, 5))
        editor = ttk.LabelFrame(window, text="选中规则 / 新增规则", padding=8)
        editor.grid(row=3, column=0, sticky="ew", padx=8)
        editor.columnconfigure(1, weight=1)
        editor.columnconfigure(3, weight=1)
        self._sim_rule_id = None
        self._sim_rule_vars = {}
        defaults = SimulationRule().to_dict()
        la_options = [("*", "任意"), ("own", "本模拟角色"), *[(f"{n:X}", name) for n, name in enumerate(
            ("TV", "Recorder 1", "Recorder 2", "Tuner 1", "Playback 1", "Audio System", "Tuner 2", "Tuner 3", "Playback 2", "Recorder 3", "Tuner 4", "Playback 3", "保留", "保留", "Specific", "广播"))]]
        choices = {
            "source": la_options, "destination": la_options,
            "opcode": [("*", "任意 Opcode"), *self._sim_opcode_options],
            "condition": [("", "不限状态"), ("power=0", "开机"), ("power=1", "待机"), ("audio_mode=on", "系统音频开"),
                          ("audio_mode=off", "系统音频关"), ("arc=initiated", "ARC已启动"), ("arc=terminated", "ARC已终止")],
            "action": [("reply", "发送回复"), ("none", "不回复 / 仅改状态"), ("abort", "Feature Abort")],
            "target": [("origin", "原发送方"), ("broadcast", "广播 F"), *la_options[2:]],
            "abort_reason": [("00", "不识别Opcode"), ("01", "当前模式无法响应"), ("02", "无法提供源"),
                             ("03", "参数无效"), ("04", "拒绝请求"), ("05", "无法确定")],
        }
        specs = (("name", "规则名称"), ("source", "源 LA / 列表"), ("destination", "目标 LA / 列表"), ("opcode", "Opcode"),
                 ("params", "参数前缀：* / empty / A?:??"), ("condition", "状态条件（可逗号组合）"),
                 ("action", "动作"), ("target", "回复目标"), ("response", "回复 Opcode:参数 / 模板"),
                 ("abort_reason", "Abort 原因"), ("delay_ms", "延迟 ms（0–60000）"), ("nth", "仅第 N 次（0=每次）"),
                 ("sets", "命中时改状态：power=1,…"))
        for index, (key, label) in enumerate(specs):
            row, column = index // 2, (index % 2) * 2
            ttk.Label(editor, text=label).grid(row=row, column=column, sticky="w", pady=3, padx=(0, 5))
            variable = self._sim_rule_vars[key] = tk.StringVar(value=str(defaults[key]))
            if key in choices:
                self._sim_combo_class(editor, raw_variable=variable, options=choices[key], width=25, state="normal").grid(row=row, column=column + 1, sticky="ew", padx=(0, 8))
            else:
                ttk.Entry(editor, textvariable=variable, width=25).grid(row=row, column=column + 1, sticky="ew", padx=(0, 8))
        self._sim_rule_enabled = tk.BooleanVar(value=True)
        ttk.Checkbutton(editor, text="启用此规则", variable=self._sim_rule_enabled).grid(row=7, column=0, sticky="w")
        ttk.Button(editor, text="保存并应用规则", command=self._sim_save_rule).grid(row=7, column=3, sticky="e", pady=5)
        self._sim_rule_message = tk.StringVar(value="模板：90:{power}、7A:{audio_status}、84:{physical}:{type}；状态修改在命中时生效。")
        ttk.Label(window, textvariable=self._sim_rule_message, wraplength=880, foreground="#555555", padding=8).grid(row=4, column=0, sticky="ew")
        ttk.Button(window, text="关闭", command=window.withdraw).grid(row=5, column=0, sticky="e", padx=8, pady=(0, 8))
        window.protocol("WM_DELETE_WINDOW", window.withdraw)
        self._sim_refresh_rules()

    def _sim_refresh_rules(self):
        if self._sim_rules_window is None or not self._sim_rules_window.winfo_exists():
            return
        tree = self._sim_rule_tree
        tree.delete(*tree.get_children())
        for rule in self._sim_rules:
            tree.insert("", "end", iid=rule.id, values=("是" if rule.enabled else "否", rule.name,
                f"{rule.source} → {rule.destination} / {rule.opcode} / {rule.params} / {rule.condition or '*'}",
                f"{rule.action} / {rule.delay_ms}ms / 第{rule.nth or '每'}次"))

    def _sim_new_rule(self):
        self._sim_rule_id = None
        defaults = SimulationRule().to_dict()
        for key, variable in self._sim_rule_vars.items():
            variable.set(str(defaults[key]))
        self._sim_rule_enabled.set(True)
        self._sim_rule_tree.selection_remove(*self._sim_rule_tree.selection())

    def _sim_rule_selected(self, _event=None):
        selected = self._sim_rule_tree.selection()
        if not selected:
            return
        rule = next((rule for rule in self._sim_rules if rule.id == selected[0]), None)
        if rule is not None:
            self._sim_rule_id = rule.id
            for key, variable in self._sim_rule_vars.items():
                variable.set(str(getattr(rule, key)))
            self._sim_rule_enabled.set(rule.enabled)

    def _sim_apply_rule_list(self, rules):
        combined = [*rules, *legacy_rules(self.sim_rule_text.get("1.0", "end-1c"))]
        self._sim_cancel_pending()
        self._sim_rules = list(rules)
        self._sim_runtime = SimulationRuntime(combined)
        self._sim_refresh_rules()
        self._sim_summary.set(f"已应用 {len(rules)} 条增强规则；命中计数已重置")
        self._save_settings()

    def _sim_save_rule(self):
        try:
            data = {key: variable.get().strip() for key, variable in self._sim_rule_vars.items()}
            data["enabled"] = self._sim_rule_enabled.get()
            if self._sim_rule_id:
                data["id"] = self._sim_rule_id
            rule = SimulationRule.from_dict(data)
            rules = [rule if item.id == rule.id else item for item in self._sim_rules]
            if not any(item.id == rule.id for item in rules):
                rules.append(rule)
            self._sim_apply_rule_list(rules)
            self._sim_rule_id = rule.id
            self._sim_rule_tree.selection_set(rule.id)
            self._sim_rule_message.set("规则已保存并应用；旧的排队回复已取消。回复发送不占用 GUI 线程。")
            return True
        except (ValueError, TypeError) as exc:
            self._sim_rule_message.set(f"未保存：{exc}")
            return False

    def _sim_delete_rule(self):
        selected = self._sim_rule_tree.selection()
        if selected:
            self._sim_apply_rule_list([rule for rule in self._sim_rules if rule.id not in selected])
            self._sim_new_rule()

    def _sim_move_rule(self, direction):
        selected = self._sim_rule_tree.selection()
        if selected:
            rules = list(self._sim_rules)
            index = next(i for i, rule in enumerate(rules) if rule.id == selected[0])
            other = index + direction
            if 0 <= other < len(rules):
                rules[index], rules[other] = rules[other], rules[index]
                self._sim_apply_rule_list(rules)
                self._sim_rule_tree.selection_set(selected[0])

    def _sim_reset_counts(self):
        self._sim_cancel_pending()
        self._sim_runtime.counts.clear()
        self._sim_rule_message.set("命中计数已重置，尚未开始发送的延迟回复已取消。")
