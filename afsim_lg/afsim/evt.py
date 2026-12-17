"""解析 AFSIM 事件输出（.evt）文件。

实测格式要点：
- 时间戳有两种写法：`300.00000`（秒）和 `00:02:10.0`（h:m:s）。
- 长消息用行尾反斜杠续行，按行解析前必须先合并。
- 平台阵营只在 `PLATFORM_ADDED` 事件里出现，按阵营过滤事件依赖它。
"""

import copy
import re
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

# 行首时间戳（秒或 h:m:s）+ 全大写事件名 + 其余消息
RECORD_RE = re.compile(r"^(\d+(?::\d+){0,2}(?:\.\d+)?)\s+([A-Z][A-Z0-9_]*)\b\s*(.*)$")
SIDE_RE = re.compile(r"Side:\s*([A-Za-z_]+)")
RESULT_RE = re.compile(r"Result:\s*([A-Za-z_]+)")
# PLATFORM_BROKEN 带平台类型：导弹自毁也会打这条事件，必须按类型过滤
BROKEN_TYPE_RE = re.compile(r"Type:\s*([A-Za-z_]+)")
# 干扰效果：J/S 比和干扰距离，验收关心的是压制强度而不是次数
JAMMING_JS_RE = re.compile(r"Noise_J/N:\s*(-?[\d.]+)")
JAMMING_RANGE_RE = re.compile(r"Xmtr->Rcvr:\s*Range:\s*([\d.]+)\s*km")
# 通信：System 是通信系统名，Number 是同一条消息收发配对的唯一编号
MESSAGE_SYSTEM_RE = re.compile(r"System:\s*([A-Za-z_][A-Za-z0-9_]*)")
MESSAGE_NUMBER_RE = re.compile(r"Number:\s*(\d+)")
# 航迹消息的类型与航迹编号：同 Number 只证明是同一封消息，Type/TrackId
# 才证明这条链路共享的是航迹而不是其他数据
MESSAGE_TYPE_RE = re.compile(r"Type:\s*(\S+)")
MESSAGE_TRACK_ID_RE = re.compile(r"TrackId:\s*(\S+)")
SOURCE_TRACK_ID_RE = re.compile(r"Source_TrackId:\s*(\S+)")
# 传感器开关机：事件形如 `<平台> Sensor: radar Type: ...`
SENSOR_RE = re.compile(r"Sensor:\s*([A-Za-z_][A-Za-z0-9_]*)")
# 检测尝试：距离、信噪比、检测概率三项合起来才能判断雷达性能
# 雷达是 `Xmtr/Rcvr->Tgt`，几何传感器（卫星）只有 `Rcvr->Tgt`
ATTEMPT_RANGE_RE = re.compile(r"(?:Xmtr/)?Rcvr->Tgt:\s*Range:\s*([\d.]+)\s*km")
# 排除 S/(N+C+J) 这种带括号的同类字段，只取真正的 S/N
ATTEMPT_SNR_RE = re.compile(r"(?<![\w/])S/N:\s*(-?[\d.]+)")
# 含干扰的信噪比：干扰是否生效只能看这个字段，S/N 里不含 J
ATTEMPT_SNR_J_RE = re.compile(r"S/\(N\+C\+J\):\s*(-?[\d.]+)")
ATTEMPT_PD_RE = re.compile(r"\bPd:\s*([\d.]+)")
ATTEMPT_DETECTED_RE = re.compile(r"\bDetected:\s*(\d)")
# 交战编号：间瞄的 WEAPON_FIRED 目标是 <NO-TARGET>（按坐标齐射），
# 只能靠 Engagement 把发射与命中配成一对
ENGAGEMENT_RE = re.compile(r"Engagement:\s*(\d+)")
# 武器脱靶量：近炸引信命中包线内但 Pk 抽样未过时，AFSIM 报 WEAPON_MISSED + Miss_Distance
MISS_DISTANCE_RE = re.compile(r"Miss_Distance:\s*([\d.]+)\s*m")
# 接收机位置：`Rcvr: Type: ... LLA: 34:00:00.00n 119:00:00.00e 561000.00 m`
RECEIVER_LLA_RE = re.compile(
    r"Rcvr:.*?LLA:\s*(\d+):(\d+):([\d.]+)([nNsS])\s+"
    r"(\d+):(\d+):([\d.]+)([eEwW])\s+(-?[\d.]+)\s*m"
)
BM_CUE_RE = re.compile(
    r"^(?P<sensor_type>\w+)\s+(?P<actor>\S+)\s+\((?P<actor_side>\w+)\)\s+"
    r"(?P<target>\S+)\s+\((?P<target_side>\w+)\)\s+"
    r"(?P<assigning>\S+)\s+\((?P<assigning_side>\w+)\).*?TrackId:\s*(?P<track_id>\S+)"
)
BM_ASSIGNMENT_RE = re.compile(
    r"^(?P<assigned>\S+)\s+(?P<target>\S+)\s+\((?P<target_side>\w+)\)\s+"
    r"(?P<assigning>\S+)\s+\((?P<assigning_side>\w+)\)\s+TrackId:\s*(?P<track_id>\S+).*?"
    r"Start_Time:\s*(?P<start_time>\S+)\s+(?P<assign_type>\w+).*?"
    r"Sensor_Type:\s*(?P<sensor_type>\w+)\s+Weapon_Type:\s*(?P<weapon_type>\w+).*?"
    r"Source_TrackId:\s*(?P<source_track_id>\S+)\s+(?P<doctrine>\S+)"
)
BM_STATUS_RE = re.compile(
    r"^(?P<status>Wilco|Firing|Havco)(?:\s+(?P<outcome>Success|Failure))?\s+"
    r"(?P<asset>\S+)\s+(?P<target>\S+)\s+\((?P<target_side>\w+)\)\s+"
    r"(?P<assigning>\S+)\s+\((?P<assigning_side>\w+)\)\s+TrackId:\s*(?P<track_id>\S+).*?"
    r"Start_Time:\s*(?P<start_time>\S+).*?Weapon_Type:\s*(?P<weapon_type>\w+)"
)
BM_CANTCO_RE = re.compile(
    r"^(?P<assignee>\S+)\s+(?P<target>\S+)\s+\((?P<target_side>\w+)\)\s+"
    r"(?P<assigning>\S+)\s+\((?P<assigning_side>\w+)\)"
    r"(?:\s+TrackId:\s*(?P<track_id>\S+))?"
)
BM_REASON_RE = re.compile(r"mReason:\s*(.+?)(?:\s+SourceTrackId:|\s*$)")
FIRE_REQUEST_RE = re.compile(
    r"^(?P<actor>\S+)\s+(?P<target>\S+)\s+Weapon:\s*(?P<weapon>\S+)\s+"
    r"Target_Track:\s*(?P<track_id>\S+)\s+Quantity:\s*(?P<quantity>\d+)"
)


def _dms_to_deg(deg: str, minute: str, second: str, hemi: str) -> float:
    """DMS → 十进制度；南纬/西经取负。"""
    value = int(deg) + int(minute) / 60.0 + float(second) / 3600.0
    return -value if hemi.lower() in {"s", "w"} else value
# 明细上限：长时长多目标场景的 evt 可能有几十万条，留太多会撑爆 checkpoint
MAX_DETAILS = 2000


# 弹丸平台类型：自毁/起爆不是战果，统计 kills 时要排除。
# 间瞄弹丸的类型名与武器同名（AFSIM 的硬约束），所以这里列的是射表 key。
PROJECTILE_TYPES = frozenset(
    {
        "MISSILE",
        "GUN_SHELL",
        "ARTY_152",
        "ARTY_155",
        "ROCKET_107",
        "ROCKET_122",
        "ROCKET_220",
        "ROCKET_300",
        "MORTAR_60",
        "MORTAR_120",
        "ATGM_MISSILE",
        "ARM_MISSILE",
        "TBM_MISSILE",
        "COOP_MISSILE",
    }
)


def _int_metric(pattern: re.Pattern, text: str) -> int | None:
    """取一个整数指标，缺失时返回 None。"""
    match = pattern.search(text)
    return int(match.group(1)) if match else None


def _metric(pattern: re.Pattern, text: str) -> float | None:
    """取一个数值指标，缺失时返回 None 而不是 0，避免把“没有”当成“零”。"""
    match = pattern.search(text)
    return float(match.group(1)) if match else None


@dataclass
class EvtSummary:
    """一个 evt 文件的聚合结果。"""

    path: str = ""
    last_time_sec: float = 0.0
    counts: Counter = field(default_factory=Counter)
    platform_sides: dict[str, str] = field(default_factory=dict)
    platform_types: dict[str, str] = field(default_factory=dict)
    track_updates: list[dict] = field(default_factory=list)
    detections: list[dict] = field(default_factory=list)
    sensor_detections: list[dict] = field(default_factory=list)
    fires: list[dict] = field(default_factory=list)
    hits: list[dict] = field(default_factory=list)
    misses: list[dict] = field(default_factory=list)
    kills: list[dict] = field(default_factory=list)
    # 传感器开关机明细：EMCON 必须能区分开局关闭与触发后开启
    sensor_events: list[dict] = field(default_factory=list)
    # 干扰、通信、检测尝试三类明细：军工场景的成败靠这些指标判断，
    # 只看 fire/hit 覆盖不到 CNI 与 EW 领域
    jammings: list[dict] = field(default_factory=list)
    messages: list[dict] = field(default_factory=list)
    detect_attempts: list[dict] = field(default_factory=list)
    bm_cues: list[dict] = field(default_factory=list)
    bm_assignments: list[dict] = field(default_factory=list)
    bm_statuses: list[dict] = field(default_factory=list)
    bm_cantcos: list[dict] = field(default_factory=list)
    fire_requests: list[dict] = field(default_factory=list)
    # 按平台记尝试次数：混编场景里卫星与地面雷达都在探测，验收要能分开算
    attempts_by_actor: Counter = field(default_factory=Counter)
    # 真正被判定为“探测到”的尝试次数与首末时刻。明细列表有上限（MAX_DETAILS），
    # 大场景会截断，所以计数单独累加——卫星覆盖窗口就是靠这两个数验证的。
    detected_attempts: int = 0
    terrain_masked_attempts: int = 0
    first_detected_sec: float | None = None
    last_detected_sec: float | None = None
    # 首条探测尝试里接收机的真实位置（DMS 解出来的 lat/lon/alt）；
    # 卫星验收用它核对星下点与轨道高度，比只看“有没有事件”强
    receiver_lla: dict | None = None
    parse_errors: int = 0

    def to_dict(self) -> dict:
        """转换为可 JSON 序列化的字典。"""
        return {
            "path": self.path,
            "last_time_sec": self.last_time_sec,
            "counts": dict(self.counts),
            "platform_sides": self.platform_sides,
            "platform_types": self.platform_types,
            "track_updates": self.track_updates,
            "detections": self.detections,
            "sensor_detections": self.sensor_detections,
            "fires": self.fires,
            "hits": self.hits,
            "misses": self.misses,
            "kills": self.kills,
            "sensor_events": self.sensor_events,
            "jammings": self.jammings,
            "messages": self.messages,
            "detect_attempts": self.detect_attempts,
            "bm_cues": self.bm_cues,
            "bm_assignments": self.bm_assignments,
            "bm_statuses": self.bm_statuses,
            "bm_cantcos": self.bm_cantcos,
            "fire_requests": self.fire_requests,
            "attempts_by_actor": dict(self.attempts_by_actor),
            "detected_attempts": self.detected_attempts,
            "terrain_masked_attempts": self.terrain_masked_attempts,
            "first_detected_sec": self.first_detected_sec,
            "last_detected_sec": self.last_detected_sec,
            "receiver_lla": self.receiver_lla,
            "parse_errors": self.parse_errors,
        }


def time_to_seconds(value: str) -> float:
    """把 `h:m:s` 或纯秒数转换成秒。

    Args:
        value: evt 行首的时间戳文本。

    Returns:
        对应的秒数。
    """
    if ":" in value:
        parts = [float(p) for p in value.split(":")]
        # 从高位向低位折叠：h:m:s → h*3600 + m*60 + s，纯秒数直接返回
        seconds = 0.0
        for part in parts:
            seconds = seconds * 60 + part
        return seconds
    return float(value)


def read_records(text: str) -> tuple[list[str], int]:
    """把续行合并成完整记录。

    反斜杠结尾表示消息未结束；空行结束当前记录，不参与拼接。合并用列表收拢
    再一次性 `join`，避免逐行做字符串拼接——217 MB 的 evt 有 200 多万物理行，
    逐行拼接的开销比正则匹配本身还大。

    Args:
        text: evt 文件全文。

    Returns:
        记录列表与解析失败计数。
    """
    records: list[str] = []
    # 这里只负责合并续行；无法解析的记录由 parse_evt 按正则失败计数
    parse_errors = 0
    buffer: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            # 空行是记录分隔符：残留缓冲先落盘，保持与原实现一致
            if buffer:
                records.append(" ".join(buffer))
                buffer = []
            continue
        if line.endswith("\\"):
            buffer.append(line[:-1].strip())
            continue
        chunk = line.strip()
        if buffer:
            buffer.append(chunk)
            records.append(" ".join(buffer))
            buffer = []
        else:
            records.append(chunk)
    if buffer:
        records.append(" ".join(buffer))
    return records, parse_errors


# 解析缓存：一次任务里同一 evt 会被主链路与入库/同步各解析一次，保留最近几份
# 结果即可覆盖「生成 → 落库」与「批量重建索引」两种重复解析场景。
_CACHE_LIMIT = 3
_CACHE: "OrderedDict[tuple[str, int, int], EvtSummary]" = OrderedDict()
_CACHE_LOCK = threading.Lock()


def parse_evt(path: Path) -> EvtSummary:
    """解析 evt 文件并统计关键事件（同一文件只读一次盘）。

    长时长多平台场景的 evt 可达 200 MB 以上，单次解析约 4 s；而一次任务里
    主链路（生成）与入库/同步（`payload_from_run`）会各解析一次同一文件。
    这里按「绝对路径 + 文件大小 + 纳秒级 mtime」缓存解析结果，第二次调用直接
    复用，文件被重写则自动失效。返回对象是缓存副本，调用方可随意改动。

    Args:
        path: evt 文件路径。

    Returns:
        事件计数、平台阵营映射与交战明细。
    """
    key = _cache_key(path)
    if key is not None:
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
            if cached is not None:
                _CACHE.move_to_end(key)
                return copy.deepcopy(cached)
    summary = _parse_evt_file(path)
    if key is not None:
        with _CACHE_LOCK:
            # 缓存里存的是副本：返回值归调用方所有，改动不会污染后续复用
            _CACHE[key] = copy.deepcopy(summary)
            while len(_CACHE) > _CACHE_LIMIT:
                _CACHE.popitem(last=False)
    return summary


def clear_evt_cache() -> None:
    """清空解析缓存（测试与长跑进程显式释放内存时使用）。"""
    with _CACHE_LOCK:
        _CACHE.clear()


def _cache_key(path: Path) -> tuple[str, int, int] | None:
    """缓存键：路径、大小与纳秒级 mtime；文件不可读时返回 None（不缓存）。"""
    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path.resolve()), stat.st_size, stat.st_mtime_ns)


def _parse_evt_file(path: Path) -> EvtSummary:
    """解析 evt 文件并统计关键事件（不做缓存，缓存见 `parse_evt`）。"""

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        records, errors = read_records(handle.read())
    summary = EvtSummary(path=str(path))
    summary.parse_errors = errors
    # 去重键：detections 按 (平台, 目标)，sensor_detections 再加传感器；毁伤按被毁平台
    seen_detections: set[tuple[str, str]] = set()
    seen_sensor_detections: set[tuple[str, str, str]] = set()
    killed: set[str] = set()

    for record in records:
        match = RECORD_RE.match(record)
        if not match:
            summary.parse_errors += 1
            continue
        time_text, event, rest = match.groups()
        timestamp = time_to_seconds(time_text)
        summary.last_time_sec = max(summary.last_time_sec, timestamp)
        summary.counts[event] += 1
        # 证据只用到前三个标记（主体、对象、武器），截断切分避免长记录上
        # 反复分配几十个 token——事件明细动辄几十万条，这里省下的是主要耗时
        tokens = rest.split(None, 3)
        if not tokens:
            continue

        if event == "PLATFORM_ADDED":
            # 消息形如 "<平台名> ... Side: blue"，阵营只在这里出现
            side = SIDE_RE.search(rest)
            if side:
                summary.platform_sides[tokens[0]] = side.group(1).lower()
            platform_type = BROKEN_TYPE_RE.search(rest)
            if platform_type:
                summary.platform_types[tokens[0]] = platform_type.group(1)
        elif event == "BM_SENSOR_CUE":
            match = BM_CUE_RE.match(rest)
            if match and len(summary.bm_cues) < MAX_DETAILS:
                summary.bm_cues.append({"time": timestamp, **match.groupdict()})
        elif event == "BM_ASSIGNMENT_CREATION":
            match = BM_ASSIGNMENT_RE.match(rest)
            if match and len(summary.bm_assignments) < MAX_DETAILS:
                data = match.groupdict()
                # WsfBMEventResults 把 assigning platform 打印两次；被分配平台以
                # TrackId 前缀 <platform>:<n> 为准（P0 探针已证实）。
                assigned_platform = data["track_id"].split(":", 1)[0]
                data["assigned_platform"] = assigned_platform
                data["assigned"] = assigned_platform
                summary.bm_assignments.append({"time": timestamp, **data})
        elif event == "BM_ASSIGNMENT_STATUS":
            match = BM_STATUS_RE.match(rest)
            if match and len(summary.bm_statuses) < MAX_DETAILS:
                summary.bm_statuses.append({"time": timestamp, **match.groupdict()})
        elif event == "BM_CANTCO_ASSIGNMENT":
            match = BM_CANTCO_RE.match(rest)
            if match and len(summary.bm_cantcos) < MAX_DETAILS:
                item = {"time": timestamp, **match.groupdict()}
                reason = BM_REASON_RE.search(rest)
                item["reason"] = reason.group(1).strip() if reason else ""
                summary.bm_cantcos.append(item)
        elif event == "WEAPON_FIRE_REQUESTED":
            match = FIRE_REQUEST_RE.match(rest)
            if match and len(summary.fire_requests) < MAX_DETAILS:
                summary.fire_requests.append({"time": timestamp, **match.groupdict()})
        elif event in {"LOCAL_TRACK_INITIATED", "LOCAL_TRACK_UPDATED"} and len(tokens) >= 2:
            source = SOURCE_TRACK_ID_RE.search(rest)
            if len(summary.track_updates) < MAX_DETAILS:
                summary.track_updates.append(
                    {
                        "time": timestamp,
                        "actor": tokens[0],
                        "target": tokens[1],
                        "source_track_id": source.group(1) if source else "",
                        "event": event,
                    }
                )
        elif event == "SENSOR_TRACK_INITIATED" and len(tokens) >= 2:
            # 旧 detections 仍按 (平台, 目标) 去重，保持既有检测计数口径；
            # sensor_detections 额外保留传感器维度，供 ESM 专属因果验收使用。
            sensor_match = SENSOR_RE.search(rest)
            sensor = sensor_match.group(1) if sensor_match else ""
            sensor_key = (tokens[0], tokens[1], sensor)
            if sensor_key in seen_sensor_detections:
                continue
            seen_sensor_detections.add(sensor_key)
            record = {
                "time": timestamp,
                "actor": tokens[0],
                "target": tokens[1],
                "sensor": sensor,
                "track_id": (
                    MESSAGE_TRACK_ID_RE.search(rest).group(1)
                    if MESSAGE_TRACK_ID_RE.search(rest)
                    else ""
                ),
            }
            summary.sensor_detections.append(record)
            pair = (tokens[0], tokens[1])
            if pair not in seen_detections:
                seen_detections.add(pair)
                summary.detections.append(record.copy())
        elif event in {"SENSOR_TURNED_ON", "SENSOR_TURNED_OFF"}:
            sensor = SENSOR_RE.search(rest)
            summary.sensor_events.append(
                {
                    "time": timestamp,
                    "actor": tokens[0],
                    "sensor": sensor.group(1) if sensor else "",
                    "state": "on" if event == "SENSOR_TURNED_ON" else "off",
                }
            )
        elif event == "WEAPON_FIRED" and len(tokens) >= 2:
            summary.fires.append(
                {
                    "time": timestamp,
                    "actor": tokens[0],
                    "target": tokens[1],
                    # 第三个 token 才是武器名，部分记录可能没有
                    "weapon": tokens[2] if len(tokens) > 2 else "",
                    "engagement": _int_metric(ENGAGEMENT_RE, rest),
                }
            )
        elif event == "WEAPON_HIT" and len(tokens) >= 2:
            result = RESULT_RE.search(rest)
            hit = {
                "time": timestamp,
                "actor": tokens[0],
                "target": tokens[1],
                "result": result.group(1) if result else "",
                "engagement": _int_metric(ENGAGEMENT_RE, rest),
                "miss_distance_m": _metric(MISS_DISTANCE_RE, rest),
            }
            summary.hits.append(hit)
            # 命中不等于毁伤：只有 Result 为 KILLED/DESTROYED 才计入 kills
            if hit["result"].upper() in {"KILLED", "DESTROYED"} and tokens[1] not in killed:
                killed.add(tokens[1])
                summary.kills.append(
                    {"time": timestamp, "victim": tokens[1], "killer": tokens[0]}
                )
        elif event == "WEAPON_MISSED" and len(tokens) >= 2:
            result = RESULT_RE.search(rest)
            summary.misses.append(
                {
                    "time": timestamp,
                    "actor": tokens[0],
                    "target": tokens[1],
                    "result": result.group(1) if result else "",
                    "engagement": _int_metric(ENGAGEMENT_RE, rest),
                    "miss_distance_m": _metric(MISS_DISTANCE_RE, rest),
                }
            )
        elif event == "PLATFORM_BROKEN" and tokens[0] not in killed:
            broken_type = BROKEN_TYPE_RE.search(rest)
            # 导弹飞到寿命尽头、炮弹起爆也会 PLATFORM_BROKEN，那是自毁不是战果；
            # 不排除的话“摧毁”数会随弹量虚高
            if broken_type and broken_type.group(1).upper() in PROJECTILE_TYPES:
                continue
            killed.add(tokens[0])
            # 平台损坏事件不带攻击者，killer 留空，检查时只按受害者阵营匹配
            summary.kills.append({"time": timestamp, "victim": tokens[0], "killer": ""})
        elif event == "JAMMING_ATTEMPT" and len(tokens) >= 2:
            # 前两个 token 是干扰机与被干扰平台；J/S 比才是压制效果的度量
            if len(summary.jammings) < MAX_DETAILS:
                summary.jammings.append(
                    {
                        "time": timestamp,
                        "jammer": tokens[0],
                        "victim": tokens[1],
                        "js_db": _metric(JAMMING_JS_RE, rest),
                        "range_km": _metric(JAMMING_RANGE_RE, rest),
                    }
                )
        elif event in {"MESSAGE_TRANSMITTED", "MESSAGE_RECEIVED"}:
            # Number 对同一条消息的收发两端一致，可用它算送达率
            if len(summary.messages) < MAX_DETAILS:
                system_match = MESSAGE_SYSTEM_RE.search(rest)
                number = _metric(MESSAGE_NUMBER_RE, rest)
                message_type = MESSAGE_TYPE_RE.search(rest)
                track_id = MESSAGE_TRACK_ID_RE.search(rest)
                summary.messages.append(
                    {
                        "time": timestamp,
                        "actor": tokens[0],
                        "system": system_match.group(1) if system_match else "",
                        "number": int(number) if number is not None else 0,
                        "type": message_type.group(1) if message_type else "",
                        "track_id": track_id.group(1) if track_id else "",
                        "direction": (
                            "tx" if event == "MESSAGE_TRANSMITTED" else "rx"
                        ),
                    }
                )
        elif event == "SENSOR_DETECTION_ATTEMPT" and len(tokens) >= 2:
            # 每次尝试都带距离/信噪比/检测概率，是雷达性能验收的唯一来源
            detected = _metric(ATTEMPT_DETECTED_RE, rest)
            summary.attempts_by_actor[tokens[0]] += 1
            if summary.receiver_lla is None:
                lla = RECEIVER_LLA_RE.search(rest)
                if lla:
                    summary.receiver_lla = {
                        "actor": tokens[0],
                        "lat": round(_dms_to_deg(*lla.group(1, 2, 3, 4)), 5),
                        "lon": round(_dms_to_deg(*lla.group(5, 6, 7, 8)), 5),
                        "alt_m": round(float(lla.group(9)), 1),
                        "time": timestamp,
                    }
            if "Rcvr_Masked_By_Terrain" in rest or "Xmtr_Masked_By_Terrain" in rest:
                summary.terrain_masked_attempts += 1
            if detected:
                summary.detected_attempts += 1
                if summary.first_detected_sec is None:
                    summary.first_detected_sec = timestamp
                summary.last_detected_sec = timestamp
            if len(summary.detect_attempts) < MAX_DETAILS:
                sensor_match = SENSOR_RE.search(rest)
                summary.detect_attempts.append(
                    {
                        "time": timestamp,
                        "actor": tokens[0],
                        "target": tokens[1],
                        "sensor": sensor_match.group(1) if sensor_match else "",
                        "range_km": _metric(ATTEMPT_RANGE_RE, rest),
                        "snr_db": _metric(ATTEMPT_SNR_RE, rest),
                        "snr_j_db": _metric(ATTEMPT_SNR_J_RE, rest),
                        "pd": _metric(ATTEMPT_PD_RE, rest),
                        "detected": bool(detected),
                    }
                )
    return summary


ORBIT_STATE_RE = re.compile(
    r"ORBIT_STATE\s+(\S+)\s+(-?[\d.]+(?:[eE][-+]?\d+)?)\s+"
    r"(-?[\d.]+(?:[eE][-+]?\d+)?)\s+(-?[\d.]+(?:[eE][-+]?\d+)?)\s+"
    r"(-?[\d.]+(?:[eE][-+]?\d+)?)"
)
# 每颗星的遥测样本上限：3600 s 场景按 60 s 取样是 60 条，够判周期与高度极值，
# 再长的场景按等间隔抽稀，避免长航时把 manifest 撑大
MAX_ORBIT_SAMPLES = 240


def parse_orbit_states(text: str) -> dict[str, list[dict]]:
    """从 mission 标准输出里取卫星遥测（星下点 + 高度）。

    卫星平台类型自带 `orbit_telemetry` 处理器，每 60 s 打印一行
    `ORBIT_STATE <平台> <时刻> <纬度> <经度> <高度km>`。evt 里只有探测事件
    的接收机坐标，卫星飞越无目标海域时拿不到样本，这行是唯一稳定的取样
    通道——星下点、轨道高度、倾角三项检查都建立在它之上。

    Args:
        text: mission 进程的标准输出。

    Returns:
        平台名到样本列表的映射，样本按时间升序。
    """
    samples: dict[str, list[dict]] = {}
    for match in ORBIT_STATE_RE.finditer(text):
        name = match.group(1)
        samples.setdefault(name, []).append(
            {
                "time": round(float(match.group(2)), 1),
                "lat": round(float(match.group(3)), 5),
                "lon": round(float(match.group(4)), 5),
                "alt_km": round(float(match.group(5)), 1),
            }
        )
    for name, items in samples.items():
        items.sort(key=lambda item: item["time"])
        if len(items) > MAX_ORBIT_SAMPLES:
            # 等间隔抽稀，保留首尾：极值与首点都在，样本量可控
            step = len(items) / MAX_ORBIT_SAMPLES
            thinned = [items[int(index * step)] for index in range(MAX_ORBIT_SAMPLES)]
            thinned[-1] = items[-1]
            samples[name] = thinned
    return samples


# mission 标准输出里的空中平台周期遥测，例如：
# AIR_TELEM 4 name=red_go lat=30.0074 lon=120 alt=8000 speed=205.778 heading=0
AIR_TELEM_RE = re.compile(
    r"AIR_TELEM\s+"
    r"(-?[\d.]+(?:[eE][-+]?\d+)?)\s+"
    r"name\s*=\s*(\S+)\s+"
    r"lat\s*=\s*(-?[\d.]+(?:[eE][-+]?\d+)?)\s+"
    r"lon\s*=\s*(-?[\d.]+(?:[eE][-+]?\d+)?)\s+"
    r"alt\s*=\s*(-?[\d.]+(?:[eE][-+]?\d+)?)\s+"
    r"speed\s*=\s*(-?[\d.]+(?:[eE][-+]?\d+)?)\s+"
    r"heading\s*=\s*(-?[\d.]+(?:[eE][-+]?\d+)?)"
)
# 与轨道遥测一致，按平台等间隔抽稀，避免长航时把 checkpoint 撑大
MAX_AIR_SAMPLES = 240


def parse_air_states(text: str) -> dict[str, list[dict]]:
    """从 mission 标准输出里取空中平台的位置、速度与航向样本。

    Args:
        text: mission 进程的标准输出。

    Returns:
        平台名到样本列表的映射，按时间升序；每个平台最多 240 条。
    """
    samples: dict[str, list[dict]] = {}
    for match in AIR_TELEM_RE.finditer(text):
        name = match.group(2)
        samples.setdefault(name, []).append(
            {
                "time": float(match.group(1)),
                "name": name,
                "lat": float(match.group(3)),
                "lon": float(match.group(4)),
                "alt_m": float(match.group(5)),
                "speed": float(match.group(6)),
                "heading": float(match.group(7)),
            }
        )
    for name, items in samples.items():
        items.sort(key=lambda item: item["time"])
        if len(items) > MAX_AIR_SAMPLES:
            step = len(items) / MAX_AIR_SAMPLES
            thinned = [items[int(index * step)] for index in range(MAX_AIR_SAMPLES)]
            thinned[-1] = items[-1]
            samples[name] = thinned
    return samples


def find_evt(run_dir: Path) -> Path | None:
    """在运行目录的 output 下取最新的非空 evt。

    Args:
        run_dir: 运行工程目录。

    Returns:
        evt 路径；没有可用文件时返回 None。
    """
    # 同一 run 目录跨轮次复用，旧 evt 可能残留，按 mtime 取最新
    candidates = sorted(
        (p for p in (run_dir / "output").glob("*.evt") if p.stat().st_size > 0),
        key=lambda p: p.stat().st_mtime,
    )
    return candidates[-1] if candidates else None
