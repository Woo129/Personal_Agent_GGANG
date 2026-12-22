# TV Agent 사용설명서 (Windows)

TV Agent는 timing report가 새로 생기면 알아서 분석하고, 고칠 방법을 OpenSTA로 시험한 뒤, 승인을 받아 적용하는 AI Agent입니다. 처음 한 번만 설치하면 다음부터는 `TV Agent.bat` 더블클릭으로 시작합니다.

## 1. 미리 설치할 것 (처음 한 번)

### Python

PowerShell을 열고 아래 명령을 실행합니다.

```powershell
winget install -e --id Python.Python.3.12
```

또는 [python.org](https://www.python.org/downloads/)에서 받아 설치합니다. 이때 첫 화면의 **Add python.exe to PATH**를 꼭 체크합니다.

### WSL Ubuntu

PowerShell을 **관리자 권한**으로 열고 실행한 뒤, PC를 다시 시작합니다.

```powershell
wsl --install -d Ubuntu
```

Ubuntu가 처음 열리면 계정 이름과 비밀번호를 정합니다. **계정 이름은 3단계에서 쓰니 기억해 둡니다.**

### Docker와 OpenSTA

1. [Docker Desktop](https://www.docker.com/products/docker-desktop/)을 설치하고 실행합니다.
2. Settings → Resources → WSL integration에서 **Ubuntu**를 켭니다.
3. Ubuntu 창에서 OpenSTA 이미지를 받습니다.

```bash
docker pull openroad/opensta
```

### Yosys

Ubuntu 창에서 실행합니다. 재합성 시험에 씁니다.

```bash
sudo apt update && sudo apt install -y yosys
```

### Gemini API 키

[Google AI Studio](https://aistudio.google.com/apikey)에서 만들어 둡니다. 키는 다른 사람에게 보여 주지 않습니다.

## ⭐ 2. TV Agent 내려받기

1. GitHub 저장소에서 **Code → Download ZIP**을 누릅니다.
2. ZIP을 `C:\TV_Agent`처럼 Windows 폴더에 **압축 풀기**합니다. ZIP 안에서 바로 실행하면 안 됩니다.
3. `TV Agent.bat`, `main.py`, `requirements.txt`, `goals.json`이 같은 폴더에 있는지 확인합니다.

## 3. 작업 폴더 만들기 (처음 한 번)

설계 파일과 report는 Ubuntu의 `~/hackathon` 폴더에 둡니다. 아래의 `계정이름`은 1단계에서 만든 Ubuntu 계정 이름으로 바꿉니다.

1. 파일 탐색기 주소창에 `\\wsl.localhost\Ubuntu\home\계정이름`을 입력합니다.
2. 여기에 `hackathon` 폴더를 만들고, 압축을 푼 폴더에서 `rtl`, `lib`, `out`, `inbox` 폴더와 `cq.sdc`, `sta.tcl`을 복사해 넣습니다.
3. Nangate45 typical library를 `hackathon\lib\nangate45_typ.lib` 이름으로 넣습니다. 저장소에는 들어 있지 않으며, [OpenROAD-flow-scripts](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts)의 `flow/platforms/nangate45/lib/NangateOpenCellLibrary_typical.lib`를 받아 이름을 바꾸면 됩니다.
4. PowerShell에서 작업 폴더 위치를 등록합니다.

```powershell
setx HACKATHON_DIR "\\wsl.localhost\Ubuntu\home\계정이름\hackathon"
```

## ⭐ 4. 실행하기

1. Docker Desktop을 켭니다.
2. `TV Agent.bat`을 더블클릭합니다.
3. 처음에는 필요한 패키지를 자동으로 설치합니다. 몇 분 걸릴 수 있습니다.
4. `Gemini API 키를 붙여넣고 Enter`가 나오면 키를 넣습니다. 한 번 넣으면 Windows 환경변수에 저장되어 다시 묻지 않습니다.
5. `[감시 중]`이 나오면 준비가 끝난 것입니다. **이 창은 켜 둡니다.**

## 5. 사용하기

감시 창을 켜 둔 채로 report를 만들면 Agent가 알아서 분석합니다. 예를 들어 Ubuntu 창에서 OpenSTA를 실행합니다.

```bash
cd ~/hackathon
docker run --rm -v $(pwd):/data openroad/opensta -exit /data/sta.tcl
```

`out/cq_timing.rpt`가 생기면 분석이 시작됩니다. 이미 만든 .rpt 파일을 `inbox` 폴더에 넣어도 됩니다.

| Agent의 판단 | 뜻 | 할 일 |
|---|---|---|
| quiet | violation이 없거나 이미 처리한 report | 없음 |
| notify | 자동으로 고치지 않고 알리기만 함 | 설명을 읽고 직접 결정 |
| ask_approval | 고칠 방법을 찾았고 승인이 필요함 | `y` 승인, `n` 거절 |

`n`을 누르면 거절 이유를 고를 수 있고, Agent는 이를 기억해 다음 제안에 반영합니다. 승인하면 수정된 netlist가 `out/cq_netlist_eco.v`로 저장되며 원본은 바뀌지 않습니다.

**끝내기:** 감시 창에서 `Ctrl + C`를 누르거나 창을 닫습니다.

**PC를 켤 때 자동으로 시작하기:** `Win + R` → `shell:startup` 입력 → 열린 폴더에 `TV Agent.bat`의 **바로가기**를 넣습니다.

## 6. 문제가 생겼을 때

| 증상 | 해결 |
|---|---|
| `Python이 없습니다` | Python을 설치하고 bat을 다시 실행합니다. 설치했는데도 나오면 PATH 체크를 확인합니다. |
| `requirements.txt`를 찾을 수 없음 | bat만 따로 옮긴 경우입니다. `main.py`가 있는 폴더에서 실행합니다. |
| report를 넣어도 반응이 없음 | `[감시 중]` 옆의 경로가 내 `hackathon` 폴더인지 확인합니다. 다르면 3단계의 `HACKATHON_DIR`를 다시 등록하고 bat을 새로 켭니다. |
| docker 관련 오류 | Docker Desktop이 켜져 있고 WSL integration에서 Ubuntu가 켜져 있는지 확인합니다. |
| 같은 report를 다시 분석하고 싶음 | 이미 처리한 report는 넘어갑니다. bat이 있는 폴더에서 `venv_h\Scripts\python.exe main.py --forget cq_timing.rpt`를 실행한 뒤 다시 넣습니다. |
| 폴더를 옮긴 뒤 실행이 안 됨 | `venv_h` 폴더를 지우고 bat을 다시 실행하면 새로 설치합니다. |
