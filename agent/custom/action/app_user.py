# -*- coding: utf-8 -*-
"""按 Android 用户启动 / 停止应用，手机版用它拉起「应用分身」里的游戏。

应用分身是同一个包名装在另一个 Android 用户下（ColorOS 为 999）。壳的 StartApp / StopApp 以当前用户
身份启动，拉不起分身；手机版 agent 与特权进程同 uid（Shizuku 下即 shell），有跨用户启停的权限，
所以这里自己调 am / pm。桌面端没有这套环境，节点会失败并在日志里提示。

    "custom_action_param": {
        "package": "com.netease.my",
        "user": "auto"
    }
    package: 应用分身所在的包名
    user:    auto = 自动找唯一装了该包的分身用户；有多个分身时填用户 ID（例如 999）
"""

import json
import os
import re
import subprocess

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context

from utils import logger

__all__ = ["StartAppUser", "StopAppUser"]

AM = "/system/bin/am"
PM = "/system/bin/pm"
DUMPSYS = "/system/bin/dumpsys"

AUTO_USER = "auto"

# 桌面入口对应的 Intent 类别
LAUNCHER_CATEGORY = "android.intent.category.LAUNCHER"

# 与壳的虚拟屏模式保持一致：FLAG_ACTIVITY_NEW_TASK | FLAG_ACTIVITY_EXCLUDE_FROM_RECENTS，
# 分身的任务不进主屏的最近任务
VIRTUAL_DISPLAY_FLAGS = "0x10800000"

# agent 子进程的环境里 LD_LIBRARY_PATH 指向 Python 运行时，原样传给系统命令可能被抢占依赖库，只给这几项
COMMAND_ENV = {
    "PATH": "/system/bin:/system/xbin:/product/bin",
    "ANDROID_ROOT": "/system",
    "ANDROID_DATA": "/data",
}

COMMAND_TIMEOUT_SECONDS = 15

# 与 agent/main.py 的 IS_ANDROID 同源
IS_ANDROID = bool(os.environ.get("MAA_ANDROID")) or bool(os.environ.get("MAAFW_BINARY_PATH"))

# pm list users 的每一行形如 UserInfo{999:MultiApp:4001010} running
_USER_PATTERN = re.compile(r"UserInfo\{(\d+):([^:}]*)")

# dumpsys activity activities 按屏分段，段首是 Display #9 (activities from top to bottom):
_DISPLAY_PATTERN = re.compile(r"^\**\s*Display #(\d+)")


class AppUserError(Exception):
    """配置或设备状态导致启停做不下去，消息会原样写进日志"""


def _run(args: list) -> tuple:
    """执行系统命令，返回 (退出码, 合并后的输出)。命令本身跑不起来才算异常"""
    try:
        proc = subprocess.run(
            args,
            env=COMMAND_ENV,
            capture_output=True,
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise AppUserError(f"执行 {args[0]} 失败: {e}") from e

    # 不走 text=True：设备上解释器的区域设置未必是 UTF-8，分身名称里有中文会解码失败
    output = proc.stdout.decode("utf-8", errors="replace") + proc.stderr.decode(
        "utf-8", errors="replace"
    )
    return proc.returncode, output.replace("\r", "")


def _brief(output: str) -> str:
    """输出里的最后一行，给报错用"""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def list_users() -> list:
    """设备上的全部用户，每项是 (用户 ID, 名称)"""
    code, output = _run([PM, "list", "users"])
    if code != 0:
        raise AppUserError(f"读取设备用户列表失败：{_brief(output) or f'退出码 {code}'}")

    return [(int(match.group(1)), match.group(2)) for match in _USER_PATTERN.finditer(output)]


def _has_package(user: int, package: str) -> bool:
    code, output = _run([PM, "list", "packages", "--user", str(user), package])
    # 末尾的参数是子串过滤，会连带 com.netease.my.uc 之类，所以必须整行比对
    installed = [line.strip() for line in output.splitlines()]
    return code == 0 and f"package:{package}" in installed


def resolve_user(package: str, spec: str) -> int:
    """把任务选项里的分身用户ID解析成数字用户 ID，留空或 auto 时自动识别"""
    spec = (spec or "").strip()
    if spec and spec.lower() != AUTO_USER:
        if not spec.isdigit():
            raise AppUserError(f"分身用户ID「{spec}」不是数字，留空或填 auto 表示自动识别")
        user = int(spec)
        if not _has_package(user, package):
            raise AppUserError(f"用户 {user} 下没有安装 {package}，请检查分身用户ID和分身包名")
        return user

    # 只认装了这个包的用户：系统里还有机主以外的其它空间时，它们一般不会装着游戏
    users = [
        (user, name)
        for user, name in list_users()
        if user != 0 and _has_package(user, package)
    ]
    if len(users) == 1:
        logger.info(f"识别到应用分身：用户 {users[0][0]}（{users[0][1]}）")
        return users[0][0]

    found = "、".join(f"{user}（{name}）" for user, name in users)
    if not users:
        raise AppUserError(f"没有找到装了 {package} 的应用分身，请先在系统设置里给这个游戏开启分身")
    raise AppUserError(
        f"有 {len(users)} 个分身用户都装了 {package}：{found}，请在任务选项里手动填写要用的分身用户ID"
    )


def _launcher_component(package: str, user: int) -> str:
    """该用户下包的桌面入口，形如 com.netease.my/.ic_launcher"""
    code, output = _run(
        [
            PM,
            "resolve-activity",
            "--brief",
            "--user",
            str(user),
            "-c",
            LAUNCHER_CATEGORY,
            package,
        ]
    )
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith(f"{package}/"):
            return line

    raise AppUserError(
        f"分身用户 {user} 下的 {package} 没有可启动的桌面入口：{_brief(output) or f'退出码 {code}'}"
    )


def _on_display(package: str, user: int, display_id: int) -> bool:
    """应用是否已经停在目标屏上。读不出来一律按「不在」处理，走冷启动"""
    try:
        _, output = _run([DUMPSYS, "activity", "activities"])
    except AppUserError:
        return False

    # 同一行里带着用户和包名的只有 ActivityRecord{... u999 com.netease.my/xxx t1107}
    marker = f" u{user} {package}/"
    current = None
    for line in output.splitlines():
        match = _DISPLAY_PATTERN.match(line)
        if match:
            current = int(match.group(1))
        elif current == display_id and marker in line:
            return True
    return False


def force_stop(package: str, user: int) -> None:
    code, output = _run([AM, "force-stop", "--user", str(user), package])
    if code != 0:
        raise AppUserError(
            f"结束 {package}（用户 {user}）失败：{_brief(output) or f'退出码 {code}'}"
        )


def start_app(package: str, user: int, display_id: int) -> None:
    """在指定用户下启动应用；display_id 大于 0 时放到那块屏上（后台模式即壳的虚拟屏）"""
    # 先确认入口存在，免得把已经在跑的应用杀了才发现起不来
    component = _launcher_component(package, user)

    if _on_display(package, user, display_id):
        # 与壳的 StartApp 一致：已经在目标屏上就只切到前台，别把跑到一半的应用重启掉
        logger.info(f"{package}（用户 {user}）已在屏 {display_id} 上，只切到前台")
    else:
        force_stop(package, user)

    args = [AM, "start", "--user", str(user)]
    if display_id > 0:
        args += ["--display", str(display_id), "-f", VIRTUAL_DISPLAY_FLAGS]
    args += ["-n", component]

    code, output = _run(args)
    if code != 0 or "Error:" in output:
        raise AppUserError(
            f"启动 {component}（用户 {user}）失败：{_brief(output) or f'退出码 {code}'}"
        )
    logger.info(f"已在屏 {display_id} 上启动 {component}（用户 {user}）")


def stop_app(package: str, user: int) -> None:
    force_stop(package, user)
    logger.info(f"已结束 {package}（用户 {user}）")


def _node_param(argv: CustomAction.RunArg) -> dict:
    try:
        param = json.loads(argv.custom_action_param) if argv.custom_action_param else {}
    except (TypeError, ValueError):
        param = {}
    return param if isinstance(param, dict) else {}


def _display_id(context: Context) -> int:
    """后台模式下是壳创建的虚拟屏；读不到就按主屏（0）处理"""
    try:
        return int(context.tasker.controller.info.get("display_id", 0))
    except Exception:
        return 0


def _run_as_user(argv: CustomAction.RunArg, verb: str, do) -> CustomAction.RunResult:
    param = _node_param(argv)
    try:
        if not IS_ANDROID:
            raise AppUserError("只有手机版支持应用分身，请把身份选项改回「本体」")

        package = str(param.get("package") or "").strip()
        if not package:
            raise AppUserError("节点的 custom_action_param 里没有填 package")

        user = resolve_user(package, str(param.get("user") or ""))
        do(package, user)
    except AppUserError as e:
        logger.error(f"应用分身{verb}失败：{e}")
        return CustomAction.RunResult(success=False)
    except Exception:
        logger.exception(f"应用分身{verb}时出现未预料的错误")
        return CustomAction.RunResult(success=False)

    return CustomAction.RunResult(success=True)


@AgentServer.custom_action("start_app_user")
class StartAppUser(CustomAction):
    """在指定的 Android 用户下启动应用（应用分身）
    "custom_action_param": {
            "package": "com.netease.my",
            "user": "auto"
        }
        package: 应用分身所在的包名
        user: auto 自动识别装了这个包的分身，也可以直接填分身的用户 ID
    """
    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        return _run_as_user(
            argv,
            "启动",
            lambda package, user: start_app(package, user, _display_id(context)),
        )


@AgentServer.custom_action("stop_app_user")
class StopAppUser(CustomAction):
    """结束指定的 Android 用户下的应用（应用分身），参数同 start_app_user
    "custom_action_param": {
            "package": "com.netease.my",
            "user": "auto"
        }
    """
    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        return _run_as_user(argv, "停止", stop_app)
