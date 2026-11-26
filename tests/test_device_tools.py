"""Protocol operand editing and stateful role responses without adapter writes."""
import ctypes
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cec_parameters import SCHEMAS, decode_parameters, encode_parameters, physical_bytes
from cec_simulation import (SimulationConfig, SimulationRule, SimulationRuntime,
                            SimulationSender, SimulationState, legacy_rules)
from libcec_backend import BackendResult, LibCecBackend


class ParameterCodecTests(unittest.TestCase):
    def test_common_operands_round_trip_and_raw_values_are_exact(self):
        rows = [(0x00, [0x8F, 4]), (0x32, list(b"eng")), (0x44, [0x41]), (0x44, [0x60, 0x24]),
                (0x47, list(b"TestTV")), (0x64, [0x40, *b"Test"]), (0x70, []), (0x70, [0x10, 0]),
                (0x72, [1]), (0x73, [127]), (0x7A, [0xC2]), (0x7A, [0xFF]), (0x7E, [0]),
                (0x80, [0x10, 0, 0x23, 0]), (0x82, [0x10, 0]), (0x84, [0x10, 0, 5]),
                (0x87, [8, 0, 0x46]), (0x89, [1, 2]), (0x8D, [2]), (0x8E, [1]),
                (0x90, [3]), (0x9E, [6]), (0xA0, [8, 0, 0x46, 0x33]), (0xA3, [9, 7, 7]),
                (0xA4, [1, 0xA]), (0x45, []), (0xC0, [])]
        for opcode, params in rows:
            with self.subTest(opcode=opcode, params=params):
                self.assertEqual(encode_parameters(opcode, decode_parameters(opcode, params)), params)
        self.assertEqual(encode_parameters(0x7A, {"volume": "66", "mute": "80"}), [0xC2])
        self.assertEqual(physical_bytes("2.3.A.0"), [0x23, 0xA0])
        self.assertEqual(physical_bytes("0x1000"), [0x10, 0])

    def test_invalid_and_extra_operands_are_not_silently_normalized(self):
        for opcode, params in [(0x90, []), (0x90, [0, 1]), (0x45, [1]), (0x70, [0]), (0x7A, []),
                               (0x44, [0x41, 0xFF]), (0x47, [0xFF])]:
            with self.subTest(opcode=opcode), self.assertRaises((ValueError, UnicodeError)):
                decode_parameters(opcode, params)
        for opcode, values in [(0x7A, {"volume": "101"}), (0x73, {"volume": "200"}),
                               (0x47, {"text": "中文"}), (0x32, {"language": "abcd"}),
                               (0x84, {"physical": "1.2.3.16"}), (0x87, {"vendor": "0800"})]:
            with self.subTest(opcode=opcode), self.assertRaises(ValueError):
                encode_parameters(opcode, values)


class SimulationModelTests(unittest.TestCase):
    def setUp(self):
        self.config = SimulationConfig(own=5, role="a", physical=0x1000)
        self.state = SimulationState()

    def test_address_filter_and_state_conditions_gate_counted_nth_reply(self):
        rule = SimulationRule.from_dict(dict(name="第3次音量请求", source="0", destination="own", opcode="71",
            params="empty", condition="audio_mode=on", response="7A:{audio_status}", nth=3, delay_ms=100,
            sets="volume=66,mute=on"))
        runtime = SimulationRuntime([rule])
        self.assertFalse(runtime.evaluate([0x04, 0x71], self.config, self.state).frames)
        self.assertFalse(runtime.evaluate([0x55, 0x71], self.config, self.state).frames)
        for _ in range(2):
            self.assertFalse(runtime.evaluate([0x05, 0x71], self.config, self.state).frames)
        result = runtime.evaluate([0x05, 0x71], self.config, self.state)
        self.assertEqual(result.frames, ((0x50, 0x7A, 0xC2),))
        self.assertEqual(result.delay_ms, 100)
        self.assertFalse(runtime.evaluate([0x05, 0x71], self.config, self.state).frames)
        self.state.audio_mode = False
        runtime.evaluate([0x05, 0x71], self.config, self.state)
        self.assertEqual(runtime.counts[rule.id], 4)

    def test_masks_order_suppression_abort_and_legacy_templates(self):
        rules = [SimulationRule.from_dict(dict(name="拦截", opcode="44", params="4?", action="none", sets="power=1")),
                 SimulationRule.from_dict(dict(opcode="44", response="00:{opcode}:04"))]
        runtime = SimulationRuntime(rules)
        result = runtime.evaluate([0x05, 0x44, 0x41], self.config, self.state)
        self.assertFalse(result.frames)
        self.assertEqual(self.state.power, 1)
        abort = SimulationRuntime([SimulationRule.from_dict(dict(opcode="*", action="abort", destination="*", abort_reason="03"))])
        self.assertEqual(abort.evaluate([0x05, 0xFE], self.config, self.state).frames, ((0x50, 0, 0xFE, 3),))
        self.assertFalse(abort.evaluate([0x0F, 0xFE], self.config, self.state).frames)
        runtime = SimulationRuntime(legacy_rules("# comment\n8F|origin|90:{power}\n46|origin|none"))
        self.assertEqual(runtime.evaluate([0x05, 0x8F], self.config, self.state).frames, ((0x50, 0x90, 1),))
        self.assertFalse(runtime.evaluate([0x05, 0x46], self.config, self.state).frames)

    def test_audio_mode_arc_and_role_identity_behaviors(self):
        runtime = SimulationRuntime()
        self.assertEqual(runtime.evaluate([0x05, 0x70], self.config, self.state).frames, ((0x5F, 0x72, 0),))
        self.assertFalse(self.state.audio_mode)
        self.assertEqual(runtime.evaluate([0x05, 0x70, 0x10, 0], self.config, self.state).frames, ((0x5F, 0x72, 1),))
        self.assertEqual(runtime.evaluate([0x05, 0xC3], self.config, self.state).frames, ((0x50, 0xC0),))
        self.assertEqual(self.state.arc, "initiating")
        runtime.evaluate([0x05, 0xC1], self.config, self.state)
        self.assertEqual(self.state.arc, "initiated")
        self.assertEqual(runtime.evaluate([0x05, 0xC4], self.config, self.state).frames, ((0x50, 0xC5),))
        runtime.evaluate([0x05, 0xC2], self.config, self.state)
        self.assertEqual(self.state.arc, "terminated")
        tv = SimulationConfig(own=0, role="x")
        self.assertEqual(runtime.evaluate([0x50, 0xC0], tv, self.state).frames, ((0x05, 0xC1),))
        self.assertEqual(runtime.evaluate([0x50, 0xC5], tv, self.state).frames, ((0x05, 0xC2),))
        self.assertEqual(runtime.evaluate([0x05, 0x8C], self.config, self.state).frames[0][0], 0x5F)
        self.assertEqual(runtime.evaluate([0x05, 0x8D, 1], self.config, self.state).frames, ((0x50, 0x8E, 1),))
        self.assertEqual(runtime.evaluate([0x05, 0x8D, 2], self.config, self.state).frames, ((0x50, 0x8E, 1),))
        self.assertEqual(runtime.evaluate([0x05, 0x8D, 0], self.config, self.state).frames, ((0x50, 0x8E, 0),))
        self.assertFalse(runtime.evaluate([0x0F, 0x8F], self.config, self.state).frames)
        self.assertFalse(runtime.evaluate([0x05, 0x85], self.config, self.state).frames)
        self.state.active_source = True
        self.assertEqual(runtime.evaluate([0x05, 0x85], self.config, self.state).frames, ((0x5F, 0x82, 0x10, 0),))

    def test_invalid_rules_fail_before_execution(self):
        for values in [dict(source="10"), dict(opcode="8F:90"), dict(params="GG"), dict(delay_ms=-1),
                       dict(nth=-1), dict(condition="unknown=1"), dict(sets="volume=200"), dict(response="90:{wrong}"),
                       dict(action="abort", abort_reason="FF"), dict(response=":".join(["00"] * 16))]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                SimulationRule.from_dict(values)

    def test_delays_are_off_thread_cancellable_and_session_guarded(self):
        done = threading.Event()
        sent = []
        started = time.monotonic()
        sender = SimulationSender(lambda frame, session, valid: sent.append((threading.get_ident(), time.monotonic(), frame, session)) if valid() else None,
                                  lambda *args: done.set())
        try:
            sender.submit(((5, 0x90, 0),), 80, 17, "delayed")
            self.assertFalse(done.wait(.025))
            self.assertTrue(done.wait(2))
            self.assertGreaterEqual(sent[0][1] - started, .065)
            self.assertNotEqual(sent[0][0], threading.get_ident())
            sender.submit(((5, 0x90, 1),), 200, 17, "cancelled")
            self.assertEqual(sender.cancel(), ["cancelled"])
            self.assertFalse(sender._jobs)
        finally:
            sender.close()
        backend = LibCecBackend()
        backend._connection = ctypes.c_void_p(1)
        with patch.object(backend, "transmit", return_value=BackendResult(True, "ACK")) as transmit:
            self.assertTrue(backend.transmit_guarded([0x05, 0x8F], backend.session_generation).ok)
            backend._session_generation += 1
            self.assertFalse(backend.transmit_guarded([0x05, 0x8F], 0).ok)
            self.assertEqual(transmit.call_count, 1)

    def test_stop_cancels_a_reply_waiting_for_the_native_lock(self):
        backend = LibCecBackend()
        backend._connection = ctypes.c_void_p(1)
        waiting, done = threading.Event(), threading.Event()
        results = []
        def send(frame, session, valid):
            waiting.set()
            return backend.transmit_guarded(frame, session, valid)
        sender = SimulationSender(send, lambda tag, frames, values, error: (results.extend(values), done.set()))
        try:
            with patch.object(backend, "transmit") as transmit:
                with backend._lock:
                    sender.submit(((0x50, 0x90, 0),), 0, backend.session_generation, "blocked")
                    self.assertTrue(waiting.wait(1))
                    sender.cancel()
                self.assertTrue(done.wait(2))
                transmit.assert_not_called()
                self.assertFalse(results[0].ok)
        finally:
            sender.close()


class DeviceToolGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("device_tool_gui", ROOT / "cec-client-gui.py")
        cls.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.module
        spec.loader.exec_module(cls.module)

    def setUp(self):
        scratch = ROOT / "work/device-tool-tests"
        scratch.mkdir(parents=True, exist_ok=True)
        self.folder = tempfile.TemporaryDirectory(dir=scratch)
        self.root = Path(self.folder.name)
        self.gui = self.module.CECClientGUI(read_settings=False, start_hidden=True)
        self.gui.settings_path = self.root / "settings.json"
        self.gui.wb_annotations_path = self.root / "bookmarks.json"

    def tearDown(self):
        self.gui.update_idletasks()
        self.gui.log_writer.close()
        self.gui.destroy()
        self.folder.cleanup()

    def test_parameter_fields_only_apply_explicitly_and_share_raw_preview(self):
        g = self.gui
        g.raw_opcode_var.set("7A")
        g.raw_params_var.set("C2")
        self.assertEqual(g._parameter_vars["volume"].get(), "66")
        self.assertEqual(g._parameter_vars["mute"].get(), "80")
        g._parameter_vars["volume"].set("50")
        self.assertEqual(g.raw_params_var.get(), "C2")
        with patch.object(g.backend, "transmit") as transmit:
            self.assertTrue(g._parameters_apply())
            transmit.assert_not_called()
        self.assertEqual(g.raw_params_var.get(), "B2")
        self.assertTrue(g.raw_frame_var.get().endswith(":7A:B2"))
        g.raw_opcode_var.set("70")
        g._parameter_vars["request"].set("off")
        self.assertTrue(g._parameters_apply())
        self.assertEqual(g.raw_params_var.get(), "")
        g.raw_opcode_var.set("FE")
        g.raw_params_var.set("AA:BB")
        self.assertEqual(str(g._parameter_apply_button["state"]), "disabled")
        self.assertEqual(g.raw_params_var.get(), "AA:BB")
        g.raw_opcode_var.set("90")
        g.raw_params_var.set("GG")
        self.assertEqual(g.raw_params_var.get(), "GG")

    def test_rule_editor_persistence_and_active_replies_do_not_use_gui_thread(self):
        g = self.gui
        g._sim_show_rules()
        g._sim_rule_vars["name"].set("延迟开机状态")
        g._sim_rule_vars["source"].set("0")
        g._sim_rule_vars["delay_ms"].set("60")
        g._sim_rule_vars["sets"].set("power=1")
        self.assertTrue(g._sim_save_rule())
        self.assertTrue(g.log_writer.flush(wait=True))
        saved = json.loads(g.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["simulation_rules"][0]["delay_ms"], 60)
        g.sim_role_var.set("a")
        g.sim_source_var.set("5")
        g._sim_activate()
        g.simulation_active = True
        sent = []
        with patch.object(g.backend, "transmit_guarded", side_effect=lambda frame, session, valid: sent.append((threading.get_ident(), frame)) or BackendResult(True, "ACK")):
            # Recreate sender because it captures the backend callable once.
            g._sim_sender.close()
            g._sim_sender = None
            g._sim_activate()
            g._simulation_handle_frame([0x05, 0x8F])
            self.assertEqual(g.sim_power_var.get(), "1")
            deadline = time.monotonic() + 2
            while not sent and time.monotonic() < deadline:
                g.update()
                time.sleep(.005)
            self.assertEqual(sent[0][1], (0x50, 0x90, 1))
            self.assertNotEqual(sent[0][0], threading.get_ident())
            g._drain_output_queue()
            g._simulation_handle_frame([0x05, 0x8F])
            g._stop_simulation()
            self.assertFalse(g._sim_sender._jobs)
        g._sim_rules_window.destroy()


if __name__ == "__main__":
    unittest.main()
