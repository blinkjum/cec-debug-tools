"""Lossless codecs for common CEC operands, independent of Tk and the adapter."""
from dataclasses import dataclass
import re

from cec_capture_tools import check_frame_length


@dataclass(frozen=True)
class ParameterField:
    key: str
    label: str
    kind: str = "hex"
    default: str = "00"
    options: tuple = ()


def enum(key, label, options, default="00"):
    return ParameterField(key, label, "enum", default, tuple(options))


POWER = (("00", "On 开机"), ("01", "Standby 待机"), ("02", "正在开机"), ("03", "正在待机"))
ON_OFF = (("00", "Off 关闭"), ("01", "On 开启"))
ARC_STATES = (("terminated", "已终止"), ("initiating", "启动中"), ("initiated", "已启动"), ("terminating", "终止中"))
PHYSICAL = ParameterField("physical", "物理地址（如 1.0.0.0）", "physical", "1.0.0.0")
SCHEMAS = {
    0x00: (ParameterField("aborted", "被拒绝的 Opcode", "opcode", "8F"), enum("reason", "拒绝原因", (
        ("00", "不认识 Opcode"), ("01", "当前模式无法响应"), ("02", "无法提供源"),
        ("03", "操作数无效"), ("04", "拒绝请求"), ("05", "无法确定")), "04")),
    0x32: (ParameterField("language", "三字母语言", "language", "eng"),),
    0x44: (ParameterField("key", "遥控按键", "key", "41"), ParameterField("extra", "按键附加操作数（hex）", "bytes", "")),
    0x47: (ParameterField("text", "OSD 名称（ASCII）", "text", "TestTV"),),
    0x64: (enum("display", "显示控制", (("00", "默认显示"), ("40", "保持显示"), ("80", "清除显示"))),
           ParameterField("text", "OSD 文本（ASCII）", "text", "Test")),
    0x70: (enum("request", "系统音频请求", (("on", "请求开启，携带物理地址"), ("off", "请求关闭，无操作数")), "on"), PHYSICAL),
    0x72: (enum("mode", "System Audio Mode", ON_OFF, "01"),),
    0x73: (ParameterField("volume", "绝对音量 0–100 / 127", "decimal", "50"),),
    0x7A: (ParameterField("volume", "音量 0–100 / 127 未知", "decimal", "50"),
           enum("mute", "静音位", (("00", "未静音"), ("80", "静音")))),
    0x7E: (enum("mode", "System Audio Mode", ON_OFF, "01"),),
    0x80: (ParameterField("old", "原物理地址", "physical", "1.0.0.0"), ParameterField("new", "新物理地址", "physical", "2.0.0.0")),
    0x81: (PHYSICAL,), 0x82: (PHYSICAL,),
    0x84: (PHYSICAL, enum("device_type", "设备类型", (("00", "TV"), ("01", "Recorder"), ("03", "Tuner"),
            ("04", "Playback"), ("05", "Audio System"), ("06", "CEC Switch"), ("07", "Video Processor")), "05")),
    0x86: (PHYSICAL,), 0x9D: (PHYSICAL,),
    0x87: (ParameterField("vendor", "Vendor ID（6位 hex）", "vendor", "080046"),),
    0x89: (ParameterField("data", "厂商自定义数据（hex）", "bytes", "00"),),
    0x8D: (enum("menu", "菜单请求", (("00", "激活"), ("01", "停用"), ("02", "查询")), "02"),),
    0x8E: (enum("menu", "菜单状态", (("00", "已激活"), ("01", "已停用"))),),
    0x90: (enum("power", "电源状态", POWER),),
    0x9E: (enum("version", "CEC 版本", (("04", "CEC 1.3a"), ("05", "CEC 1.4"), ("06", "CEC 2.0")), "05"),),
    0xA0: (ParameterField("vendor", "Vendor ID（6位 hex）", "vendor", "080046"),
           ParameterField("data", "厂商载荷（hex）", "bytes", "")),
    0xA3: (ParameterField("data", "SAD 列表（每组3字节 hex）", "bytes", "09:07:07"),),
    0xA4: (ParameterField("data", "音频格式 ID（1–4字节 hex）", "bytes", "01:0A"),),
}
for _opcode in (0x04, 0x0D, 0x0B, 0x0F, 0x36, 0x45, 0x46, 0x71, 0x7D, 0x83, 0x85, 0x8C, 0x8F, 0x91, 0x9F,
                0xC0, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5):
    SCHEMAS[_opcode] = ()


def hex_bytes(text):
    parts = re.split(r"[,:\s]+", str(text).strip()) if str(text).strip() else []
    if any(not re.fullmatch(r"(?:0x)?[0-9a-fA-F]{1,2}", part, re.I) for part in parts):
        raise ValueError("十六进制字节应为 00–FF，用冒号或空格分隔")
    return [int(part, 16) for part in parts]


def physical_bytes(text):
    text = str(text).strip()
    if "." in text:
        parts = text.split(".")
        if len(parts) != 4 or any(not re.fullmatch(r"[0-9a-fA-F]", p) for p in parts):
            raise ValueError("物理地址应为 1.0.0.0 或 1000 形式")
        value = int("".join(parts), 16)
    else:
        if not re.fullmatch(r"(?:0x)?[0-9a-fA-F]{4}", text, re.I):
            raise ValueError("物理地址应为4位十六进制或4段单个 nibble")
        value = int(text, 16)
    return [value >> 8, value & 255]


def physical_text(values):
    return ".".join(f"{n:X}" for byte in values for n in (byte >> 4, byte & 15))


def encode_parameters(opcode, values):
    fields = SCHEMAS[opcode]
    result = []
    for field in fields:
        value = str(values.get(field.key, field.default))
        if opcode == 0x70:
            if field.key == "request":
                if value not in {"on", "off"}:
                    raise ValueError("系统音频请求应为 on / off")
                continue
            if values.get("request", "on") == "off":
                continue
        if opcode == 0x7A:
            if field.key == "mute":
                continue
            volume = int(value, 10)
            mute = int(values.get("mute", "00"), 16)
            if volume not in {*range(101), 127} or mute not in (0, 128):
                raise ValueError("音量应为0–100或127；静音位应为00或80")
            result.append(volume | mute)
        elif field.kind == "physical":
            result.extend(physical_bytes(value))
        elif field.kind == "vendor":
            if not re.fullmatch(r"(?:0x)?[0-9a-fA-F]{6}", value, re.I):
                raise ValueError("Vendor ID 应为6位十六进制")
            number = int(value, 16)
            result.extend((number >> 16, (number >> 8) & 255, number & 255))
        elif field.kind in {"text", "language"}:
            try:
                data = value.encode("ascii")
            except UnicodeEncodeError:
                raise ValueError("该协议字段需要 ASCII 字符") from None
            if field.kind == "language" and (len(data) != 3 or not value.isalpha()):
                raise ValueError("语言必须为3个 ASCII 字母")
            if field.kind == "text" and any(byte < 32 or byte > 126 for byte in data):
                raise ValueError("文本应为可打印 ASCII 字符")
            result.extend(data)
        elif field.kind == "bytes":
            result.extend(hex_bytes(value))
        elif field.kind == "decimal":
            number = int(value, 10)
            if opcode == 0x73 and number not in {*range(101), 127}:
                raise ValueError("绝对音量应为0–100或127")
            result.append(number)
        else:
            parsed = hex_bytes(value)
            if len(parsed) != 1:
                raise ValueError(f"{field.label} 必须为1字节")
            result.extend(parsed)
    if any(not 0 <= number <= 255 for number in result) or len(result) > 14:
        raise ValueError("参数最多14字节，每字节应为00–FF")
    check = check_frame_length(":".join(f"{n:02X}" for n in (0, opcode, *result)))
    if check["status"] == "ERROR":
        raise ValueError(check["message"])
    return result


def decode_parameters(opcode, params):
    """Only synchronize fields when they re-encode to exactly the original bytes."""
    fields = SCHEMAS[opcode]
    params = list(params)
    values = {field.key: field.default for field in fields}
    index = 0
    for field in fields:
        if opcode == 0x70 and field.key == "request":
            values["request"] = "off" if not params else "on"
            continue
        if opcode == 0x70 and not params:
            continue
        if opcode == 0x7A:
            if len(params) != 1:
                raise ValueError("Audio Status 应为1字节；Raw 值保持不变")
            values[field.key] = str(params[0] & 127) if field.key == "volume" else f"{params[0] & 128:02X}"
            continue
        size = 2 if field.kind == "physical" else 3 if field.kind in {"vendor", "language"} else 1
        if field.kind in {"text", "bytes"}:
            chunk = params[index:]
            values[field.key] = bytes(chunk).decode("ascii") if field.kind == "text" else ":".join(f"{n:02X}" for n in chunk)
            index = len(params)
        else:
            chunk = params[index:index + size]
            if len(chunk) != size:
                raise ValueError("当前参数长度不足；Raw 值保持不变")
            if field.kind == "physical":
                values[field.key] = physical_text(chunk)
            elif field.kind == "vendor":
                values[field.key] = "".join(f"{n:02X}" for n in chunk)
            elif field.kind == "language":
                values[field.key] = bytes(chunk).decode("ascii")
            else:
                values[field.key] = str(chunk[0]) if field.kind == "decimal" else f"{chunk[0]:02X}"
            index += size
    if encode_parameters(opcode, values) != params:
        raise ValueError("当前参数含异常或额外字节；Raw 值保持不变")
    return values
