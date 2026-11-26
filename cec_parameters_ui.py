"""Optional operand editor; edits are applied explicitly to the shared Raw fields."""
import tkinter as tk
from tkinter import ttk

from cec_parameters import SCHEMAS, decode_parameters, encode_parameters, hex_bytes


class ParameterEditorMixin:
    def _parameters_create(self, builder, combo_class, key_names, opcode_options):
        self._parameter_combo_class = combo_class
        self._parameter_key_options = [(f"{key:02X}", label) for key, label in key_names.items()]
        self._parameter_opcode_options = opcode_options
        self._parameter_opcode = None
        self._parameter_vars = {}
        self._parameter_enabled = tk.BooleanVar(value=False)
        self._parameter_status = tk.StringVar(value="选择 Opcode 后展开编辑；点击应用才修改 Raw 参数。")
        self._parameter_panel = ttk.Frame(builder)
        self._parameter_panel.grid(row=5, column=0, columnspan=9, sticky="ew")
        self._parameter_fields = ttk.Frame(self._parameter_panel)
        self._parameter_fields.pack(fill="x")
        self._parameter_apply_button = ttk.Button(self._parameter_panel, text="应用到 Raw 参数", command=self._parameters_apply)
        self._parameter_apply_button.pack(side="left", pady=(4, 0))
        ttk.Label(self._parameter_panel, textvariable=self._parameter_status, foreground="#555555", wraplength=780).pack(side="left", padx=8)
        ttk.Checkbutton(builder, text="参数可视化编辑", variable=self._parameter_enabled,
                        command=self._parameters_toggle).grid(row=4, column=0, columnspan=9, sticky="w", padx=4)
        self._parameter_panel.grid_remove()
        self.raw_opcode_var.trace_add("write", lambda *_: self._parameters_refresh())
        self.raw_params_var.trace_add("write", lambda *_: self._parameters_refresh())
        self._parameters_refresh()

    def _parameters_toggle(self):
        if self._parameter_enabled.get():
            self._parameter_panel.grid()
            self._parameters_refresh()
        else:
            self._parameter_panel.grid_remove()

    def _parameters_refresh(self):
        try:
            text = self.raw_opcode_var.get().strip()
            opcode = int(text, 16) if text else None
        except ValueError:
            opcode = None
        if opcode != self._parameter_opcode or not self._parameter_vars:
            for widget in self._parameter_fields.winfo_children():
                widget.destroy()
            self._parameter_vars = {}
            self._parameter_opcode = opcode
            for index, field in enumerate(SCHEMAS.get(opcode, ())):
                cell = ttk.Frame(self._parameter_fields)
                cell.grid(row=index // 3, column=index % 3, sticky="ew", padx=(0, 12), pady=2)
                self._parameter_fields.columnconfigure(index % 3, weight=1)
                ttk.Label(cell, text=field.label).pack(anchor="w")
                variable = tk.StringVar(value=field.default)
                self._parameter_vars[field.key] = variable
                options = self._parameter_key_options if field.kind == "key" else self._parameter_opcode_options if field.kind == "opcode" else field.options
                if options:
                    self._parameter_combo_class(cell, raw_variable=variable, options=options, width=25, state="normal").pack(fill="x")
                else:
                    ttk.Entry(cell, textvariable=variable, width=25).pack(fill="x")
        supported = opcode in SCHEMAS
        self._parameter_apply_button.configure(state="normal" if supported else "disabled")
        if not supported:
            self._parameter_status.set("该 Opcode 暂无可视化模板，可直接编辑 Raw 参数。" if opcode is not None else "Polling 无 Opcode、无参数；保留 Raw 帧。")
            return
        try:
            values = decode_parameters(opcode, hex_bytes(self.raw_params_var.get()))
            for key, value in values.items():
                self._parameter_vars[key].set(value)
            self._parameter_status.set("当前 Raw 参数已同步；点击应用才替换参数。" if SCHEMAS[opcode] else "此 Opcode 无参数；点击应用可清空 Raw 参数。")
        except (ValueError, IndexError, UnicodeError) as exc:
            self._parameter_status.set(f"{exc}；可填写模板后应用，或继续使用 Raw。")

    def _parameters_apply(self):
        try:
            params = encode_parameters(self._parameter_opcode, {key: var.get() for key, var in self._parameter_vars.items()})
        except (ValueError, KeyError) as exc:
            self._parameter_status.set(f"未应用：{exc}")
            return False
        self.raw_params_var.set(":".join(f"{byte:02X}" for byte in params))
        self._parameter_status.set("已应用到 Raw 参数；尚未发送。")
        return True
