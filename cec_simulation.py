"""Frame-level role simulation, ordered rules and cancellable delayed replies."""
from dataclasses import asdict, dataclass, field
import heapq
import re
import threading
import time
from uuid import uuid4

from cec_parameters import hex_bytes


ARC_VALUES = {"terminated", "initiating", "initiated", "terminating"}
STATE_KEYS = {"power", "volume", "mute", "audio_mode", "arc", "active_source", "menu_active"}
TOKENS = {"power", "volume", "level", "audio_status", "mute", "version", "vendor", "physical", "type", "language", "osd", "source", "opcode", "params"}


@dataclass
class SimulationState:
    power: int = 0
    volume: int = 50
    mute: bool = False
    audio_mode: bool = True
    arc: str = "terminated"
    active_source: bool = False
    menu_active: bool = True

    @property
    def audio_status(self):
        return self.volume | (128 if self.mute else 0)


@dataclass(frozen=True)
class SimulationConfig:
    own: int = 0
    role: str = "x"
    physical: int = 0x1000
    vendor: int = 0x080046
    version: int = 5
    language: str = "eng"
    osd: str = "TestTV"
    auto_reply: bool = True


def state_assignments(text):
    values = {}
    for item in str(text).split(","):
        if not item.strip():
            continue
        parts = item.strip().split("=", 1)
        if len(parts) != 2 or parts[0].strip() not in STATE_KEYS:
            raise ValueError("状态格式：power=1,volume=50,mute=on,audio_mode=off,arc=terminated")
        key, value = parts[0].strip(), parts[1].strip().lower()
        if key in {"power", "volume"}:
            value = int(value, 10)
            if not 0 <= value <= (3 if key == "power" else 100):
                raise ValueError("power 为0–3；volume 为0–100")
        elif key == "arc":
            if value not in ARC_VALUES:
                raise ValueError("ARC 状态为 terminated/initiating/initiated/terminating")
        else:
            if value not in {"on", "off", "0", "1", "true", "false"}:
                raise ValueError("布尔状态为 on/off 或 0/1")
            value = value in {"on", "1", "true"}
        values[key] = value
    return values


def address_matches(pattern, actual, own):
    return pattern == "*" or actual in [own if part.strip().lower() == "own" else int(part.strip(), 16) for part in pattern.split(",")]


@dataclass(frozen=True)
class SimulationRule:
    id: str = field(default_factory=lambda: uuid4().hex)
    name: str = "自定义规则"
    enabled: bool = True
    source: str = "*"
    destination: str = "own"
    opcode: str = "8F"
    params: str = "*"
    condition: str = ""
    action: str = "reply"
    target: str = "origin"
    response: str = "90:{power}"
    abort_reason: str = "04"
    delay_ms: int = 0
    nth: int = 0
    sets: str = ""

    @classmethod
    def from_dict(cls, data):
        data = {key: value for key, value in data.items() if key in cls.__dataclass_fields__}
        for key in ("delay_ms", "nth"):
            data[key] = int(data.get(key, 0))
        rule = cls(**data)
        if not rule.name.strip() or not rule.id:
            raise ValueError("请填写规则名称")
        for pattern in (rule.source, rule.destination):
            if pattern == "*":
                continue
            for part in pattern.split(","):
                if part.strip() != "own" and not re.fullmatch(r"(?:0x)?[0-9a-fA-F]", part.strip(), re.I):
                    raise ValueError("LA 为单个十六进制值或逗号分隔列表，可使用 * / own")
        if rule.opcode != "*" and len(hex_bytes(rule.opcode)) != 1:
            raise ValueError("Opcode 为1字节 hex 或 *")
        if rule.params not in {"*", "empty"}:
            parts = rule.params.split(":")
            if len(parts) > 14 or any(not re.fullmatch(r"[0-9A-Fa-f?]{2}", part) for part in parts):
                raise ValueError("参数为前缀掩码，如 41 / A?:??，empty 匹配无参数，* 匹配任意参数")
        state_assignments(rule.condition)
        state_assignments(rule.sets)
        if rule.action not in {"reply", "none", "abort"}:
            raise ValueError("动作应为 reply / none / abort")
        if not 0 <= rule.delay_ms <= 60000 or not 0 <= rule.nth <= 1000000:
            raise ValueError("延迟为0–60000ms；第N次为0–1000000（0代表每次）")
        if rule.target not in {"origin", "broadcast"} and not re.fullmatch(r"(?:0x)?[0-9a-fA-F]", rule.target, re.I):
            raise ValueError("回复目标应为 origin / broadcast 或十六进制 LA")
        if rule.action == "abort" and rule.abort_reason.upper() not in {f"{n:02X}" for n in range(6)}:
            raise ValueError("Feature Abort 原因为00–05")
        if rule.action == "reply":
            unknown = set(re.findall(r"\{([^{}]+)\}", rule.response)) - TOKENS
            if unknown:
                raise ValueError("未知替换字段：" + ", ".join(sorted(unknown)))
            sample = re.sub(r"\{[^{}]+\}", "00", rule.response)
            if "{" in sample or "}" in sample or not hex_bytes(sample) or len(hex_bytes(sample)) > 15:
                raise ValueError("回复应包含 Opcode，可使用90:{power}等模板")
        return rule

    def to_dict(self):
        return asdict(self)


def legacy_rules(text):
    rules = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|", 2)
        if len(parts) != 3:
            raise ValueError(f"旧规则第{number}行应为 Opcode|目标|回复")
        opcode, target, response = (part.strip() for part in parts)
        rules.append(SimulationRule.from_dict(dict(id=f"legacy-{number}", name=f"旧规则第{number}行", opcode=opcode,
            destination="*", target="broadcast" if target.lower() == "f" else target,
            action="none" if response.lower() in {"", "none", "-"} else "reply", response=response)))
    return rules


@dataclass(frozen=True)
class SimulationDecision:
    label: str
    frames: tuple = ()
    delay_ms: int = 0


class SimulationRuntime:
    def __init__(self, rules=()):
        self.rules = tuple(rules)
        self.counts = {}

    def evaluate(self, frame, config, state):
        source, destination = frame[0] >> 4, frame[0] & 15
        if len(frame) < 2 or source == config.own or destination not in (config.own, 15):
            return SimulationDecision("非本角色报文 / Polling，忽略")
        opcode, params = frame[1], frame[2:]
        for rule in self.rules:
            if not rule.enabled or not address_matches(rule.source, source, config.own) or not address_matches(rule.destination, destination, config.own):
                continue
            if rule.opcode != "*" and int(rule.opcode, 16) != opcode:
                continue
            if rule.params == "empty" and params:
                continue
            if rule.params not in {"*", "empty"}:
                pattern = rule.params.replace(":", "").upper()
                actual = "".join(f"{n:02X}" for n in params)
                if len(actual) < len(pattern) or any(p != "?" and p != a for p, a in zip(pattern, actual)):
                    continue
            if any(getattr(state, key) != value for key, value in state_assignments(rule.condition).items()):
                continue
            count = self.counts.get(rule.id, 0) + 1
            self.counts[rule.id] = count
            label = f"{rule.name}（命中 {count} 次）"
            if rule.nth and count != rule.nth:
                return SimulationDecision(label + f"；仅第{rule.nth}次动作，本次不回复")
            for key, value in state_assignments(rule.sets).items():
                setattr(state, key, value)
            if rule.action == "none":
                return SimulationDecision(label + "；不回复")
            target = source if rule.target == "origin" else 15 if rule.target == "broadcast" else int(rule.target, 16)
            if rule.action == "abort":
                if destination == 15:
                    return SimulationDecision(label + "；广播不生成 Feature Abort")
                target = source
                payload = [0, opcode, int(rule.abort_reason, 16)]
            else:
                tokens = {"power": [state.power], "volume": [state.audio_status], "level": [state.volume],
                    "audio_status": [state.audio_status], "mute": [128 if state.mute else 0], "version": [config.version],
                    "vendor": list(config.vendor.to_bytes(3, "big")), "physical": list(config.physical.to_bytes(2, "big")),
                    "type": [{"x": 0, "r": 1, "t": 3, "p": 4, "a": 5}[config.role]],
                    "language": list(config.language.encode("ascii")), "osd": list(config.osd.encode("ascii", errors="replace")[:14]),
                    "source": [source], "opcode": [opcode], "params": list(params)}
                expanded = rule.response
                for key, value in tokens.items():
                    expanded = expanded.replace("{" + key + "}", ":".join(f"{n:02X}" for n in value))
                payload = hex_bytes(expanded)
            if not payload or len(payload) > 15:
                raise ValueError(f"{rule.name} 的回复展开后应为1–15字节（含Opcode）")
            return SimulationDecision(label, (tuple([(config.own << 4) | target, *payload]),), rule.delay_ms)
        return self.builtin(source, destination, opcode, params, config, state) if config.auto_reply else SimulationDecision("内置回复已关闭")

    @staticmethod
    def builtin(source, destination, opcode, params, config, state):
        def answer(code, values=(), broadcast=False, label="内置回复"):
            return SimulationDecision(label, (tuple([(config.own << 4) | (15 if broadcast else source), code, *values]),))
        no_operand = {0x8F, 0x46, 0x8C, 0x9F, 0x83, 0x91, 0x85, 0x71, 0x7D, 0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0x04, 0x0D, 0x36, 0x45}
        if opcode in no_operand and params:
            return SimulationDecision("操作数长度不符，内置规则不回复")
        # Direct-only queries sent as broadcasts must not produce replies.
        if destination == 15 and opcode not in {0x85, 0x36, 0x72, 0x82}:
            return SimulationDecision("广播寻址不适用，内置规则不回复")
        if opcode == 0x8F:
            return answer(0x90, [state.power])
        if opcode == 0x46:
            return answer(0x47, list(config.osd.encode("ascii", errors="replace")[:14]))
        if opcode == 0x8C:
            return answer(0x87, config.vendor.to_bytes(3, "big"), True)
        if opcode == 0x9F:
            return answer(0x9E, [config.version])
        if opcode == 0x8D and len(params) == 1 and params[0] in (0, 1, 2):
            if params[0] != 2:
                state.menu_active = params[0] == 0
            return answer(0x8E, [0 if state.menu_active else 1])
        if opcode == 0x83:
            return answer(0x84, [*config.physical.to_bytes(2, "big"), {"x": 0, "r": 1, "t": 3, "p": 4, "a": 5}[config.role]], True)
        if opcode == 0x91 and config.role == "x":
            return answer(0x32, config.language.encode("ascii"), True)
        if opcode == 0x85 and state.active_source:
            return answer(0x82, config.physical.to_bytes(2, "big"), True)
        if opcode == 0x71 and config.role == "a":
            return answer(0x7A, [state.audio_status])
        if opcode == 0x7D and config.role == "a":
            return answer(0x7E, [int(state.audio_mode)])
        if opcode == 0x70 and config.role == "a" and len(params) in (0, 2):
            state.audio_mode = bool(params)
            return answer(0x72, [int(state.audio_mode)], True)
        if config.role == "a" and opcode in (0xC3, 0xC4):
            state.arc = "initiating" if opcode == 0xC3 else "terminating"
            return answer(0xC0 if opcode == 0xC3 else 0xC5)
        if config.role == "x" and opcode in (0xC0, 0xC5):
            state.arc = "initiated" if opcode == 0xC0 else "terminated"
            return answer(0xC1 if opcode == 0xC0 else 0xC2)
        if config.role == "a" and opcode in (0xC1, 0xC2):
            state.arc = "initiated" if opcode == 0xC1 else "terminated"
        if opcode == 0x36:
            state.power = 1
        elif opcode in (0x04, 0x0D) and config.role == "x":
            state.power = 0
        elif opcode == 0x72 and len(params) == 1 and params[0] in (0, 1):
            state.audio_mode = bool(params[0])
        elif opcode == 0x82 and len(params) == 2:
            state.active_source = params == list(config.physical.to_bytes(2, "big"))
        elif opcode == 0x44 and params:
            key = params[0]
            if len(params) == 1 and config.role == "a" and key in (0x41, 0x42, 0x43, 0x65, 0x66):
                if key in (0x41, 0x42):
                    state.volume = max(0, min(100, state.volume + (1 if key == 0x41 else -1)))
                else:
                    state.mute = not state.mute if key == 0x43 else key == 0x65
                return answer(0x7A, [state.audio_status])
            if len(params) == 1 and key in (0x40, 0x6B, 0x6C, 0x6D):
                state.power = (0 if state.power else 1) if key in (0x40, 0x6B) else int(key == 0x6C)
        return SimulationDecision("状态更新 / 无回复")


class SimulationSender:
    """One reply worker; stopping discards pending jobs, never touches Tk."""
    def __init__(self, send, complete):
        self._send, self._complete = send, complete
        self._condition = threading.Condition()
        self._jobs = []
        self._serial = 0
        self._generation = 0
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="cec-role-replies", daemon=True)
        self._thread.start()

    def submit(self, frames, delay_ms, session, tag):
        with self._condition:
            if self._closed:
                return
            self._serial += 1
            heapq.heappush(self._jobs, (time.monotonic() + delay_ms / 1000, self._serial, frames, session, self._generation, tag))
            self._condition.notify_all()

    def cancel(self):
        with self._condition:
            tags = [item[-1] for item in self._jobs]
            self._generation += 1
            self._jobs.clear()
            self._condition.notify_all()
            return tags

    def close(self):
        with self._condition:
            self._closed = True
            self._generation += 1
            self._jobs.clear()
            self._condition.notify_all()

    def _run(self):
        while True:
            with self._condition:
                while not self._closed:
                    if not self._jobs:
                        self._condition.wait()
                        continue
                    remaining = self._jobs[0][0] - time.monotonic()
                    if remaining > 0:
                        self._condition.wait(remaining)
                        continue
                    _, _, frames, session, generation, tag = heapq.heappop(self._jobs)
                    break
                if self._closed:
                    return
            try:
                results = [self._send(frame, session, lambda: not self._closed and generation == self._generation) for frame in frames]
                self._complete(tag, frames, results, None)
            except Exception as exc:
                self._complete(tag, frames, [], str(exc))
