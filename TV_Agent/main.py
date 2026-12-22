"""
main.py  -  OpenSTA 타이밍 리포트 AI 비서 (Deep Agents)

새 타이밍 리포트가 도착하면(이벤트) 비서가 깨어나서
  1) 같은 내용의 리포트를 이미 처리했으면 코드가 바로 멈춘다 (중복 개입 금지, AI 호출 없음)
  2) 새 리포트면 에이전트가 기록(state.json)과 목표(goals.json)를 읽고 위반을 분석한다
  3) 셀 크기 키우기와 버퍼 삽입을 OpenSTA로 직접 시험해서, 위반을 한 번에 다 푸는 ECO 묶음을 만든다
  4) 원칙: 손이 덜 가는 방법부터. ECO -> 재합성 -> RTL 수정
     ECO로 풀리면 승인을 요청하고(ask_approval), 안 풀리면 재합성을 시험한 뒤 알리기만 한다(notify).
     고칠 게 없으면 아무것도 하지 않는다(quiet).
설계 변경(apply_eco)은 반드시 사람이 승인해야 실행된다. 숫자 요약은 AI가 아니라 코드가 출력한다.

실행
  python main.py                    폴더 감시 (inbox/*.rpt, out/cq_timing*.rpt). Ctrl+C로 종료
  python main.py --replay           inbox의 리포트를 이름 순서대로 처리하고 종료 (이벤트 재생)
  python main.py 리포트.rpt          리포트 하나만 처리
  python main.py --forget 리포트.rpt  그 리포트를 처리한 기억만 지움 (거절 이력은 유지)

  리포트 옆에 같은 이름의 .sdc / .v가 있으면 그것으로 시험하고, 없으면 cq.sdc, out/cq_netlist.v를 쓴다.
  리포트에 찍힌 클럭 주기가 SDC와 다르면 주기만 맞춘 SDC 사본(out/agent_sdc.sdc)으로 시험한다.

필요: GOOGLE_API_KEY 환경변수, docker + openroad/opensta 이미지, yosys (재합성 시험)
  Windows: WSL Ubuntu의 ~/hackathon 을 \\\\wsl.localhost 경로로 사용
  Linux  : ~/hackathon 사용 (다른 곳이면 HACKATHON_DIR 환경변수로 지정)
"""
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

from deepagents import create_deep_agent
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

# ===================================================================
# 설정
# ===================================================================
MODEL = "google_genai:gemini-3.5-flash-lite"
TOP = "Circular_Queue2"
RTL_FILE = "rtl/circular_queue.v"                 # 재합성할 RTL (~/hackathon 기준)

IS_WIN = sys.platform == "win32"
BASE = Path(__file__).resolve().parent            # goals.json, state.json 위치
if os.environ.get("HACKATHON_DIR"):
    HACK = Path(os.environ["HACKATHON_DIR"])
elif IS_WIN:
    HACK = Path(r"\\wsl.localhost\Ubuntu\home\www\hackathon")
else:
    HACK = Path.home() / "hackathon"
OUT = HACK / "out"
INBOX = HACK / "inbox"
LIB = HACK / "lib" / "nangate45_typ.lib"
DEFAULT_SDC = HACK / "cq.sdc"
DEFAULT_NETLIST = OUT / "cq_netlist.v"
GOALS = BASE / "goals.json"
STATE = BASE / "state.json"
TCL_TMP = OUT / "agent_run.tcl"                   # OpenSTA에 넘기는 스크립트
ECO_DRAFT = OUT / "eco_draft.tcl"
RUN_LOG = OUT / "run_log.jsonl"                   # 실행 기록 (제출용)
OPENSTA_LOG = OUT / "opensta_runs.log"            # OpenSTA 입력·출력 전체 (tail -F로 실시간 확인)
REPORT_VIEW = OUT / "approval_view.txt"           # 승인 화면의 경로 목록

# 이벤트마다 바뀌는 값 (run_event가 정함)
RPT = OUT / "cq_timing.rpt"
SDC = DEFAULT_SDC
NETLIST = DEFAULT_NETLIST

# 리포트 한 줄: Fanout Cap Slew Delay Time ^/v 인스턴스/핀 (셀)
STAGE_RE = re.compile(r"^\s*(\d+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+[\^v]\s+(\S+)\s+\((\w+)\)")
ECO_LINE = re.compile(r"^replace_cell\s+([\w\[\]\.]+)\s+(\w+)$")            # 셀 크기 바꾸기
BUF_LINE = re.compile(r"^insert_buffer\s+([\w\[\]\.]+)\s+(BUF_X\d+)$")      # 버퍼로 비핵심 부하 분리
INST_RE = re.compile(r"^[ \t]*([A-Za-z_]\w*)[ \t]+(\\?\S+)[ \t]*\((.*?)\);[ \t]*$", re.S | re.M)
CONN_RE = re.compile(r"\.(\w+)\s*\(([^()]*)\)")

# 거절 이유: 번호로 고르게 하고, 코드가 다음 계획과 설명에 반영한다
REJECT_CHOICES = {
    "1": ("area", "면적이 너무 늘어나요"),
    "2": ("cells", "바꾸는 셀이 너무 많아요"),
    "3": ("no_buffer", "버퍼는 넣고 싶지 않아요"),
    "4": ("simple", "설명이 잘 이해가 안 돼요"),
}
PREF_TEXT = {
    "area": "면적이 덜 느는 안을 우선",
    "cells": "바꾸는 셀이 적은 안을 우선",
    "no_buffer": "버퍼를 쓰지 않고 셀 크기 조정만",
    "simple": "용어를 풀어서 쉽게 설명",
}
GLOSSARY = [
    "slack  : 신호가 제때 도착하고 남는 시간. 음수면 늦게 도착한 것(위반)",
    "fanout : 셀 하나의 출력이 연결된 셀 개수. 많을수록 무거워서 느려짐",
    "셀 크기 키우기 : 같은 기능의 더 힘센 셀(X1 → X2)로 바꿔 빨리 끌어 줌. 면적이 늘어남",
    "버퍼   : 신호를 다시 세게 만드는 셀. 급하지 않은 연결을 버퍼 뒤로 옮겨 짐을 덜어 줌",
    "ECO    : 합성을 다시 하지 않고 일부 셀만 바꾸는 수정",
]

# 이벤트 하나 동안 쓰는 값 (run_event가 비움)
CURRENT = {}        # 판단 결과, 승인/거절, 계획·재합성·적용 사실
TRIALS = {}         # ECO 묶음 -> 승인 화면용 시험 결과 한 줄
TRIAL_VIOL = {}     # ECO 묶음 -> {(시작점, 끝점): 적용 후 slack}
TRIAL_TEXT = {}     # ECO 묶음 -> try_eco 결과 글 (같은 묶음 재시험 방지)
TRIAL_SUM = {}      # ECO 묶음 -> (적용 전 OpenSTA 요약, 적용 후 OpenSTA 요약, 위반 수 전, 위반 수 후)
PLAN_CACHE = {}     # 같은 조건의 계획 재사용


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ===================================================================
# 외부 툴 실행 (OpenSTA, Yosys)
# ===================================================================
def _run(argv: list[str], cwd: str = None, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL,            # 키보드 입력을 가져가지 못하게
                          capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))   # 우리 터미널 설정 보호


def run_shell(cmd: str, timeout: int = 900) -> tuple[int, str]:
    """~/hackathon 에서 셸 명령 실행 (Windows는 WSL로). -e: wsl이 명령을 다시 해석하지 않게 함"""
    if IS_WIN:
        r = _run(["wsl", "-d", "Ubuntu", "-e", "bash", "-lc", f"cd ~/hackathon && {cmd}"], timeout=timeout)
    else:
        r = _run(["bash", "-lc", cmd], cwd=str(HACK), timeout=timeout)
    return r.returncode, r.stdout + r.stderr


def run_opensta(tcl: str) -> str:
    """tcl을 파일로 쓰고 docker의 OpenSTA로 실행한다. 입력과 출력은 opensta_runs.log에 쌓는다."""
    TCL_TMP.write_text(tcl, encoding="utf-8")
    _, out = run_shell("docker run --rm -v $(pwd):/data openroad/opensta -exit /data/out/agent_run.tcl", 300)
    with OPENSTA_LOG.open("a", encoding="utf-8") as f:
        f.write(f"\n{'#' * 70}\n# {now()}  OpenSTA 실행\n# ---- 입력 (agent_run.tcl) ----\n{tcl}"
                f"# ---- 출력 ----\n{out}\n")
    return out


def data_path(p: Path) -> str:
    """~/hackathon 아래 파일의 컨테이너 안 경로 (/data/...)"""
    return "/data/" + p.relative_to(HACK).as_posix()


def split_before_after(log: str) -> tuple[str, str]:
    before, after = log.split("=== AFTER ===", 1)
    before = before.split("=== BEFORE ===")[-1]
    clean = lambda t: " / ".join(l.strip() for l in t.splitlines() if l.strip())
    return clean(before), clean(after)


# ===================================================================
# 라이브러리, 넷리스트
# ===================================================================
_LIB = None


def lib() -> dict:
    """라이브러리 셀 정보: {셀: {'area': 면적, 'pins': {핀: 방향}}}"""
    global _LIB
    if _LIB is None:
        text = LIB.read_text(encoding="utf-8", errors="ignore")
        parts = re.split(r'\bcell\s*\(\s*"?(\w+)"?\s*\)', text)
        _LIB = {}
        for name, body in zip(parts[1::2], parts[2::2]):
            a = re.search(r"\barea\s*:\s*([\d.]+)", body)
            pins = {}
            for pm in re.finditer(r'\bpin\s*\(\s*"?(\w+)"?\s*\)\s*\{(?=(.{0,400}))', body, re.S):
                d = re.search(r'direction\s*:\s*"?(\w+)', re.split(r"\bpin\s*\(", pm.group(2))[0])
                if d:
                    pins[pm.group(1)] = d.group(1)
            _LIB[name] = dict(area=float(a.group(1)) if a else 0.0, pins=pins)
    return _LIB


def lib_area(cell: str) -> float:
    return lib().get(cell, {}).get("area", 0.0)


def lib_pins(cell: str) -> dict:
    return lib().get(cell, {}).get("pins", {})


def cell_sizes(cell: str) -> list[str]:
    """같은 기능 셀을 구동 세기 순으로. 예: AOI22_X1 -> [AOI22_X1, AOI22_X2, AOI22_X4]"""
    base = re.sub(r"_X\d+$", "", cell)
    names = [n for n in lib() if re.fullmatch(re.escape(base) + r"_X\d+", n)]
    return sorted(names, key=lambda n: int(n.rsplit("_X", 1)[1]))


def parse_netlist(text: str) -> list[dict]:
    """넷리스트의 셀 인스턴스: 셀, 이름, 연결(핀, 넷 원문, 넷 이름, 원문 위치)"""
    insts = []
    for m in INST_RE.finditer(text):
        if m.group(1) not in lib():
            continue                                     # module 선언처럼 셀이 아닌 줄
        conns = [dict(pin=c.group(1), raw=c.group(2), net=c.group(2).strip(),
                      span=(m.start(3) + c.start(2), m.start(3) + c.end(2)))
                 for c in CONN_RE.finditer(m.group(3))]
        insts.append(dict(cell=m.group(1), name=m.group(2).strip(), conns=conns))
    return insts


_NETLIST_CELLS = None


def netlist_cells() -> dict:
    """지금 넷리스트의 {인스턴스: 셀}"""
    global _NETLIST_CELLS
    if _NETLIST_CELLS is None:
        text = NETLIST.read_text(encoding="utf-8", errors="ignore") if NETLIST.exists() else ""
        _NETLIST_CELLS = {i["name"]: i["cell"] for i in parse_netlist(text)}
    return _NETLIST_CELLS


# ===================================================================
# 리포트 읽기
# ===================================================================
def path_blocks(rpt: Path = None) -> list[list[str]]:
    """리포트의 경로 블록들 (각각 Startpoint ~ slack 줄)"""
    rpt = rpt or RPT
    if not rpt.exists():
        return []
    blocks, cur = [], None
    for l in rpt.read_text(encoding="utf-8", errors="ignore").splitlines():
        if l.startswith("Startpoint"):
            cur = [l]
            blocks.append(cur)
        elif cur is not None:
            cur.append(l)
            if re.search(r"-?[\d.]+\s+slack", l):
                cur = None
    return blocks


def parse_block(block: list[str]) -> dict:
    """경로 블록 하나 -> 시작점, 끝점, slack, 셀 단계"""
    p = dict(sp="", ep="", slack=None, stages=[])
    for l in block:
        if l.startswith("Startpoint:"):
            p["sp"] = l.split()[1]
        elif l.startswith("Endpoint:"):
            p["ep"] = l.split()[1]
        elif (m := re.search(r"(-?[\d.]+)\s+slack", l)):
            p["slack"] = float(m.group(1))
            if "VIOLATED" in l and p["slack"] >= 0:      # "-0.000 (VIOLATED)" 같은 아주 작은 위반
                p["slack"] = -0.0001
        elif (m := STAGE_RE.match(l)) and m.group(7) not in ("in", "out"):
            fanout, cap, slew, delay, _t, pin, cell = m.groups()
            p["stages"].append(dict(inst=pin.split("/")[0], cell=cell, fanout=int(fanout),
                                    cap=float(cap), slew=float(slew), delay=float(delay)))
    return p


def parse_paths(rpt: Path = None) -> list[dict]:
    return [parse_block(b) for b in path_blocks(rpt)]


def violations(rpt: Path = None, limit: float = 0.0) -> list[dict]:
    """slack이 limit보다 작은 경로 (기본 0 = setup 위반)"""
    return [p for p in parse_paths(rpt) if p["slack"] is not None and p["slack"] < limit]


def first_path_slack(rpt: Path) -> str:
    """리포트 첫 경로의 slack 글자 그대로. 예: '-0.125 (VIOLATED)'"""
    for b in path_blocks(rpt)[:1]:
        for l in b:
            if (m := re.search(r"(-?[\d.]+)\s+slack\s*(\(\w+\))?", l)):
                return f"{m.group(1)} {m.group(2) or ''}".strip()
    return "?"


def report_hash(rpt: Path = None) -> str:
    return hashlib.sha256((rpt or RPT).read_bytes()).hexdigest()[:12]     # 리포트 내용의 지문


def report_period(rpt: Path) -> float | None:
    """리포트의 클럭 주기 = 'clock clk (rise edge)' 줄의 시각 중 가장 큰 값"""
    try:
        text = rpt.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    times = [float(x) for x in re.findall(r"([\d.]+)\s+clock\s+\S+\s+\(rise edge\)", text) if float(x) > 0]
    return max(times) if times else None


def sdc_period(sdc: Path) -> float | None:
    m = re.search(r"-period\s+([\d.]+)", sdc.read_text(encoding="utf-8", errors="ignore"))
    return float(m.group(1)) if m else None


def sdc_for_report(rpt: Path, sdc: Path) -> tuple[Path, str]:
    """리포트 클럭과 SDC 클럭이 다르면, 주기만 리포트에 맞춘 사본(out/agent_sdc.sdc)을 쓴다."""
    rp, sp = report_period(rpt), sdc_period(sdc)
    if rp is None or sp is None or abs(rp - sp) < 1e-6:
        return sdc, ""
    text = re.sub(r"(-period\s+)[\d.]+", lambda m: f"{m.group(1)}{rp:g}",
                  sdc.read_text(encoding="utf-8", errors="ignore"), count=1)
    fixed = OUT / "agent_sdc.sdc"
    fixed.write_text(f"# {sdc.name}의 주기 {sp:g}ns를 리포트({rpt.name})의 {rp:g}ns로 바꾼 사본\n" + text, encoding="utf-8")
    return fixed, f"리포트 클럭 {rp:g}ns와 {sdc.name}의 클럭 {sp:g}ns가 달라서, 주기만 {rp:g}ns로 바꾼 SDC로 시험합니다"


def timing_budget_ps() -> tuple[int, str]:
    """조합 로직이 쓸 수 있는 시간(ps) = 주기 - 입력 delay - 출력 delay (SDC에서 계산)"""
    sdc = SDC.read_text(encoding="utf-8", errors="ignore")
    period = sdc_period(SDC) or 0.0
    delay = lambda kind: max([float(x) for x in re.findall(
        rf"set_{kind}_delay\s+(?:-\w+\s+(?:[A-Za-z_]\w*\s+)?)*?(-?[\d.]+)", sdc)] or [0.0])
    din, dout = delay("input"), delay("output")
    budget = period - din - dout if period - din - dout > 0 else period
    return int(round(budget * 1000)), f"주기 {period:g}ns - 입력 delay {din:g}ns - 출력 delay {dout:g}ns = {budget:.3f}ns"


def diagnose(p: dict) -> str:
    """경로 하나의 주된 문제와 처방 후보 (리포트 숫자로 계산)"""
    st = p["stages"]
    if not st:
        return "셀 정보를 읽지 못함"
    top = max(st, key=lambda x: x["delay"])
    share = top["delay"] / (sum(x["delay"] for x in st) or 1) * 100
    why = []
    if top["fanout"] >= 16:
        why.append(f"fanout {top['fanout']}로 부하 과다({top['cap']}fF)")
    if top["slew"] >= 0.2:
        why.append(f"출력 slew {top['slew']}ns로 느림")
    if len(st) >= 10:
        why.append(f"셀 {len(st)}단 직렬")
    cure = ("버퍼로 비핵심 부하 분리 또는 셀 키우기" if top["fanout"] >= 16 else
            "셀 키우기로 부족하면 재합성이나 RTL 단순화" if len(st) >= 10 else "셀 키우기")
    return (f"{top['inst']} ({top['cell']})가 {top['delay']:.3f}ns로 경로 셀 지연의 {share:.0f}% 차지"
            + (" - " + ", ".join(why) if why else "") + f"  → 처방 후보: {cure}")


# ===================================================================
# 목표(goals.json)와 기억(state.json)
# ===================================================================
DEFAULT_GOALS = {
    "user": "STA 리포트 해석이 아직 익숙하지 않은 반도체 설계 교육생",
    "goal": "setup 위반 0개. RTL은 최후 수단으로, 셀 크기 조정으로 풀 수 있으면 그렇게 푼다",
    "preferences": {"min_slack_margin": 0.005, "max_cells_changed": None, "max_area_increase_pct": None,
                    "max_area_increase": None, "max_total_area": None},
    "설명": {
        "min_slack_margin": "고친 뒤 모든 경로가 이 값(ns) 이상의 slack을 가져야 함. 0.005면 slack이 0에 딱 걸치는 안을 피함. 0이면 위반만 없으면 됨",
        "max_cells_changed": "선택(고급). 비워 두면(null) 제한 없음. 값을 넣으면 넘을 때 승인 대신 알림",
        "max_area_increase_pct": "선택(고급). 비워 두면(null) 제한 없음. 값을 넣으면 넘을 때 승인 대신 알림",
        "max_area_increase": "선택(고급). ECO로 늘어나는 셀 면적 상한, 라이브러리 단위(um^2). 예: 5.0이면 +5um^2까지",
        "max_total_area": "선택(고급). ECO 적용 후 전체 셀 면적 상한(um^2). 예: 1500.0이면 1500um^2를 넘으면 안 됨",
    },
}
_GOALS = None


def load_goals(reload: bool = False) -> dict:
    """goals.json (이벤트마다 한 번 읽고 재사용). 없으면 기본값으로 만들고, 깨져 있으면 기본값을 쓴다."""
    global _GOALS
    if _GOALS is None or reload:
        if not GOALS.exists():
            GOALS.write_text(json.dumps(DEFAULT_GOALS, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            g = json.loads(GOALS.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as e:
            print(f"  [경고] goals.json 형식이 틀려 기본값을 씁니다. ({e})")
            g = DEFAULT_GOALS
        _GOALS = dict(g, preferences=dict(DEFAULT_GOALS["preferences"], **g.get("preferences", {})))
    return _GOALS


def margin() -> float:
    return float(load_goals()["preferences"]["min_slack_margin"] or 0.0)


def eco_cost(lines: list[str]) -> dict:
    """ECO 묶음의 대가: 바꾸는 셀 수, 면적 증가량과 %, goals.json 상한 통과 여부"""
    cells = netlist_cells()
    total = sum(lib_area(c) for c in cells.values()) or 1.0
    delta = 0.0
    for l in lines:
        if (m := ECO_LINE.match(l)):
            delta += lib_area(m.group(2)) - lib_area(cells.get(m.group(1), m.group(2)))
        elif (m := BUF_LINE.match(l)):
            delta += lib_area(m.group(2))
    pct = delta / total * 100
    pref = load_goals()["preferences"]
    mc, ma = pref.get("max_cells_changed"), pref.get("max_area_increase_pct")
    md, mt = pref.get("max_area_increase"), pref.get("max_total_area")          # 실제 면적(um^2) 상한
    ok = lambda lim, v: lim is None or v <= float(lim)
    tag = lambda lim, v, unit: f" (상한 {lim}{unit} {'OK' if ok(lim, v) else '초과'})" if lim is not None else ""
    text = (f"셀 변경 {len(lines)}개" + tag(mc, len(lines), "개")
            + f", 면적 +{delta:.3f}um^2" + tag(md, delta, "um^2")
            + f" = +{pct:.2f}%" + tag(ma, pct, "%")
            + (f", 적용 후 전체 면적 {total + delta:.1f}um^2" + tag(mt, total + delta, "um^2") if mt is not None else ""))
    limits = [(mc, len(lines)), (ma, pct), (md, delta), (mt, total + delta)]
    return dict(delta=delta, pct=pct, total=total, ok=all(ok(l, v) for l, v in limits),
                limited=any(l is not None for l, _ in limits), text=text)


EMPTY_STATE = {"runs": [], "handled_hashes": {}, "rejected_ecos": [], "reject_reasons": []}


def load_state() -> dict:
    """state.json. 없으면 빈 기억, 비었거나 깨졌으면 state_broken.json으로 옮기고 새로 시작"""
    st = {}
    if STATE.exists():
        text = STATE.read_text(encoding="utf-8-sig").strip()          # 메모장 BOM도 처리
        try:
            st = json.loads(text) if text else {}
        except json.JSONDecodeError as e:
            STATE.with_name("state_broken.json").write_text(text, encoding="utf-8")
            print(f"  [경고] state.json이 깨져 있어 state_broken.json으로 옮기고 새로 시작합니다. ({e})")
            write_state({})
    for k, v in EMPTY_STATE.items():
        st.setdefault(k, type(v)())
    return st


def write_state(st: dict) -> None:
    """임시 파일에 다 쓴 뒤 바꿔치기 (쓰다가 멈춰도 state.json이 비지 않음)"""
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, STATE)


def save_state(entry: dict) -> None:
    st = load_state()
    st["runs"] = (st["runs"] + [entry])[-30:]
    if entry["hash"] not in st["handled_hashes"]:                    # 처음 처리한 기록을 유지
        st["handled_hashes"][entry["hash"]] = {k: entry.get(k) for k in ("report", "time", "decision", "result", "violations")}
    if entry.get("result") == "rejected" and entry.get("eco"):
        st["rejected_ecos"].append(entry["eco"])
        st["reject_reasons"].append({"time": entry["time"], "report": entry["report"], "cells": len(entry["eco"]),
                                     "why": entry.get("why", ""), "code": entry.get("why_code")})
    write_state(st)


def learned_prefs() -> list[str]:
    """최근 거절 이유(5번)에서 배운 선호. 예: ['no_buffer', 'simple']"""
    codes = []
    for r in load_state()["reject_reasons"][-5:]:
        if r.get("code") and r["code"] not in codes:
            codes.append(r["code"])
    return codes


def log_run(event: dict) -> None:
    event.setdefault("report", RPT.name)
    event["time"] = now()
    with RUN_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


# ===================================================================
# ECO: 검사, 버퍼 삽입, OpenSTA로 시험
# ===================================================================
def parse_eco(eco_commands: str) -> list[str] | str:
    """ECO 명령 검사. 허용 형식만 통과시키고, 틀리면 에러 글을 돌려준다."""
    lines = [l.strip() for l in str(eco_commands).splitlines() if l.strip()]
    if not lines:
        return "ECO 명령이 비어 있다."
    cells = netlist_cells()
    for l in lines:
        if not (ECO_LINE.match(l) or BUF_LINE.match(l)):
            return f"허용하지 않는 명령이다: '{l}'. 'replace_cell 인스턴스 셀' 또는 'insert_buffer 인스턴스 BUF_Xn'만 쓴다."
        if (m := ECO_LINE.match(l)) and cells.get(m.group(1)) == m.group(2):
            return (f"아무것도 안 바뀌는 줄이다: '{l}'. {m.group(1)}는 이미 {m.group(2)}다. "
                    "이 줄을 빼거나 다른 크기의 셀로 바꿔서 다시 보낸다.")
    return lines


def eco_targets(lines: list[str]) -> dict:
    """ECO 줄 -> {인스턴스: 화면 표시용 설명}"""
    t = {m.group(1): m.group(2) for m in map(ECO_LINE.match, lines) if m}
    for m in filter(None, map(BUF_LINE.match, lines)):
        t[m.group(1)] = (t[m.group(1)] + " + " if m.group(1) in t else "") + f"버퍼 {m.group(2)}로 부하 분리"
    return t


def insert_buffers(text: str, buffers: dict) -> tuple[str, list[str]]:
    """buffers = {구동 셀: 버퍼 셀}. 구동 셀 출력의 부하 중 위반 경로에 없는 것(비핵심)을 새 버퍼 뒤로 옮긴다."""
    insts = parse_netlist(text)
    by_name = {i["name"]: i for i in insts}
    crit = {}                                            # 구동 셀 -> 위반 경로에서 바로 다음 셀들(핵심 부하)
    for p in violations(None, margin()):
        for a, b in zip(p["stages"], p["stages"][1:]):
            crit.setdefault(a["inst"], set()).add(b["inst"])
    edits, wires, cells, notes = [], [], [], []
    for k, (drv, buf) in enumerate(buffers.items(), 1):
        d = by_name.get(drv)
        outs = [c for c in (d["conns"] if d else []) if lib_pins(d["cell"]).get(c["pin"]) == "output"]
        if not outs:
            notes.append(f"{drv}: 넷리스트에서 셀이나 출력 핀을 찾지 못함")
            continue
        out = outs[0]
        loads = [(i, c) for i in insts if i["name"] != drv for c in i["conns"]
                 if c["net"] == out["net"] and lib_pins(i["cell"]).get(c["pin"]) == "input"]
        move = [(i, c) for i, c in loads if i["name"] not in crit.get(drv, set())]
        if not move:
            notes.append(f"{drv}: 옮길 비핵심 부하가 없음 (부하 {len(loads)}개가 모두 위반 경로 위)")
            continue
        bp = lib_pins(buf)
        b_in = next(p for p, dr in bp.items() if dr == "input")
        b_out = next(p for p, dr in bp.items() if dr == "output")
        net = f"eco_buf{k}_n"
        edits += [(c["span"], net) for _, c in move]
        wires.append(f"  wire {net};")
        cells.append(f"  {buf} eco_buf{k} (.{b_in}({out['raw']}), .{b_out}({net}));")
        notes.append(f"{drv}: 부하 {len(loads)}개 중 비핵심 {len(move)}개를 {buf} 뒤로 옮김, 핵심 {len(loads) - len(move)}개는 그대로")
    for (a, b), new in sorted(edits, reverse=True):
        text = text[:a] + new + text[b:]
    if cells:
        first = min(m.start() for m in INST_RE.finditer(text) if m.group(1) in lib())
        text = text[:first] + "\n".join(wires) + "\n" + text[first:]
        end = text.rfind("endmodule")
        text = text[:end] + "\n".join(cells) + "\n" + text[end:]
    return text, notes


def build_eco(lines: list[str]) -> tuple[Path, list[str], list[str]]:
    """ECO 줄 -> (OpenSTA가 읽을 넷리스트, replace_cell 줄들, 버퍼 메모). 버퍼가 있으면 out/eco_work.v를 만든다."""
    buffers = {m.group(1): m.group(2) for m in map(BUF_LINE.match, lines) if m}
    sizes = [l for l in lines if ECO_LINE.match(l)]
    if not buffers:
        return NETLIST, sizes, []
    text, notes = insert_buffers(NETLIST.read_text(encoding="utf-8", errors="ignore"), buffers)
    work = OUT / "eco_work.v"
    work.write_text(text, encoding="utf-8")
    return work, sizes, notes


def setup_tcl(netlist: Path) -> str:
    """OpenSTA 앞부분: 라이브러리, 넷리스트, SDC 읽고 '바꾸기 전' 값 찍기.
    버퍼를 넣은 넷리스트를 읽을 때는 '바꾸기 전' 값을 원래 리포트에서 가져온다."""
    head = (f"read_liberty {data_path(LIB)}\nread_verilog {data_path(netlist)}\nlink_design {TOP}\n"
            f"read_sdc {data_path(SDC)}\nputs \"=== BEFORE ===\"\n")
    if netlist == NETLIST:
        return head + "report_worst_slack -max -digits 3\nreport_tns -digits 3\n"
    v = violations()
    return head + (f'puts "worst slack {min((p["slack"] for p in v), default=0.0):.3f} (원래 리포트 기준)"\n'
                   f'puts "tns {sum(p["slack"] for p in v):.3f} (위반 경로 합)"\n')


def check_eco(lines: list[str], rpt_name: str, netlist: Path = None) -> dict:
    """ECO를 OpenSTA 메모리 안에서만 적용해 보고, 목표 여유에 못 미치는 경로를 out/rpt_name에 저장한다."""
    work, sizes, notes = build_eco(lines) if netlist is None else (netlist, [], [])
    log = run_opensta(
        setup_tcl(work) + "".join(l + "\n" for l in sizes)
        + 'puts "=== AFTER ==="\nreport_worst_slack -max -digits 3\nreport_tns -digits 3\n'
        + f"report_checks -path_delay max -group_path_count 1000 -endpoint_path_count 1 -slack_max {margin()} "
          f"-fields {{slew cap fanout}} -digits 3 > /data/out/{rpt_name}\n")
    if "=== AFTER ===" not in log:
        print(log[-1500:])
        return dict(ok=False, log=log[-1500:])
    before, after = split_before_after(log)
    viol = violations(OUT / rpt_name, margin())
    n = sum(1 for p in viol if p["slack"] < 0)
    return dict(ok=True, before=before, after=after, viol=viol, n=n, short=len(viol) - n, notes=notes)


def wns_tns(text: str) -> tuple[str, str]:
    """OpenSTA 출력에서 worst slack(WNS)과 TNS 숫자를 뽑는다. 없으면 '?'"""
    # OpenSTA 3.x는 "worst slack max -0.125", "tns max -1.784"처럼 max/min을 붙여 찍는다
    w = re.findall(r"worst slack\s+(?:[a-z]+\s+)?(-?[\d.]+)", text)
    t = re.findall(r"\btns\s+(?:[a-z]+\s+)?(-?[\d.]+)", text)
    return (w[-1] if w else "?"), (t[-1] if t else "?")


class Record:
    """print 내용을 파일로 모은다. echo=False면 터미널에는 안 찍고 파일에만 쓴다."""
    def __init__(self, path: Path, echo: bool = True):
        self.path, self.buf, self.out, self.echo = path, [], sys.stdout, echo
        sys.stdout = self

    def write(self, t: str) -> None:
        if self.echo:
            self.out.write(t)
        self.buf.append(t)

    def flush(self) -> None:
        self.out.flush()

    def close(self) -> None:
        sys.stdout = self.out
        self.path.write_text("".join(self.buf), encoding="utf-8")


def remain_text(viol: list[dict]) -> str:
    return "\n".join(f"  {p['sp']} -> {p['ep']} slack {p['slack']:.3f}"
                     for p in sorted(viol, key=lambda p: p["slack"])[:10]) or "  없음"


# ===================================================================
# 에이전트 도구
# ===================================================================
def safe_tool(fn):
    """도구에서 에러가 나도 프로그램을 멈추지 않고, 에러 내용을 에이전트에게 글로 돌려준다."""
    @functools.wraps(fn)
    def wrapper(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:
            print(f"  [도구 에러] {fn.__name__}: {e}")
            return f"도구 {fn.__name__} 실행 중 에러: {type(e).__name__}: {e}. 이 결과 없이 판단하거나 사용자에게 알린다."
    return wrapper


@safe_tool
def read_history() -> str:
    """이전 실행 기록, 사용자가 거절한 ECO 묶음과 거절 이유, 거절 이력에서 배운 선호를 읽는다. 가장 먼저 쓴다."""
    print("  [도구] read_history")
    st = load_state()
    rp = report_period(RPT)
    lines = [f"지금 리포트: {RPT.name} (지문 {report_hash()}" + (f", 클럭 {rp:g}ns)" if rp else ")"),
             "중복 아님: 같은 내용의 리포트는 코드가 AI를 부르기 전에 이미 걸렀다. 이 리포트는 새 내용이다. "
             "아래 최근 실행에 같은 파일 이름이나 같은 위반 수가 있어도 중복이 아니므로 분석한다."]
    if st["runs"]:
        lines.append("최근 실행 (참고용. 중복 판단에 쓰지 않는다):")
        for r in st["runs"][-5:]:
            clk = f", 클럭 {r['clock']:g}ns" if r.get("clock") else ""
            lines.append(f"  {r['time']} {r['report']} (지문 {r.get('hash', '?')}{clk}): 위반 {r.get('violations')}개, "
                         f"판단 {r.get('decision')}, 결과 {r.get('result')}")
    if st["rejected_ecos"]:
        lines.append("사용자가 전에 거절한 ECO 묶음 (같은 묶음은 다시 승인 요청하지 않는다):")
        lines += ["  " + "; ".join(e) for e in st["rejected_ecos"][-5:]]
    if st["reject_reasons"]:
        lines.append("사용자가 거절한 이유 (이 문구만 인용한다):")
        lines += [f"  {r['time']} {r['report']}: 셀 {r['cells']}개 묶음 거절 - '{r['why']}'" for r in st["reject_reasons"][-5:]]
    prefs = learned_prefs()
    if prefs:
        lines.append("거절 이력에서 배운 선호: " + ", ".join(PREF_TEXT[p] for p in prefs)
                     + " (수정안 쪽은 plan_full_fix가 이미 반영한다)")
        if "simple" in prefs:
            lines.append("  -> 설명을 어려워했다. slack, fanout, ECO, 버퍼 같은 용어는 괄호로 한 줄 풀이를 붙이고 문장을 짧게 쓴다.")
    return "\n".join(lines)


@safe_tool
def read_goals() -> str:
    """사용자의 목표와 선호(goals.json): 고친 뒤 최소 slack 여유, 셀 개수 상한, 면적 상한(%, um^2, 전체 면적)."""
    print("  [도구] read_goals")
    g = load_goals()
    p = g["preferences"]
    total = sum(lib_area(c) for c in netlist_cells().values())
    show = lambda v, unit="": "없음" if v is None else f"{v}{unit}"
    return (f"사용자: {g.get('user')}\n목표: {g.get('goal')}\n- 고친 뒤 최소 slack 여유: {p['min_slack_margin']} ns\n"
            f"- 셀 개수 상한: {show(p['max_cells_changed'], '개')}\n"
            f"- 면적 증가 상한: {show(p['max_area_increase_pct'], '%')} / {show(p.get('max_area_increase'), 'um^2')}\n"
            f"- 적용 후 전체 면적 상한: {show(p.get('max_total_area'), 'um^2')} (현재 전체 셀 면적 {total:.1f}um^2)\n"
            "- 원칙: RTL은 최후 수단. ECO로 풀 수 있으면 그렇게 푼다")


@safe_tool
def read_timing_report() -> str:
    """OpenSTA 타이밍 리포트 원문을 읽는다."""
    print("  [도구] read_timing_report")
    return RPT.read_text(encoding="utf-8", errors="ignore")


@safe_tool
def find_bottlenecks(top_n: int = 5) -> str:
    """위반 경로들이 함께 지나가는 공통 병목 셀을 순서대로 뽑는다 (지나는 위반 경로 수, fanout, 부하, delay)."""
    print(f"  [도구] find_bottlenecks(top_n={top_n})")
    viol = violations()
    if not viol:
        return "리포트에 위반 경로가 없다 (또는 리포트 형식을 읽지 못했다)."
    cells = {}
    for p in viol:
        for st in {s["inst"]: s for s in p["stages"]}.values():          # 한 경로에서 같은 셀은 한 번만
            c = cells.setdefault(st["inst"], dict(st, paths=0))
            c["paths"] += 1
            if st["delay"] > c["delay"]:
                c.update(delay=st["delay"], slew=st["slew"])
    rows = sorted(cells.items(), key=lambda kv: (kv[1]["paths"], kv[1]["delay"]), reverse=True)[:top_n]
    out = [f"위반 경로 {len(viol)}개, worst slack {min(p['slack'] for p in viol):.3f}, "
           f"경로 slack 합 {sum(p['slack'] for p in viol):.3f}",
           "instance | cell | 지나는 위반 경로 수 | fanout | cap(fF) | slew(ns) | 최대 delay(ns)"]
    out += [f"{i} | {c['cell']} | {c['paths']}/{len(viol)} | {c['fanout']} | {c['cap']} | {c['slew']} | {c['delay']}"
            for i, c in rows]
    return "\n".join(out)


@safe_tool
def try_eco(eco_commands: str) -> str:
    """ECO 묶음을 적용했다고 가정하고 OpenSTA로 다시 분석한다(파일은 안 바뀜). 한 줄에 하나씩
    'replace_cell 인스턴스 셀' 또는 'insert_buffer 인스턴스 BUF_Xn'. 위반 수 전후, 대가, 남은 위반을 돌려준다."""
    lines = parse_eco(eco_commands)
    if isinstance(lines, str):
        return lines
    key = tuple(lines)
    if key in TRIAL_TEXT:
        print(f"  [도구] try_eco(변경 {len(lines)}개) -> 이미 시험한 묶음, 이전 결과 재사용")
        return "[알림] 이미 시험한 묶음이다. 다시 시험하지 않는다.\n" + TRIAL_TEXT[key]
    print(f"  [도구] try_eco({'; '.join(lines)})")
    n0 = len(violations())
    r = check_eco(lines, "trial_viol.rpt")
    if not r["ok"]:
        TRIALS[key] = "OpenSTA 실행 실패 (opensta_runs.log 확인)"
        return "OpenSTA 실행 실패:\n" + r["log"]
    cost = eco_cost(lines)
    short = f", 여유 {margin()}ns 미달 {r['short']}개" if margin() > 0 else ""
    TRIALS[key] = f"위반 {n0}개 → {r['n']}개{short}  |  {cost['text']}\n      전: {r['before']}  →  후: {r['after']}"
    TRIAL_VIOL[key] = {(p["sp"], p["ep"]): p["slack"] for p in r["viol"]}
    TRIAL_SUM[key] = (r["before"], r["after"], n0, r["n"])
    memo = ("버퍼 처리: " + "; ".join(r["notes"]) + "\n") if r["notes"] else ""
    TRIAL_TEXT[key] = (f"위반 경로 {n0}개 -> {r['n']}개{short}\n{memo}[적용 전] {r['before']}\n[적용 후] {r['after']}\n"
                       f"대가: {cost['text']}" + (f" -> {'상한 안' if cost['ok'] else '상한 초과'}" if cost["limited"] else "")
                       + f"\n목표 미달 경로(최대 10개):\n{remain_text(r['viol'])}")
    return TRIAL_TEXT[key]


def _score(r: dict, lines: list[str] = None, prefs: list[str] = ()) -> tuple:
    """후보 비교: 위반 수 -> 여유 미달 수 -> (선호: 면적, 셀 수) -> worst slack"""
    tie = []
    if lines is not None and "area" in prefs:
        tie.append(-eco_cost(lines)["delta"])
    if lines is not None and "cells" in prefs:
        tie.append(-len(lines))
    return (-r["n"], -len(r["viol"]), *tie, min((p["slack"] for p in r["viol"]), default=1e9))


@safe_tool
def plan_full_fix(max_rounds: int = 80) -> str:
    """위반이 모두 사라질 때까지 ECO를 자동으로 반복해, 한 번에 적용할 묶음을 만든다(파일은 안 바뀜).
    매 라운드 남은 위반 경로를 가장 많이 지나는 셀을 골라 (가) 한 단계 큰 셀, (나) 비핵심 부하를 버퍼 뒤로
    둘 다 OpenSTA로 시험해 더 좋은 쪽을 채택한다. 나아지지 않는 셀은 건드리지 않는다.
    max_rounds는 넣지 않아도 된다(최소 80)."""
    max_rounds = max(int(max_rounds or 0), 80)                       # 작은 상한으로 한 번, 큰 상한으로 또 도는 일 방지
    prefs = learned_prefs()
    key = (report_hash(), str(NETLIST), hashlib.sha256(SDC.read_bytes()).hexdigest()[:12], margin(), tuple(prefs))
    if key in PLAN_CACHE and (PLAN_CACHE[key][0] != "상한" or max_rounds <= PLAN_CACHE[key][1]):
        print(f"  [도구] plan_full_fix(max_rounds={max_rounds}) -> 같은 조건의 이전 결과 재사용")
        CURRENT["plan"] = PLAN_CACHE[key][3]
        return "[알림] 같은 조건으로 이미 계획했다. 다시 돌려도 결과가 같으니 다음 단계로 넘어간다.\n\n" + PLAN_CACHE[key][2]
    printed = PLAN_CACHE[key][1] if key in PLAN_CACHE else 0         # 앞 호출에서 이미 화면에 찍은 라운드 수
    print(f"  [도구] plan_full_fix(max_rounds={max_rounds})")
    if printed:
        print(f"    (1~{printed}라운드는 앞 호출과 같아서 화면 출력은 생략)")

    def lines_of(e, b):
        return [f"replace_cell {i} {c}" for i, c in e.items()] + [f"insert_buffer {i} {c}" for i, c in b.items()]

    mg = margin()
    viol, n0 = violations(None, mg), len(violations())
    eco, bufs, maxed, skipped_buf, picked = {}, {}, set(), set(), {}
    used, effects, r, stop = {"크기": 0, "버퍼": 0}, [], None, ""
    cur_score = (-n0, -len(viol), min((p["slack"] for p in viol), default=1e9))
    history = [f"시작: 위반 {n0}개" + (f" (목표 여유 {mg}ns)" if mg > 0 else "")]
    if any(p != "simple" for p in prefs):
        history.append("지난 거절 이유 반영: " + ", ".join(PREF_TEXT[p] for p in prefs if p != "simple"))

    rnd = 0
    while viol and rnd < max_rounds:
        rnd += 1
        count, info = {}, {}
        for p in viol:
            for st in {s["inst"]: s for s in p["stages"]}.values():
                if st["inst"] not in maxed:
                    count[st["inst"]] = count.get(st["inst"], 0) + 1
                    if st["delay"] >= info.get(st["inst"], {}).get("delay", -1):
                        info[st["inst"]] = st
        trials, inst = [], None
        for inst in sorted(count, key=lambda i: (count[i], info[i]["delay"]), reverse=True):
            cur = eco.get(inst, info[inst]["cell"])
            sizes = cell_sizes(cur)
            if cur in sizes and sizes.index(cur) + 1 < len(sizes):
                nxt = sizes[sizes.index(cur) + 1]
                trials.append(("크기", f"{cur}->{nxt}", dict(eco, **{inst: nxt}), bufs))
            if info[inst]["fanout"] >= 4 and inst not in bufs:
                if "no_buffer" in prefs:
                    if inst not in skipped_buf:
                        skipped_buf.add(inst)
                        effects.append(f"{rnd}라운드: 버퍼를 원하지 않으셔서 {inst}(fanout {info[inst]['fanout']})에 버퍼를 넣는 안은 시험하지 않음")
                else:
                    bsz = "BUF_X4" if info[inst]["fanout"] >= 16 else "BUF_X2"
                    trials.append(("버퍼", f"{bsz}로 비핵심 부하 분리 (fanout {info[inst]['fanout']})", eco, dict(bufs, **{inst: bsz})))
            if trials:
                break
            maxed.add(inst)
        if not trials:
            history.append(f"{rnd}라운드: " + ("남은 경로의 셀을 더 키워도 나아지지 않음 (버퍼는 사용자 선호로 제외)"
                           if "no_buffer" in prefs else "남은 경로의 셀을 더 키우거나 버퍼로 부하를 나눠도 나아지지 않음")
                           + " -> ECO의 한계")
            stop = "한계"
            break
        results = []
        for kind, desc, e, b in trials:
            rr = check_eco(lines_of(e, b), "plan_viol.rpt")
            if not rr["ok"]:
                return "OpenSTA 실행 실패:\n" + rr["log"]
            if not (kind == "버퍼" and any("옮길 비핵심 부하가 없음" in n for n in rr["notes"])):
                results.append((kind, desc, e, b, rr))
        best = max(results, key=lambda x: _score(x[4], lines_of(x[2], x[3]), prefs)) if results else None
        if best is None or _score(best[4]) <= cur_score:            # 나아지지 않으면 이 셀은 끝
            maxed.add(inst)
            history.append(f"{rnd}라운드: {inst}는 크기를 키우거나 버퍼를 넣어도 나아지지 않음 -> 건너뜀")
            continue
        plain = max(results, key=lambda x: _score(x[4]))             # 선호 없이 골랐다면
        if best is not plain:
            wish = " / ".join({"area": "면적이 덜 느는 쪽", "cells": "바꾸는 셀이 적은 쪽"}[p] for p in prefs if p in ("area", "cells"))
            effects.append(f"{rnd}라운드: {wish}을 원하셔서 '{plain[1]}' 대신 '{best[1]}'를 고름")
        if inst not in picked:                                       # 이 셀을 처음 고른 라운드의 사정
            before_what = ("버퍼를 넣은 뒤" if used["버퍼"] else "앞 라운드에서 셀을 키운 뒤" if used["크기"] else "처음 리포트에서")
            picked[inst] = dict(rnd=rnd, n=count[inst], total=len(viol), stage=dict(info[inst]), before=before_what)
        kind, desc, eco, bufs, r = best
        cur_score, viol = _score(r), r["viol"]
        used[kind] += 1
        worst = min((p["slack"] for p in viol), default=None)
        other = [f"{x[0]} 쪽은 위반 {x[4]['n']}개" for x in results if x[0] != kind]
        line = (f"{rnd}라운드: {inst} [{kind}] {desc} -> 남은 위반 {r['n']}개"
                + (f", 여유 미달 {r['short']}개" if mg > 0 else "")
                + (f", worst {worst:.3f}" if worst is not None else ", 목표 달성")
                + (f"  (비교: {', '.join(other)})" if other else ""))
        if rnd > printed:
            print("    " + line)
        history.append(line)

    lines = lines_of(eco, bufs)
    n_after = sum(1 for p in viol if p["slack"] < 0)
    cost = eco_cost(lines)
    stop = "해결" if not viol else (stop or "상한")
    if lines and r:
        TRIALS[tuple(lines)] = f"위반 {n0}개 → {n_after}개  |  {cost['text']}\n      전: {r['before']}  →  후: {r['after']}"
        TRIAL_VIOL[tuple(lines)] = {(p["sp"], p["ep"]): p["slack"] for p in viol}
        TRIAL_SUM[tuple(lines)] = (r["before"], r["after"], n0, n_after)
    verdict = {"해결": "판정: ECO(셀 크기, 버퍼)로 모두 해결 가능",
               "한계": "판정: ECO의 한계. 셀을 가장 크게 하고 부하를 나눠도 남는 경로가 있음 -> try_resynth로 재합성 시험, "
                       "그래도 안 되면 RTL 수정" + ("\n참고: 사용자 선호로 버퍼를 뺀 계획이다. 버퍼를 허용하면 더 풀릴 수 있다고 알린다."
                                              if "no_buffer" in prefs else ""),
               "상한": f"판정: 라운드 상한({max_rounds})에 도달해 멈춤. max_rounds를 늘려 다시 시도할 수 있음"}[stop]
    text = ("ECO 묶음:\n" + ("\n".join(lines) or "(없음)")
            + f"\n\n채택한 방법: 셀 크기 {used['크기']}번, 버퍼 {used['버퍼']}번\n\n라운드 기록:\n" + "\n".join(history)
            + f"\n\n결과: 위반 {n0}개 -> {n_after}개" + (f", 목표 여유 미달 {len(viol)}개" if mg > 0 else "")
            + f"\n{verdict}\n대가: {cost['text']}" + (f" -> {'상한 안' if cost['ok'] else '상한 초과'}" if cost["limited"] else "")
            + f"\n쓴 라운드 수: {rnd} (상한 {max_rounds})\n지난 거절 이유가 이번 수정안에 반영된 곳: "
            + ("\n  " + "\n  ".join(effects) if effects else
               "없음 (거절 이유를 반영해도 수정안이 달라지지 않았다. 수정안이 작은 것은 거절 이유 때문이 아니다)" if prefs
               else "없음 (지난 거절 이유가 없음)")
            + f"\n목표 미달 경로(최대 10개):\n{remain_text(viol)}")
    CURRENT["plan"] = dict(n0=n0, n_after=n_after, rounds=rnd, verdict=stop, cost=cost["text"], effects=effects,
                           history=history, eco=lines, picked=picked, margin=mg,
                           cells=sum(1 for l in lines if ECO_LINE.match(l)), buffers=sum(1 for l in lines if BUF_LINE.match(l)))
    PLAN_CACHE[key] = (stop, max_rounds, text, CURRENT["plan"])
    return text


@safe_tool
def try_resynth() -> str:
    """RTL은 그대로 두고 Yosys로 다시 합성해(abc에 목표 delay) 위반 수와 면적을 비교한다. 설계 파일은 안 바뀐다.
    목표 delay는 코드가 SDC에서 계산한다(주기 - 입력 delay - 출력 delay). 인자는 받지 않는다."""
    target, why = timing_budget_ps()
    print(f"  [도구] try_resynth()  목표 {target}ps ({why})")
    if not (HACK / RTL_FILE).exists():
        return f"RTL 파일 {RTL_FILE}을 찾지 못해 재합성할 수 없다."
    new = OUT / "cq_netlist_resynth.v"
    new.unlink(missing_ok=True)
    (OUT / "resynth.ys").write_text(
        f"read_verilog {RTL_FILE}\nsynth -top {TOP}\ndfflibmap -liberty lib/{LIB.name}\n"
        f"abc -D {target} -liberty lib/{LIB.name}\nopt_clean\nwrite_verilog -noattr out/{new.name}\n", encoding="utf-8")
    code, log = run_shell("yosys -q -s out/resynth.ys")
    if code != 0 or not new.exists():
        return "재합성 실패:\n" + log[-1500:]
    n0 = len(violations())
    area_old = sum(lib_area(c) for c in netlist_cells().values())
    area_new = sum(lib_area(i["cell"]) for i in parse_netlist(new.read_text(encoding="utf-8", errors="ignore")))
    r = check_eco([], "resynth_viol.rpt", netlist=new)
    if not r["ok"]:
        return "재합성 넷리스트로 OpenSTA 실행 실패:\n" + r["log"]
    CURRENT["resynth"] = dict(target=target, n0=n0, n_after=r["n"], area_old=area_old, area_new=area_new)
    worst = min((p["slack"] for p in r["viol"]), default=None)
    return (f"재합성 목표 {target}ps ({why})\n결과: 위반 {n0}개 -> {r['n']}개"
            + (f", worst {worst:.3f}" if worst is not None else ", 위반 없음")
            + f"\n전체 셀 면적: {area_old:.1f} -> {area_new:.1f}\n새 넷리스트: out/{new.name}\n"
            + ("판정: 재합성으로 해결 가능. 이 넷리스트를 쓰도록 알린다(교체는 사람이 결정)." if r["n"] == 0
               else "판정: 재합성으로도 남는 위반이 있음 -> RTL 수정(로직 단순화, 파이프라인) 필요"))


@safe_tool
def save_eco_draft(eco_commands: str, reason: str) -> str:
    """추천 ECO 명령을 out/eco_draft.tcl로 저장한다(설계에는 적용하지 않음). apply_eco 전에 쓴다."""
    print("  [도구] save_eco_draft")
    lines = parse_eco(eco_commands)
    if isinstance(lines, str):
        return lines
    ECO_DRAFT.write_text(f"# 이유: {reason}\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return f"저장함: {ECO_DRAFT}"


@safe_tool
def apply_eco(eco_commands: str, problem: str, reason: str) -> str:
    """ECO를 실제로 적용한다. 사람이 승인해야만 실행된다.
    eco_commands: 한 줄에 하나씩 'replace_cell 인스턴스 셀' 또는 'insert_buffer 인스턴스 BUF_Xn'
    problem: 위반 경로에서 무엇이 문제인지 1~2문장, reason: 이 ECO를 고른 이유 1~2문장
    원본은 두고 적용 전 리포트(out/cq_*_before.rpt), 적용 후 리포트(out/cq_*_eco.rpt), out/cq_netlist_eco.v를 만든다."""
    print("  [도구] apply_eco  (승인됨, 적용 시작)")
    lines = parse_eco(eco_commands)
    if isinstance(lines, str):
        return lines
    kinds = ("timing", "worst", "endpoints", "summary", "allpaths")
    befores = tuple(f"cq_{k}_before.rpt" for k in kinds)            # 적용 전 (원본 설계)
    names = tuple(f"cq_{k}_eco.rpt" for k in kinds)                 # 적용 후 (같은 명령)
    same = OUT / "cq_samepaths_eco.rpt"                             # 적용 전 위반 경로들의 적용 후 모습
    same0 = OUT / "cq_samepaths_before.rpt"                         # 같은 경로들의 적용 전 모습
    for n in names + befores + ("cq_path_eco.rpt", same.name, same0.name):
        (OUT / n).unlink(missing_ok=True)                            # 예전 결과가 섞이지 않게
    rc = "report_checks -path_delay max -group_path_count 1000 -endpoint_path_count 1 -fields {slew cap fanout} -digits 3"

    def reports(files: tuple) -> str:
        # 이름으로 경로를 찾는 명령(-from/-to)은 쓰지 않는다: 이름이 안 맞으면 OpenSTA가 거기서 멈춰 리포트가 안 생김
        return (f"{rc} -slack_max 0 > /data/out/{files[0]}\n"                       # 위반 경로 전부
                "report_checks -path_delay max -fields {slew cap fanout} -digits 3 > /data/out/" + files[1] + "\n"
                f"report_checks -path_delay max -group_path_count 1000 -endpoint_path_count 1 -format end > /data/out/{files[2]}\n"
                f"report_wns > /data/out/{files[3]}\nreport_tns >> /data/out/{files[3]}\n"
                f"{rc} -slack_max 1000 > /data/out/{files[4]}\n")                   # 모든 끝점 (MET 포함)

    cells = netlist_cells()
    thru0, thru1 = OUT / "cq_thru_before.rpt", OUT / "cq_thru_eco.rpt"    # 바꾼 셀마다 그 셀을 지나는 최악 경로
    for f in (thru0, thru1):
        f.unlink(missing_ok=True)

    def thru(file: Path) -> str:
        out = []
        for inst in dict.fromkeys((ECO_LINE.match(l) or BUF_LINE.match(l)).group(1) for l in lines):
            pin = next((p for p, d in lib_pins(cells.get(inst, "")).items() if d == "output"), None)
            if pin:   # catch: 이름을 못 찾아도 OpenSTA가 멈추지 않게
                out.append(f"catch {{{rc} -through [get_pins {{{inst}/{pin}}}] >> /data/out/{file.name}}}\n")
        return "".join(out)

    # 1) 적용 전: 원본 넷리스트로 다시 뽑음 (원래 리포트에 일부만 있어도 위반 전부 나옴)
    log0 = run_opensta(setup_tcl(NETLIST) + reports(befores) + thru(thru0))
    # 2) 적용 후: 같은 명령
    work, sizes, notes = build_eco(lines)
    log = run_opensta(
        setup_tcl(work) + "".join(l + "\n" for l in sizes)
        + 'puts "=== AFTER ==="\nreport_worst_slack -max -digits 3\nreport_tns -digits 3\n'
        + "write_verilog /data/out/cq_netlist_eco.v\n" + reports(names) + thru(thru1))
    if "=== AFTER ===" not in log:
        print(log[-1500:])
        return "적용 실패 (OpenSTA 에러):\n" + log[-1500:]
    missing = [n for n in names + befores if not (OUT / n).exists()]
    errors = [l for l in (log0 + log).splitlines() if re.search(r"\b(Error|Warning)\b", l)]
    before, after = split_before_after(log)
    targets = eco_targets(lines)

    # 적용 전 위반 경로: 원래 리포트 + 다시 뽑은 리포트를 끝점 기준으로 합침
    viol_before = {}
    for p in violations(RPT) + violations(OUT / befores[0]):
        viol_before[p["ep"]] = p
    eps = sorted(viol_before, key=lambda e: viol_before[e]["slack"])
    by_ep = lambda rpt: {q["ep"]: (q, blk) for blk in path_blocks(rpt) for q in [parse_block(blk)]}
    before_all = {**by_ep(RPT), **by_ep(OUT / befores[4])}          # 다시 뽑은 게 없으면 원래 리포트 블록
    after_all = by_ep(OUT / names[4])
    same0.write_text("".join("\n".join(before_all[e][1]) + "\n\n" for e in eps if e in before_all) or "No paths found.\n",
                     encoding="utf-8")
    viol_after = violations(OUT / names[0])
    remain = {q["ep"]: q["slack"] for q in viol_after}
    same.write_text("".join("\n".join(after_all[e][1]) + "\n\n" for e in eps if e in after_all) or "No paths found.\n",
                    encoding="utf-8")
    new_worst = first_path_slack(OUT / names[1])
    if new_worst == "?" and not viol_after:
        new_worst = "위반 없음"

    def after_slack(e):
        return after_all[e][0]["slack"] if e in after_all else remain.get(e)

    def after_text(e) -> str:
        sl = after_slack(e)
        return "해결 (MET)" if sl is None else f"{sl:.3f} " + ("(아직 위반)" if sl < 0 else "(해결 MET)")

    def show(title: str, blocks: dict, mark: str) -> None:
        """경로 블록들을 위반이 심한 순서대로 쭉 찍는다. 바뀌는 셀 줄에 표시."""
        print("\n" + "=" * 70 + f"\n {title}\n" + "=" * 70)
        for n, e in enumerate(eps, 1):
            q, blk = blocks.get(e, ({}, ["(경로 리포트 없음)"]))
            sl = q.get("slack")
            print(f"\n--- 경로 {n}/{len(eps)}: {viol_before[e]['sp']} → {e}"
                  + (f"   slack {sl:.3f}" if sl is not None else "") + " ---")
            for l in blk:
                print("  " + l + next((mark.format(c) for i, c in targets.items() if f" {i}/" in l), ""))

    w0, t0 = wns_tns(log0.split("=== AFTER ===")[0])                # 적용 전 실행의 BEFORE 부분만
    w1, t1 = wns_tns(after)
    picked = (CURRENT.get("plan") or {}).get("picked", {})          # 계획 라운드에서 그 셀을 고른 사정
    plan_mg = (CURRENT.get("plan") or {}).get("margin", 0)

    def find_stage(rpts: list[Path], inst: str) -> dict | None:
        """여러 리포트의 모든 경로에서 그 셀 단계를 찾아, 지연이 가장 큰 것을 돌려준다."""
        best = None
        for rpt in rpts:
            for q in parse_paths(rpt):
                for st in q["stages"]:
                    if st["inst"] == inst and (best is None or st["delay"] > best["delay"]):
                        best = dict(st, share=st["delay"] / (sum(x["delay"] for x in q["stages"]) or 1) * 100)
        return best

    def fmt_stage(st: dict, share: bool = True) -> str:
        return (f"fanout {st['fanout']}, 부하 {st['cap']}fF, 출력 slew {st['slew']}ns, 지연 {st['delay']:.3f}ns"
                + (f" (그 경로 셀 지연의 {st['share']:.0f}%)" if share and "share" in st else ""))

    def stage_of(blocks: dict, inst: str) -> tuple[dict | None, list[str]]:
        """그 셀이 들어 있는 경로 중 셀 지연이 가장 큰 단계와, 그 셀을 지나는 끝점 목록"""
        best, hit = None, []
        for e in eps:
            q = blocks.get(e, ({}, None))[0]
            for st in (q.get("stages") or []):
                if st["inst"] == inst:
                    hit.append(e)
                    if best is None or st["delay"] > best["delay"]:
                        best = dict(st, share=st["delay"] / (sum(x["delay"] for x in q["stages"]) or 1) * 100)
                    break
        return best, hit

    changes = []                                                     # (제목, 어떻게, 어디, 왜, 효과)
    brief = []                                                       # (셀, 바꾼 내용, 방법, 지나는 위반 경로 수)
    for k, l in enumerate(lines, 1):
        m1, m2 = ECO_LINE.match(l), BUF_LINE.match(l)
        inst = (m1 or m2).group(1)
        b, hit = stage_of(before_all, inst)                          # 처음 리포트의 위반 경로 기준
        pk = picked.get(inst)
        b_eff = find_stage([thru0], inst) or b or find_stage([RPT, OUT / befores[4]], inst) or (pk or {}).get("stage")
        a_eff = find_stage([thru1], inst) or find_stage([same, OUT / names[4]], inst)
        how = (f"{cells.get(inst, '?')} → {m1.group(2)}  (같은 기능의 더 센 셀로 바꿔 부하를 빨리 끌어 줌)" if m1 else
               f"{m2.group(2)} 버퍼를 넣어 위반 경로에 없는 부하를 옮김 ("
               + ("; ".join(n.split(": ", 1)[1] for n in notes if n.startswith(inst + ":")) or "버퍼 메모 없음") + ")")
        left = "남은 위반(목표 여유 미달 포함)" if plan_mg > 0 else "남은 위반"
        if hit:
            where = (f"위반 경로 {len(eps)}개 중 {len(hit)}개가 지나는 셀 (끝점: {', '.join(hit[:5])}"
                     + (f" 외 {len(hit) - 5}개" if len(hit) > 5 else "") + ")")
            short = f"위반 경로 {len(hit)}개가 지나던 셀"
            why = fmt_stage(b)
        elif pk:   # 처음 리포트에는 없고, 앞 라운드 변경(버퍼 등) 뒤에 위반 경로에 들어온 셀
            where = (f"{pk['rnd']}라운드에서, {pk['before']} {left} {pk['total']}개 중 {pk['n']}개가 지나던 셀 "
                     "(처음 리포트의 위반 경로에는 없던 셀)")
            short = f"{pk['before']} {left} {pk['n']}개가 지나던 셀 ({pk['rnd']}라운드)"
            why = f"계획 {pk['rnd']}라운드 기준 " + fmt_stage(pk["stage"], share=False)
        else:
            where = "처음 리포트의 위반 경로에는 없는 셀 (계획 기록에도 없음: 에이전트가 직접 넣은 변경)"
            short = "처음 위반 경로 밖의 셀"
            why = fmt_stage(b_eff) if b_eff else "이 셀을 지나는 경로를 리포트에서 찾지 못함"
        eff = (f"이 셀 지연 {b_eff['delay']:.3f}ns → {a_eff['delay']:.3f}ns (이 셀을 지나는 최악 경로 기준)"
               if b_eff and a_eff else
               "적용 후 리포트에서 이 셀을 지나는 경로를 찾지 못함 (cq_thru_eco.rpt 확인)" if b_eff else
               "적용 전 리포트에서 이 셀을 지나는 경로를 찾지 못함 (cq_thru_before.rpt 확인)")
        changes.append((f"{k}) {inst}", how, where, why, eff))
        brief.append((inst, f"{cells.get(inst, '?')}→{m1.group(2)}" if m1 else f"{m2.group(2)} 버퍼로 부하 분리",
                      "셀 크기 키우기" if m1 else "버퍼 삽입", short))

    # 적용 후 같은 경로 리포트 맨 위에 수정 내역을 적어 둔다 (리포트만 열어도 무엇을 왜 바꿨는지 보이게)
    head = ["# ECO 적용 후 리포트: 적용 전 위반이던 경로 전부 (적용 전은 cq_samepaths_before.rpt, 같은 순서)",
            f"# {now()}  리포트 {RPT.name}, 넷리스트 {NETLIST.name}, SDC {SDC.name}",
            f"# WNS {w0} -> {w1} ns, TNS {t0} -> {t1} ns, 위반 경로 {len(eps)} -> {len(viol_after)}",
            f"# 에이전트가 본 문제: {problem}", f"# 고른 이유: {reason}", "# 수정 내역:"]
    for title, how, where, why, eff in changes:
        head += [f"#   {title}: {how}", f"#      어디: {where}", f"#      왜: {why}", f"#      효과: {eff}"]
    same.write_text("\n".join(head) + "\n\n" + same.read_text(encoding="utf-8"), encoding="utf-8")

    rec = Record(OUT / "eco_result.txt", echo=False)               # 자세한 기록은 파일에만 (터미널은 요약만)
    try:
        print("=" * 70 + f"\n ECO 적용 기록   {now()}\n" + "=" * 70)
        print(f"  리포트 {RPT.name} / 넷리스트 {NETLIST.name} / SDC {SDC.name}")
        print(f"  WNS (최악 slack) : {w0} ns  →  {w1} ns")
        print(f"  TNS (위반 합)    : {t0} ns  →  {t1} ns")
        print(f"  위반 경로        : {len(eps)}개  →  {len(viol_after)}개")
        print(f"  ECO 명령         : " + "; ".join(lines))
        show(f"[적용 전] 위반 경로 {len(eps)}개", before_all, "   ◀ 바꿀 셀 (→ {})")

        print("\n" + "=" * 70 + "\n [고치는 과정]\n" + "=" * 70)
        plan = CURRENT.get("plan") or {}
        if plan.get("eco") == lines:                                     # 계획 그대로 적용했으면 라운드 기록을 보여줌
            for h in plan["history"]:
                print("  " + h)
        elif plan:
            print("  (자동 계획에서 일부를 덜어 낸 묶음을 적용함. 묶음은 아래와 같음)")
        print(f"\n  에이전트가 본 문제: {problem}\n  고른 이유: {reason}")
        print("\n  [수정 내역: 어디를, 어떻게, 왜]")
        for title, how, where, why, eff in changes:
            print(f"  {title}\n     어떻게 : {how}\n     어디   : {where}\n     왜     : {why}\n     효과   : {eff}")
        print(f"\n  대가: {eco_cost(lines)['text']}")

        show(f"[적용 후] 같은 경로 {len(eps)}개", after_all, "   ◀ 변경됨 ({})")
        fixed = sum(1 for e in eps if not after_text(e).endswith("(아직 위반)"))
        print("\n" + "=" * 70)
        print(f"[요약] 위반 경로 {len(eps)}개 중 해결 {fixed}개, 아직 위반 {len(eps) - fixed}개")
        for e in eps:
            print(f"  {viol_before[e]['sp']:>12} → {e:<12} {viol_before[e]['slack']:7.3f}  →  {after_text(e)}")
        for q in viol_after:
            if q["ep"] not in viol_before:
                print(f"  {q['sp']:>12} → {q['ep']:<12}    (새로 생긴 위반) {q['slack']:.3f}")
        print(f"  적용 후 설계 전체 위반 {len(viol_after)}개, 최악 slack {new_worst}")
        n_rpt, n_rerun = len(violations(RPT)), len(violations(OUT / befores[0]))
        print(f"\n  [확인] 적용 전 위반 수: 원래 리포트({RPT.name}) {n_rpt}개 / OpenSTA로 다시 뽑은 것(cq_timing_before.rpt) {n_rerun}개")
        if n_rpt != n_rerun:
            print(f"     → 두 숫자가 다릅니다. 원래 리포트를 만든 넷리스트·SDC가 지금 시험에 쓴 것({NETLIST.name}, {SDC.name})과 다를 수 있어요."
                  " 화면과 cq_samepaths_before.rpt는 원래 리포트의 경로까지 합쳐서 빠짐없이 보여줍니다.")
        made = [n for n in befores if (OUT / n).exists()]
        print(f"  [확인] 적용 전 파일 {len(made) + 1}/{len(befores) + 1}개, 적용 후 파일 {sum((OUT / n).exists() for n in names) + 1}/{len(names) + 1}개 생성")
        if missing:
            print(f"  [경고] 생기지 않은 리포트: {', '.join(missing)}")
            print("  OpenSTA 에러/경고:\n" + ("\n".join("    " + l for l in errors[-15:]) or "    (없음) → out/opensta_runs.log 확인"))
        print(f"\n  적용 전 리포트: out/{same0.name}, out/{', out/'.join(befores)}")
        print(f"  적용 후 리포트: out/{same.name}, out/{', out/'.join(names)}, out/cq_netlist_eco.v  (원본은 그대로)")
        print(f"  비교: {same0.name} ↔ {same.name}  (적용 전 위반이던 경로 {len(eps)}개 전부, 같은 순서. 해결된 경로도 포함)\n" + "=" * 70)
    finally:
        rec.close()
    new_cnt = sum(1 for q in viol_after if q["ep"] not in viol_before)
    n_size, n_buf = sum(1 for l in lines if ECO_LINE.match(l)), sum(1 for l in lines if BUF_LINE.match(l))
    print("\n" + "=" * 70 + "\n ECO 적용 결과\n" + "=" * 70)
    print(f"  WNS (최악 slack) : {w0} ns  →  {w1} ns")
    print(f"  TNS (위반 합)    : {t0} ns  →  {t1} ns")
    print(f"  위반 경로        : {len(eps)}개  →  {len(viol_after)}개   (해결 {fixed}개, 새로 생김 {new_cnt}개)")
    print(f"  바꾼 것          : 셀 크기 {n_size}개, 버퍼 {n_buf}개 / {eco_cost(lines)['text']}")
    if missing:
        print(f"  [경고] 생기지 않은 리포트 {len(missing)}개 (자세한 내용은 기록 파일 끝)")
    # 적용 전 WNS 경로는 승인 화면에서 이미 보여줬으니, 적용 후만 띄운다
    print(f"\n[WNS 경로: 적용 후]  ({names[1]})")
    for l in (path_blocks(OUT / names[1])[:1] or [["(리포트 없음)"]])[0]:
        print("  " + l + next((f"   ◀ 변경됨 ({c})" for i, c in targets.items() if f" {i}/" in l), ""))

    print("\n[수정 내역: 왜 바꿨나]")
    for title, how, where, why, eff in changes[:10]:
        print(f"  {title}: {how}\n     왜: {why}\n     효과: {eff}")
    if len(changes) > 10:
        print(f"  ... 외 {len(changes) - 10}개 (전체는 기록 파일)")

    # 한눈에 요약: 무슨 경로를, 무슨 방법으로, 어떻게 고쳤나
    methods = {}
    for _, _, how_kind, _ in brief:
        methods[how_kind] = methods.get(how_kind, 0) + 1
    print("\n[한눈에 요약]")
    print(f"  고친 경로 : 위반 {len(eps)}개 중 {fixed}개 해결" + (f", {len(eps) - fixed}개 남음" if fixed < len(eps) else " (전부 해결)")
          + (f", 새로 생긴 위반 {new_cnt}개" if new_cnt else ""))
    print("  방법      : " + ", ".join(f"{k} {v}곳" for k, v in methods.items()))
    for inst, what, how_kind, short in brief[:10]:
        print(f"  바꾼 곳   : {inst} {what}  ← {short}")
    if len(brief) > 10:
        print(f"              ... 외 {len(brief) - 10}곳")
    print(f"  결과      : WNS {w0} → {w1} ns, TNS {t0} → {t1} ns, 면적 +{eco_cost(lines)['pct']:.2f}%")
    for e in eps[:5]:
        print(f"  경로      : {viol_before[e]['sp']} → {e}   {viol_before[e]['slack']:.3f} → {after_text(e)}")
    if len(eps) > 5:
        print(f"              ... 외 {len(eps) - 5}개 (전체는 기록 파일)")
    print(f"\n  전체 기록: out/eco_result.txt")
    print("    (적용 전 위반 경로 전부 → 고치는 과정·수정 내역 → 적용 후 같은 경로 전부 → 경로별 요약)")
    print(f"  리포트: out/cq_samepaths_before.rpt ↔ out/cq_samepaths_eco.rpt, out/cq_netlist_eco.v\n" + "=" * 70)
    pairs = [(viol_before[e]["sp"], e) for e in eps]
    slack_of = {(viol_before[e]["sp"], e): viol_before[e]["slack"] for e in eps}

    CURRENT["applied"] = dict(n_before=len(viol_before), n_after=len(viol_after), worst_after=new_worst, cost=eco_cost(lines)["text"])
    log_run({"event": "eco_applied", "eco": lines, "reason": reason, "worst_slack_after": new_worst,
             "violations_before": len(viol_before), "violations_after": len(viol_after),
             "paths": [{"path": f"{k[0]}->{k[1]}", "before": slack_of[k], "after": after_text(k[1])} for k in pairs],
             "before": before, "after": after})
    return (f"적용 완료. 위반 경로 {len(pairs)}개 중 해결 {fixed}개, 적용 후 설계 전체 위반 {len(viol_after)}개, 최악 slack {new_worst}\n"
            f"남은 위반(최대 10개):\n{remain_text(viol_after)}\n"
            f"[OpenSTA 적용 전] {before}\n[OpenSTA 적용 후] {after}\n"
            "저장: 적용 전 out/cq_*_before.rpt, 적용 후 out/cq_*_eco.rpt, out/cq_netlist_eco.v")


SYSTEM_PROMPT = """너는 반도체 설계 교육생 한 명을 돕는 타이밍 분석 비서다. 한국어로 답한다.
새 타이밍 리포트가 도착했다는 이벤트를 받으면 아래 순서로 판단한다.
1. read_history를 가장 먼저 쓴다. 같은 내용의 리포트(중복)는 코드가 이미 걸러서 여기까지 오지 않는다.
   파일 이름이나 위반 수가 같아도 중복이라고 판단하지 않는다. 중복을 이유로 quiet를 고르지 않는다.
2. read_goals로 목표와 선호를 읽는다.
3. read_timing_report로 리포트를 읽는다. 위반이 없으면 더 이상 도구를 쓰지 말고 quiet로 답한다.
4. find_bottlenecks로 공통 병목 셀을 본다.
5. plan_full_fix로 ECO 묶음을 만든다. 묶음이 과하다고 보이면 try_eco로 줄인 묶음을 시험해 비교할 수 있다(최대 2번).
6. 판단 원칙: 손이 덜 가는 방법부터. ECO(셀 크기, 버퍼) -> 재합성 -> RTL 수정.
   - 판정이 'ECO로 모두 해결 가능'이면: save_eco_draft로 저장하고 같은 묶음 전체를 apply_eco 한 번으로 승인 요청한다(ask_approval).
     승인 요청은 apply_eco 도구를 실제로 호출하는 것이다. save_eco_draft만 하고 끝내지 않는다.
     apply_eco를 호출하지 않았으면 최종 답변에 ask_approval이라고 쓰지 않는다.
     goals.json 상한이 있고 '상한 초과'면 apply_eco 대신 notify로 어떤 상한을 넘었는지 알린다.
   - 판정이 'ECO의 한계'면: apply_eco를 부르지 않는다. try_resynth를 인자 없이 부른다.
     재합성으로 해결되면 notify로 새 넷리스트를 알리고(교체는 사람이 결정), 안 되면 notify로 RTL 수정을 권한다.
     끝까지 남는 경로의 병목 셀과 셀 단수를 근거로 어떤 로직을 단순화하거나 파이프라인을 넣을지 설명한다.
     어느 경우든 save_eco_draft로 참고안을 저장한다.
   - plan_full_fix는 인자 없이 부른다. 판정이 '라운드 상한에 도달'일 때만 plan_full_fix(max_rounds=160)로 다시 시도한다.
     그 밖에는 다시 부르지 않는다.
   - '전에 거절한 ECO 묶음'과 같은 묶음은 다시 승인 요청하지 않는다.
   - '쉽게 설명' 선호가 있으면 problem, reason, 최종 답변을 짧은 문장으로 쓰고 용어에 괄호 풀이를 붙인다.
7. apply_eco의 problem에는 위반 수와 공통 병목을, reason에는 이 묶음을 고른 이유를 1~2문장으로 쓴다.
   승인되면 결과를 보고하고, 거절되면 다시 시도하지 말고 바꾼 것이 없다고 보고한다.
ECO 명령은 한 줄에 하나씩 'replace_cell 인스턴스 셀' 또는 'insert_buffer 인스턴스 BUF_Xn' 형식만 쓴다.
지어내지 않기:
- 숫자(셀 수, 버퍼 수, 면적, 라운드 수, 위반 수 전후)는 최종 답변에 쓰지 않는다. 답변 아래에 코드가 도구 결과에서 직접 붙인다.
- 거절 이유는 read_history의 '사용자가 거절한 이유' 문구만 인용한다.
- 수정안이 선호 덕분에 달라졌다고 말하려면 plan_full_fix의 '지난 거절 이유가 이번 수정안에 반영된 곳'에 내용이 있어야 하고,
  그 내용만 그대로 말한다. '없음'이면 선호 때문이라고 말하지 않는다.
마지막 답변 형식 (첫 줄은 반드시 이 형식):
- 판단: quiet / notify / ask_approval 중 하나
- 이유: 한두 문장
- 설명: 어떤 셀이 왜 문제였고 어떤 방법을 왜 골랐는지 (해당 없으면 생략)
"""

agent = create_deep_agent(
    model=MODEL,
    tools=[read_history, read_goals, read_timing_report, find_bottlenecks,
           try_eco, plan_full_fix, try_resynth, save_eco_draft, apply_eco],
    system_prompt=SYSTEM_PROMPT,
    interrupt_on={"apply_eco": {"allowed_decisions": ["approve", "reject"]}},    # 적용은 승인 필수
    checkpointer=MemorySaver(),                                                   # 승인 후 이어서 가려면 필요
)


# ===================================================================
# 사람에게 묻기 (승인 화면)
# ===================================================================
def ask(prompt: str) -> str:
    """input()과 같지만, 묻기 전에 Windows 터미널 입력 설정(줄 입력, 글자 표시)을 되살린다."""
    if IS_WIN:
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            h, mode = k32.GetStdHandle(-10), ctypes.c_uint32()
            if k32.GetConsoleMode(h, ctypes.byref(mode)):
                k32.SetConsoleMode(h, mode.value | 0x7)
            k32.FlushConsoleInputBuffer(h)
        except Exception:
            pass
    sys.stdout.flush()
    return input(prompt)


def approval_view(eco: list[str], targets: dict) -> list[str]:
    """위반 경로 전부: 원문 + ▶ 문제 + ▶ 이번 ECO + ▶ 적용 후 예상"""
    after = TRIAL_VIOL.get(tuple(eco))
    pairs = sorted(((parse_block(b), b) for b in path_blocks()), key=lambda pb: pb[0]["slack"] if pb[0]["slack"] is not None else 0)
    pairs = [(p, b) for p, b in pairs if p["slack"] is not None and p["slack"] < 0]
    hit = sum(1 for p, _ in pairs if any(s["inst"] in targets for s in p["stages"]))
    view = [f"[1] 위반 경로 {len(pairs)}개 전체 (변경 셀을 지나는 경로 {hit}개)"]
    for n, (p, b) in enumerate(pairs, 1):
        view += ["", "-" * 70, f" 경로 {n}/{len(pairs)}: {p['sp']} → {p['ep']}   slack {p['slack']:.3f}", "-" * 70]
        view += ["  " + l + next((f"   ◀ 변경 → {c}" for i, c in targets.items() if f" {i}/" in l), "") for l in b]
        view.append(f"  ▶ 문제: {diagnose(p)}")
        changed = [f"{i}→{targets[i]}" for i in dict.fromkeys(s["inst"] for s in p["stages"]) if i in targets]
        view.append("  ▶ 이번 ECO: " + (", ".join(changed) or "이 경로의 셀은 안 바뀜"))
        if after is not None:
            a = after.get((p["sp"], p["ep"]))
            view.append("  ▶ 적용 후 예상: " + ("위반 해소 (MET)" if a is None else f"slack {a:.3f} (아직 위반)" if a < 0
                                             else f"slack {a:.3f} (위반은 해소, 목표 여유 {margin()}ns 미달)"))
    return view


def ask_human(action_requests: list) -> list:
    """에이전트의 승인 요청을 근거와 함께 보여주고 y/n을 받는다. n이면 거절 이유를 번호로 고르게 한다."""
    decisions = []
    for req in action_requests:
        args = req.get("args", {})
        eco = [l.strip() for l in str(args.get("eco_commands", "")).splitlines() if l.strip()]
        targets = eco_targets(eco)
        print("\n" + "=" * 70 + "\n 에이전트가 설계 변경 승인을 요청합니다\n" + "=" * 70)
        if tuple(eco) not in TRIALS:                                # AI가 시험을 건너뛰었으면 코드가 직접 시험
            print("  (추천 묶음을 시험한 기록이 없어 지금 OpenSTA로 확인합니다...)")
            try_eco("\n".join(eco))
        view = approval_view(eco, targets)
        REPORT_VIEW.write_text("\n".join(view) + "\n", encoding="utf-8")       # 경로 전부는 파일로
        b0, a0, n0, n1 = TRIAL_SUM.get(tuple(eco), ("", "", len(violations()), None))
        (w0, t0), (w1, t1) = wns_tns(b0), wns_tns(a0)
        print(f"[1] 이번 ECO를 적용하면 (OpenSTA로 미리 돌려 본 값)")
        print(f"  WNS (최악 slack) : {w0} ns  →  {w1} ns")
        print(f"  TNS (위반 합)    : {t0} ns  →  {t1} ns")
        print(f"  위반 경로        : {n0}개  →  {n1 if n1 is not None else '?'}개")
        print(f"  위반 경로 전부(경로 원문, 문제, 바꿀 셀, 적용 후 예상): out/{REPORT_VIEW.name}")
        worst = min((p for p in parse_paths() if p["slack"] is not None), key=lambda p: p["slack"], default=None)
        blk = next((b for b in path_blocks() if worst and parse_block(b)["ep"] == worst["ep"]), None)
        if blk:
            print(f"\n[WNS 경로: 지금]  {worst['sp']} → {worst['ep']}   slack {worst['slack']:.3f}")
            for l in blk:
                print("  " + l + next((f"   ◀ 바꿀 셀 (→ {c})" for i, c in targets.items() if f" {i}/" in l), ""))
            print(f"  ▶ 문제: {diagnose(worst)}")
        if "simple" in learned_prefs():
            CURRENT["glossary_shown"] = True
            print("\n[용어 풀이] 지난번에 설명이 어렵다고 하셔서 붙였어요")
            print("\n".join("  " + g for g in GLOSSARY))
        print(f"\n[대가] {eco_cost(eco)['text']}")
        if eco in load_state()["rejected_ecos"]:
            print("  ⚠ 이 묶음은 전에 거절한 적이 있습니다.")
        print("\n[2] 문제\n  " + str(args.get("problem", "(설명 없음)")))
        # 판정이 'ECO로 모두 해결 가능'인데 AI가 보낸 묶음이 계획 묶음과 다르면 표시
        plan = CURRENT.get("plan") or {}
        extra, dropped = [], []
        if plan.get("verdict") == "해결" and plan.get("eco") and set(eco) != set(plan["eco"]):
            extra = [l for l in eco if l not in plan["eco"]]
            dropped = [l for l in plan["eco"] if l not in eco]
        bad = parse_eco("\n".join(eco))
        print("\n[3] 추천과 이유")
        for l in eco:
            print("  " + l + ("   ◀ 계획과 다른 줄 (계획에 없음)" if l in extra else ""))
        print("  " + str(args.get("reason", "(설명 없음)")))
        if extra or dropped:
            print("\n  [계획과 다른 줄]  자동 계획(plan_full_fix)은 'ECO로 모두 해결 가능'이었는데, AI가 보낸 묶음이 다릅니다")
            for l in extra:
                print(f"    + {l}   (계획에 없는데 AI가 넣음)")
            for l in dropped:
                print(f"    - {l}   (계획에는 있는데 AI가 뺌)")
            print("    → 위 [1]의 예상 값은 AI가 보낸 묶음 기준입니다. 계획대로 하려면 거절(n) 후 다시 돌리세요.")
        if isinstance(bad, str):
            print(f"\n  ⚠ 이 묶음은 적용할 수 없습니다: {bad}")
        print("\n[4] 시험 결과 (OpenSTA로 미리 돌려 본 값)")
        for k, res in TRIALS.items():
            name = "; ".join(l.replace("replace_cell ", "") for l in k)
            print(f"  [변경 {len(k)}개] {name[:57] + '...' if len(name) > 60 else name} {'← 추천' if k == tuple(eco) else ''}")
            print(f"      {res}")
        print("=" * 70)
        ans = ""
        while ans not in ("y", "n"):
            ans = ask(" 적용할까요? 승인 y / 거절 n : ").strip().lower()
        CURRENT["eco"] = eco
        if ans == "y":
            decisions.append({"type": "approve"})
            CURRENT["result"] = "approved"
            log_run({"event": "approved", "args": args})
            continue
        print(" 거절 이유를 골라 주세요 (모르면 Enter)")
        print("\n".join(f"   {k}) {t}" for k, (_, t) in REJECT_CHOICES.items()) + "\n   Enter) 그냥 거절")
        pick = None
        while pick not in ("", *REJECT_CHOICES):
            pick = ask(" 번호: ").strip()
        code, why = REJECT_CHOICES.get(pick, (None, "사용자가 거절함 (이유 없음)"))
        if code:
            print(f"  → 다음부터 '{PREF_TEXT[code]}'으로 반영합니다.")
        CURRENT.update(result="rejected", why=why, why_code=code)
        decisions.append({"type": "reject", "message": f"사용자가 ECO 적용을 거절했다. 이유: {why}. "
                          "apply_eco는 실행되지 않았고 설계는 바뀌지 않았다. 다시 시도하지 말고 결과를 보고하라."})
        log_run({"event": "rejected", "args": args, "why": why, "why_code": code})
    return decisions


# ===================================================================
# 이벤트 처리
# ===================================================================
def fact_lines(decision: str) -> list[str]:
    """숫자 요약은 AI가 아니라 코드가 도구 결과에서 직접 만든다."""
    out = [f"판단: {decision}", f"리포트: {RPT.name}, 처음 위반 {len(violations())}개"]
    rp, sp = report_period(RPT), sdc_period(SDC)
    if rp:
        out.append(f"클럭: 리포트 {rp:g}ns, 시험에 쓴 SDC {SDC.name}" + (f" (주기 {sp:g}ns)" if sp else ""))
    if CURRENT.get("sdc_note"):
        out.append("SDC 보정: " + CURRENT["sdc_note"])
    if (p := CURRENT.get("plan")):
        verdict = {"해결": "ECO로 모두 해결 가능", "한계": "ECO의 한계", "상한": "라운드 상한에서 멈춤"}[p["verdict"]]
        out += [f"계획: 위반 {p['n0']}개 -> {p['n_after']}개, {verdict}, {p['rounds']}라운드",
                f"계획 묶음: 셀 크기 {p['cells']}개, 버퍼 {p['buffers']}개 / 대가: {p['cost']}",
                "지난 거절 이유 반영 (수정안): " + ("; ".join(p["effects"]) or "없음")]
    if CURRENT.get("glossary_shown"):
        out.append("지난 거절 이유 반영 (설명): '설명이 잘 이해가 안 돼요'라고 하셔서 승인 화면에 용어 풀이를 붙임")
    if (rs := CURRENT.get("resynth")):
        out.append(f"재합성(목표 {rs['target']}ps): 위반 {rs['n0']}개 -> {rs['n_after']}개, "
                   f"면적 {rs['area_old']:.1f} -> {rs['area_new']:.1f}")
    if decision == "ask_approval" and not CURRENT.get("result"):
        out.append("승인 요청: 실제로는 하지 않음 (에이전트가 apply_eco를 부르지 않아 설계는 그대로)")
    if CURRENT.get("result") == "rejected":
        out.append(f"승인: 거절 (이유: {CURRENT.get('why')}) -> 설계 변경 없음")
    if (a := CURRENT.get("applied")):
        worst = a["worst_after"] if a["worst_after"] != "?" else ("위반 없음" if a["n_after"] == 0 else "확인 불가")
        out.append(f"적용: 위반 {a['n_before']}개 -> {a['n_after']}개, 적용 후 최악 slack {worst} / 대가: {a['cost']}")
    return out


def finish(decision: str, answer: str, h: str, by: str = "agent", extra: list[str] = ()) -> None:
    """판단 결과를 기록하고, 답변과 코드가 확인한 숫자를 출력한다."""
    facts = fact_lines(decision) + list(extra)
    log_run({"event": "final_answer", "decision": decision, "answer": answer, "by": by})
    log_run({"event": "facts", "facts": facts})
    save_state({"time": now(), "report": RPT.name, "hash": h, "decision": decision,
                "result": CURRENT.get("result", "none"), "eco": CURRENT.get("eco"), "why": CURRENT.get("why", ""),
                "why_code": CURRENT.get("why_code"), "violations": len(violations()), "clock": report_period(RPT)})
    print(f"\n===== {'에이전트 답변' if by == 'agent' else '판단 (코드)'} =====\n{answer}")
    print("\n===== 코드가 확인한 숫자 (도구 결과 그대로) =====\n" + "\n".join("  " + f for f in facts))


def run_event(rpt: Path) -> None:
    """새 리포트 하나(이벤트)를 처리한다."""
    global RPT, SDC, NETLIST, _NETLIST_CELLS
    RPT = rpt
    side = lambda ext: rpt.with_suffix(ext) if rpt.with_suffix(ext).exists() and rpt.with_suffix(ext).is_relative_to(HACK) else None
    SDC, NETLIST, _NETLIST_CELLS = side(".sdc") or DEFAULT_SDC, side(".v") or DEFAULT_NETLIST, None
    missing = [p for p in (rpt, NETLIST, SDC, LIB) if not p.exists()]
    if missing:
        print(f"\n[건너뜀] {rpt.name}: 필요한 파일이 없습니다: " + ", ".join(str(p) for p in missing))
        return
    SDC, sdc_note = sdc_for_report(rpt, SDC)
    for d in (TRIALS, TRIAL_VIOL, TRIAL_TEXT, TRIAL_SUM, CURRENT):
        d.clear()
    load_goals(reload=True)
    print("\n" + "#" * 70 + f"\n# [이벤트] 새 타이밍 리포트 도착: {rpt.name}   (넷리스트: {NETLIST.name}, SDC: {SDC.name})\n" + "#" * 70)
    if sdc_note:
        print(f"  [주의] {sdc_note}")
        CURRENT["sdc_note"] = sdc_note
    h = report_hash()
    thread = datetime.now().strftime("run-%Y%m%d-%H%M%S")
    request = f"[이벤트] 새 타이밍 리포트가 도착했다: {rpt.name}. 이전 기록과 내 목표를 확인하고, 필요한 경우에만 분석하고 대응해줘."
    log_run({"event": "start", "thread": thread, "request": request, "hash": h})

    # 같은 내용을 이미 처리했으면 AI를 부르기 전에 코드가 멈춘다 (중복 개입 금지, 비용 0)
    if (seen := load_state()["handled_hashes"].get(h)):
        reason = (f"이 리포트는 {seen['time']}에 처리한 {seen['report']}와 내용이 같습니다 (지문 {h}). "
                  f"그때 판단 {seen['decision']}, 결과 {seen['result']}.")
        print(f"  [중복] {reason}\n  → 다시 분석하지 않습니다. (다시 분석하려면: python main.py --forget {rpt.name})")
        finish("quiet", f"- 판단: quiet\n- 이유: {reason} 이미 처리한 건이라 끼어들지 않습니다.", h, by="code",
               extra=[f"중복: {seen['report']} ({seen['time']})와 같은 내용, 지문 {h}"])
        return

    config = {"configurable": {"thread_id": thread}}
    result = agent.invoke({"messages": [{"role": "user", "content": request}]}, config=config)
    while result.get("__interrupt__"):                              # 승인을 요청하며 멈춘 동안 반복
        decisions = ask_human(result["__interrupt__"][0].value["action_requests"])
        result = agent.invoke(Command(resume={"decisions": decisions}), config=config)
    answer = result["messages"][-1].text
    m = re.search(r"판단\W*(quiet|notify|ask_approval)", answer, re.I)
    decision = m.group(1).lower() if m else "unknown"

    # AI가 "승인 요청"이라고만 말하고 실제 요청(apply_eco)을 빠뜨렸으면, 코드가 계획 묶음으로 직접 승인을 받는다
    plan = CURRENT.get("plan") or {}
    if (not CURRENT.get("result") and plan.get("verdict") == "해결" and plan.get("eco")
            and decision in ("ask_approval", "unknown") and plan["eco"] not in load_state()["rejected_ecos"]
            and eco_cost(plan["eco"])["ok"]):                         # goals.json 상한을 넘는 묶음은 묻지 않음
        print("\n  [알림] 에이전트가 승인 요청을 빠뜨려서, 코드가 자동 계획 묶음으로 직접 승인을 받습니다.")
        args = {"eco_commands": "\n".join(plan["eco"]),
                "problem": f"위반 경로 {plan['n0']}개 (자세한 경로는 approval_view.txt)",
                "reason": f"자동 계획으로 위반 {plan['n0']}개 -> {plan['n_after']}개. {plan['cost']}"}
        d = ask_human([{"name": "apply_eco", "args": args}])[0]
        if d["type"] == "approve":
            apply_eco(**args)
        decision = "ask_approval"
        answer += ("\n\n(코드가 직접 승인을 받음: " + ("승인되어 적용함" if d["type"] == "approve"
                                                  else f"거절됨 - {CURRENT.get('why')}. 설계 변경 없음") + ")")
    finish(decision, answer, h)


def watched_files() -> list[Path]:
    """감시 대상: inbox/*.rpt, out/cq_timing*.rpt (에이전트가 만드는 *_eco.rpt, *_before.rpt는 제외)"""
    return sorted(list(INBOX.glob("*.rpt")) + [p for p in OUT.glob("cq_timing*.rpt")
                                               if not p.stem.endswith(("_eco", "_before"))])


def watch() -> None:
    """3초마다 확인해서, 새로 생기거나 바뀐 리포트를 처리한다. 시작 전에 있던 파일은 건너뛴다."""
    INBOX.mkdir(parents=True, exist_ok=True)
    key = lambda p: (p.name, p.stat().st_mtime_ns, p.stat().st_size)
    seen = {key(p) for p in watched_files()}
    print(f"[감시 중] {INBOX}/*.rpt, {OUT}/cq_timing*.rpt  (끝내려면 Ctrl+C)")
    try:
        while True:
            for p in watched_files():
                if key(p) not in seen:
                    time.sleep(1)                                   # 파일 쓰기가 끝날 때까지
                    try:
                        run_event(p)
                    except Exception:
                        print("\n[에러] 이 리포트를 처리하다 멈췄습니다. 감시는 계속합니다.")
                        traceback.print_exc()
                    seen.add(key(p))
                    print("\n[감시 중] (끝내려면 Ctrl+C)")
            time.sleep(3)
    except KeyboardInterrupt:
        print("\n감시를 끝냅니다.")


def forget(names: list[str]) -> None:
    """리포트를 처리한 기억을 지운다. 파일이 있으면 그 내용(지문)만, 없으면 이름이 같은 기록을 지운다."""
    st = load_state()
    gone = set()
    for n in names:
        files = [p for p in (Path(n), INBOX / n, OUT / n) if p.exists()]
        if files:
            gone |= {report_hash(files[0])} & set(st["handled_hashes"])
        else:
            gone |= {h for h, v in st["handled_hashes"].items() if v.get("report") == n}
    if not names:
        gone = set(st["handled_hashes"])
    for h in gone:
        del st["handled_hashes"][h]
    write_state(st)
    print(f"기억에서 지움: {len(gone)}건 ({', '.join(names) or '전체'}). 거절 이력은 그대로 둡니다.")


if __name__ == "__main__":
    load_goals()                                                    # goals.json이 없으면 기본값으로 만듦
    args = sys.argv[1:]
    if not args:
        watch()
    elif args[0] == "--forget":
        forget(args[1:])
    elif args[0] == "--replay":
        files = sorted(INBOX.glob("*.rpt"))
        print(f"[이벤트 재생] inbox의 리포트 {len(files)}개를 순서대로 처리합니다.")
        for p in files:
            run_event(p)
    else:
        run_event(Path(args[0]).resolve())