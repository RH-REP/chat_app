# update_win.py: Windows の update.bat の中身（正本は shared_modules の部品 update_bat。各 app には写しを置く）。
"""このフォルダ（app 側の clone）に、origin でコミットされた最新を取り込む。update.command（Mac）と同じ働き。
update.bat が `py -3`（無ければ `python`）でこれを動かす。ここでは直さない・コミットしない。

使い方（update.bat に渡した引数がそのまま来る）:
  update.bat          手で開く。取り込めなければ理由を出して止まる（Enter で閉じる。終了コード 1）。
                      取り込んだあと（最新だったときも）、このフォルダに after_update.bat があればそれを動かす。
  update.bat --auto   start.bat が起動の前に呼ぶ。取り込めなくても（オフライン・早送りできない・
                      追跡中のファイルが書き換わっている・時間切れ）知らせを出して 0 で終わり、
                      start.bat は今の版のまま起動を続ける。after_update.bat は動かさない（これから起動するので）。
                      開発側の repo（フォルダの道筋に app_dev を含む）と、APP_NO_UPDATE が空でないときは何もしない。

時間の上限は APP_UPDATE_TIMEOUT（秒。既定は --auto で 10、手で開いたとき 300）。上限を過ぎたら git pull を
子のプロセス（fetch・ssh・git-remote-https）ごと止め、止めた pull が残した .git の lock を片付ける。
認証を尋ねて止まらないように GIT_TERMINAL_PROMPT=0・GCM_INTERACTIVE=never・ssh の BatchMode=yes を付ける。
知らせは標準出力にだけ出す（Windows の通知は出さない）。Python 3.7 以上の標準ライブラリだけで動く。
Windows でない機械でも同じように動く（試験用。そのときの取り込み後の口は after_update.sh）。
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WINDOWS = os.name == "nt"
HERE = Path(__file__).resolve().parent


def _out(text: str):
    print(text, flush=True)


def hook_command(here: Path, windows: bool = WINDOWS) -> list[str] | None:
    """取り込んだあとに動かす口。Windows は after_update.bat、ほかは実行できる after_update.sh"""
    if windows:
        p = here / "after_update.bat"
        return ["cmd", "/c", str(p)] if p.is_file() else None
    p = here / "after_update.sh"
    return [str(p)] if p.is_file() and os.access(p, os.X_OK) else None


def is_dev_side(here: Path) -> bool:
    """開発側の repo か（道筋に app_dev という名前のフォルダを含む。大文字・小文字は区別しない）"""
    return any(part.lower() == "app_dev" for part in here.parts)


def git_env() -> dict:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"          # 名前・パスワードを尋ねない
    env["GCM_INTERACTIVE"] = "never"          # Git Credential Manager の窓を出さない
    env.pop("GIT_ASKPASS", None)              # 尋ねる窓の道具を使わない
    env.pop("SSH_ASKPASS", None)
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=5")
    return env


class Failed(Exception):
    def __init__(self, msg: str, detail: str = ""):
        super().__init__(msg)
        self.msg, self.detail = msg, detail


# ---- 子のプロセスごと止める ----

class _Job:
    """Windows の job object。pull とその子（fetch・ssh など）をまとめて止める。作れなければ None の働き"""

    def __init__(self, pid: int):
        self.handle = None
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.TerminateJobObject.restype = wintypes.BOOL
            k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return
            proc = k32.OpenProcess(0x0100 | 0x0001, False, pid)   # PROCESS_SET_QUOTA | PROCESS_TERMINATE
            ok = bool(proc) and bool(k32.AssignProcessToJobObject(job, proc))
            if proc:
                k32.CloseHandle(proc)
            if ok:
                self.k32, self.handle = k32, job
            else:
                k32.CloseHandle(job)
        except Exception:
            self.handle = None

    def terminate(self) -> bool:
        if not self.handle:
            return False
        ok = bool(self.k32.TerminateJobObject(self.handle, 1))
        self.close()
        return ok

    def close(self):
        if self.handle:
            self.k32.CloseHandle(self.handle)
            self.handle = None


def start_pull(cwd: Path, out) -> tuple[subprocess.Popen, _Job | None]:
    cmd = ["git", "-c", "advice.diverging=false", "-c", "http.lowSpeedLimit=1000", "-c", "http.lowSpeedTime=5",
           "-c", "credential.interactive=false", "pull", "--ff-only", "-q"]
    kw = dict(cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=git_env())
    if WINDOWS:
        p = subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, **kw)
        return p, _Job(p.pid)
    p = subprocess.Popen(cmd, start_new_session=True, **kw)     # 自分のプロセスグループごと止められるように
    return p, None


def stop_tree(p: subprocess.Popen, job: _Job | None):
    """pull を子ごと止める。Mac・Linux はグループに TERM（git は lock を片付けて終わる）、残れば KILL。
    Windows は job ごと止め、job が作れなかったときは taskkill /T /F で木ごと止める"""
    if WINDOWS:
        if not (job and job.terminate()):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        p.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:          # 子（ssh など）が残っていないかを見る
        try:
            os.killpg(p.pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.1)
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    p.wait()


def clear_locks(git_dir: Path, since: float):
    """止めた pull が残した lock（start より後にできたもの）を消す。Windows で強く止めると git は片付けられない"""
    for pat in ("*.lock", "refs/**/*.lock", "logs/**/*.lock"):
        for f in git_dir.glob(pat):
            try:
                if f.is_file() and f.stat().st_mtime >= since - 1:
                    f.unlink()
            except OSError:
                pass


# ---- 取り込み ----

def run_git(here: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(here), capture_output=True, stdin=subprocess.DEVNULL,
                          env=git_env(), timeout=60)


def _text(b: bytes) -> str:
    return b.decode("utf-8", "replace").strip()


def update(here: Path, limit: float) -> str:
    """取り込んで、出す 1 行を返す。取り込めなければ Failed"""
    if not (here / ".git").exists():
        raise Failed(f"ここは git の clone ではありません: {here}")
    try:
        st = run_git(here, "status", "--porcelain", "--untracked-files=no")
    except FileNotFoundError:
        raise Failed("git が見つかりません。Git for Windows（https://git-scm.com/download/win）を入れてください。")
    changed = _text(st.stdout + st.stderr)
    if changed:
        raise Failed("このフォルダで、追跡中のファイルが直接書き換えられています。取り込みを止めました。\n"
                     "開発側で直してコミットし、ここは git checkout -- <ファイル> で戻してください。", changed)
    before = _text(run_git(here, "rev-parse", "HEAD").stdout)

    started = time.time()
    with tempfile.TemporaryFile() as out:
        p, job = start_pull(here, out)
        try:
            rc = p.wait(timeout=limit)
            timed_out = False
        except subprocess.TimeoutExpired:
            stop_tree(p, job)
            timed_out = True
        finally:
            if job:
                job.close()
        if timed_out:
            clear_locks(here / ".git", started)
        out.seek(0)
        msg = _text(out.read())
    if timed_out:
        lim = int(limit) if float(limit).is_integer() else limit
        raise Failed(f"{lim} 秒で終わらなかったので止めました（つながらない・遅いかもしれません）。", msg)
    if rc != 0:
        raise Failed("git pull --ff-only が失敗しました（オフライン、または早送りできない）。", msg)

    after = _text(run_git(here, "rev-parse", "HEAD").stdout)
    last = _text(run_git(here, "log", "-1", "--format=%h %s").stdout)
    return f"最新です: {last}" if before == after else f"取り込みました: {last}"


def wait_enter():
    _out("Enter で閉じる")
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass


def main(argv: list[str] | None = None, here: Path = HERE) -> int:
    argv = sys.argv[1:] if argv is None else argv
    auto = bool(argv) and argv[0] == "--auto"
    if auto:
        if os.environ.get("APP_NO_UPDATE"):
            return 0
        if is_dev_side(here):                  # 開発側の repo では pull しない
            return 0
    try:
        limit = float(os.environ.get("APP_UPDATE_TIMEOUT") or (10 if auto else 300))
    except ValueError:
        limit = 10.0 if auto else 300.0

    try:
        _out(update(here, limit))
    except Failed as e:
        if auto:
            _out(f"最新を取り込めませんでした（今の版で起動します）: {e.msg}")
            if e.detail:
                _out(e.detail)
            return 0
        _out(e.msg)
        if e.detail:
            _out(e.detail)
        wait_enter()
        return 1

    if not auto:
        hook = hook_command(here)
        if hook:
            sys.stdout.flush()
            subprocess.run(hook, cwd=str(here))
        if WINDOWS and sys.stdin is not None and sys.stdin.isatty():
            wait_enter()                       # ダブルクリックで開いた窓がすぐ閉じないように
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    sys.exit(main())
